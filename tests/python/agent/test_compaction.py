import asyncio
from contextlib import aclosing
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from process_helpers import python_cli
import pytest

from opendirector.agent import compaction
from opendirector.agent import context_selector
from opendirector.agent import native
from opendirector.agent.context import RunContext
from opendirector.agent.context_selector import SUMMARY_SECTIONS, select_context
from opendirector.agent.model_gateway import ModelGateway
from opendirector.agent.runtime import AgentRuntimes
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector_api import agent
from opendirector_api.main import create_app


def message(role, text, *, status='complete', message_id=None, **extra):
    return {
        'id': message_id or str(uuid4()),
        'role': role,
        'text': text,
        'status': status,
        **extra,
    }


def empty_snapshot():
    return SimpleNamespace(jobs=(), generationSpecs=(), eventCursor=1)


def valid_summary(**overrides):
    summary = {
        'id': 'summary-1',
        'version': 1,
        'throughTurnId': None,
        'turnCount': 1,
        'sections': {name: f'{name} content' for name in SUMMARY_SECTIONS},
    }
    summary.update(overrides)
    return summary


def test_compaction_config_defaults_and_overrides():
    default = compaction.compaction_config({})
    assert default.mode == 'local'
    assert default.effective_buffer_tokens() == 150_000
    assert default.effective_keep_tokens() == 15_000
    assert 'summaryModel' not in default.as_dict()
    small = compaction.CompactionConfig(effective_window_tokens=200_000)
    assert small.effective_buffer_tokens() == 30_000
    assert small.effective_keep_tokens() == 15_000
    configured = compaction.compaction_config({
        'OPENDIRECTOR_COMPACTION_MODE': 'provider-native',
        'OPENDIRECTOR_COMPACTION_EFFECTIVE_WINDOW_TOKENS': '200000',
        'OPENDIRECTOR_COMPACTION_BUFFER': '20%',
        'OPENDIRECTOR_COMPACTION_KEEP': '12000',
        'OPENDIRECTOR_COMPACTION_OUTPUT_RESERVE_TOKENS': '4000',
    })
    assert configured.mode == 'native'
    assert configured.effective_buffer_tokens() == 40_000
    assert configured.effective_keep_tokens() == 12_000
    capped = compaction.compaction_config({
        'OPENDIRECTOR_CONTEXT_WINDOW_TOKENS': '50000',
        'OPENDIRECTOR_CONTEXT_BUFFER_TOKENS': '10000',
        'OPENDIRECTOR_CONTEXT_KEEP_TOKENS': '60000',
        'OPENDIRECTOR_COMPACTION_OUTPUT_RESERVE_TOKENS': '5000',
    })
    assert capped.effective_keep_tokens() == 35_000
    invalid = compaction.compaction_config({
        'OPENDIRECTOR_COMPACTION_MODE': 'unknown',
        'OPENDIRECTOR_COMPACTION_BUFFER_TOKENS': '-1',
        'OPENDIRECTOR_COMPACTION_KEEP_TOKENS': 'bad',
    })
    assert invalid.mode == 'local'
    assert invalid.effective_buffer_tokens() == 150_000
    assert invalid.keep_tokens == 15_000


def test_summary_schema_freezes_six_sections_and_rejects_truncation():
    schema = compaction.summary_schema()
    assert schema['version'] == 1
    assert schema['sections'] == list(SUMMARY_SECTIONS)
    assert schema['incremental'] is True
    assert 'userVetoes' in schema['preserveVerbatim']
    assert compaction.summary_problem(valid_summary()) is None
    assert compaction.summary_problem(valid_summary(truncated=True)) == 'summary_truncated'
    assert compaction.summary_problem(valid_summary(complete=False)) == 'summary_truncated'
    missing = valid_summary()
    missing['sections'].pop('Critical Context')
    assert compaction.summary_problem(missing) == 'summary_section_missing:Critical Context'
    invalid = valid_summary()
    invalid['sections']['Goal'] = ['not a string']
    assert compaction.summary_problem(invalid) == 'summary_section_invalid:Goal'
    assert compaction.summary_problem(valid_summary(version=2)) == 'summary_version_unsupported'
    assert compaction.summary_problem(None) == 'summary_not_object'


def test_keep_turn_count_cuts_only_complete_turn_boundaries():
    turns = [
        [message('user', 'u0', message_id='u0'), message('assistant', 'a0')],
        [message('user', 'u1', message_id='u1'), message('assistant', 'a1')],
        [message('user', 'u2', message_id='u2'), message('assistant', 'a2')],
    ]
    sizes = {id(turn): size for turn, size in zip(turns, (10, 20, 30))}
    measure = lambda turn: sizes[id(turn)]
    assert compaction.keep_turn_count(turns, 50, measure=measure) == 2
    assert compaction.keep_turn_count(turns, 5, measure=measure) == 1
    assert compaction.keep_turn_count(turns, 0, measure=measure) == 1
    assert compaction.keep_turn_count([], 0, measure=measure) == 0
    assert compaction.turn_boundary_cut(turns, 50, measure=measure) == 1
    assert compaction.turn_boundary_cut(turns, 0, measure=measure) == 2


def test_local_compaction_triggers_at_buffer_and_preserves_verbatim_facts(tmp_path):
    job_id, spec_id = uuid4(), uuid4()
    unfinished = SimpleNamespace(
        id=job_id,
        status='running',
        phase='poll',
        execution=SimpleNamespace(kind='video'),
        inputSnapshot=SimpleNamespace(spec=SimpleNamespace(id=spec_id)),
        originItemId=None,
        externalTaskId='task-1',
    )
    snapshot = SimpleNamespace(jobs=[unfinished], generationSpecs=(), eventCursor=9)
    history = [
        message('user', '不要删除主分支，必须保留资产。token: sk-abcdef123456',
                message_id='user-0',
                assets=[{'id': 'asset-1', 'assetRef': {
                    'assetId': 'asset-1', 'revision': 2,
                    'fingerprint': 'sha256:' + 'b' * 64, 'kind': 'image'}}]),
        message('assistant', '已完成第一步 ' + 'a' * 4000, message_id='reply-0'),
        message('user', '继续第二步 ' + 'b' * 4000, message_id='user-1'),
        message('assistant', '', status='complete', message_id='empty-reply'),
        message('user', '继续第三步 ' + 'c' * 100, message_id='user-2'),
        message('assistant', '', message_id='recent-empty'),
        message('user', '当前请求', message_id='current'),
    ]
    config = compaction.CompactionConfig(
        buffer_tokens=150, keep_tokens=120, effective_window_tokens=1000)
    selection = select_context(
        history, snapshot=snapshot, assets={}, directory=tmp_path, preferences=None,
        runtime='deepseek', budget=100_000, conversation_id=uuid4(), compaction=config)
    assert selection.stats['compaction']['triggered'] is True
    assert selection.stats['compaction']['mode'] == 'local'
    events = selection.compaction_events
    compacted = [event for event in events
                 if event['type'] == 'compaction' and event['phase'] == 'compacted']
    assert len(compacted) == 1
    assert compacted[0]['source'] == 'local'
    assert compacted[0]['reason'] == 'buffer'
    assert compacted[0]['counted'] is True
    assert compacted[0]['sessionRebuild'] is True
    assert compacted[0]['beforeTokens'] >= 150
    assert compacted[0]['afterTokens'] < compacted[0]['beforeTokens']
    assert [event['type'] for event in events].count('session.rebuild') == 1
    assert selection.summary is not None
    assert compaction.summary_problem(selection.summary) is None
    rendered = '\n'.join(item['content'] for item in selection.messages)
    assert '[empty reply]' not in rendered
    assert '不要删除主分支，必须保留资产' in rendered
    assert 'sk-abcdef123456' in rendered
    assert 'asset-1' in rendered
    assert 'sha256:' + 'b' * 64 in rendered
    assert str(job_id) in rendered
    assert str(spec_id) in rendered
    assert 'unfinished job' in rendered
    assert selection.stats['recentTurns'] >= 1
    assert selection.stats['summaryTurns'] >= 1


def test_summary_failure_does_not_emit_half_summary_and_keeps_recent_window(
        tmp_path, monkeypatch):
    history = []
    for index in range(4):
        history.append(message('user', f'request {index} ' + 'u' * 300, message_id=f'u{index}'))
        history.append(message('assistant', f'reply {index} ' + 'a' * 300, message_id=f'a{index}'))
    history.append(message('user', 'current', message_id='current'))
    monkeypatch.setattr(context_selector, '_build_summary',
                        lambda *args, **kwargs: (valid_summary(truncated=True), True))
    config = compaction.CompactionConfig(
        buffer_tokens=100, keep_tokens=150, effective_window_tokens=1000)
    selection = select_context(
        history, snapshot=empty_snapshot(), assets={}, directory=tmp_path,
        preferences=None, runtime='deepseek', budget=100_000, compaction=config)
    assert selection.summary is None
    assert selection.summary_changed is False
    failures = [event for event in selection.compaction_events
                if event.get('phase') == 'failed']
    assert len(failures) == 1
    assert failures[0]['source'] == 'local'
    assert failures[0]['reason'] == 'summary_failed'
    assert failures[0]['counted'] is False
    assert failures[0]['error'] == 'summary_truncated'
    assert not [event for event in selection.compaction_events if event.get('phase') == 'compacted']
    assert selection.rebuild is False
    assert selection.summary_ref is None
    assert selection.stats['strategy'] == 'shrunk_recent'
    assert selection.stats['compaction']['triggered'] is False
    rendered = '\n'.join(item['content'] for item in selection.messages)
    assert 'Rolling summary checkpoint:' not in rendered
    assert 'Earlier' in rendered and 'omitted' in rendered
    assert rendered.rstrip().endswith('current')


def test_summary_failure_then_budget_drops_oldest_complete_turns(tmp_path, monkeypatch):
    history = []
    for index in range(4):
        history.append(message('user', f'req-{index} ' + 'u' * 300, message_id=f'u{index}'))
        history.append(message('assistant', f'rep-{index} ' + 'a' * 300, message_id=f'a{index}'))
    history.append(message('user', 'now', message_id='current'))
    monkeypatch.setattr(context_selector, '_build_summary',
                        lambda *args, **kwargs: (_ for _ in ()).throw(ValueError('length limit')))
    config = compaction.CompactionConfig(
        buffer_tokens=100, keep_tokens=350, effective_window_tokens=20_000)
    selection = select_context(
        history, snapshot=empty_snapshot(), assets={}, directory=tmp_path,
        preferences=None, runtime='deepseek', budget=1200, compaction=config)
    assert selection.summary is None
    assert selection.stats['strategy'] == 'shrunk_recent'
    assert selection.stats['recentTurns'] >= 1
    contents = [item['content'] for item in selection.messages]
    assert contents[-1].endswith('now')
    assert 'omitted' in contents[-1]
    kept_assistant = [content.split()[0] for content in contents
                      if content.startswith('rep-')]
    kept_user = [content.split()[0] for content in contents
                 if content.startswith('req-')]
    assert kept_user
    assert {value.split('-')[1] for value in kept_user} == {
        value.split('-')[1] for value in kept_assistant}
    assert any(event.get('phase') == 'failed' and event.get('error') == 'length limit'
               for event in selection.compaction_events)


def test_native_fallback_without_summary_emits_no_compaction_events(tmp_path):
    history = [
        message('user', 'previous request', message_id='u0', runtime='pi',
                modelConfigId='m1', model='model-a', runtimeModel='model-a'),
        message('assistant', 'previous reply', message_id='a0'),
        message('user', 'current', message_id='current', runtime='claude',
                modelConfigId='m2', model='model-b', runtimeModel='model-b'),
    ]
    config = compaction.CompactionConfig(
        mode='native', buffer_tokens=100, keep_tokens=100_000,
        effective_window_tokens=1000)
    selection = select_context(
        history, snapshot=empty_snapshot(), assets={}, directory=tmp_path,
        preferences=None, runtime='claude', budget=100_000, compaction=config)
    assert selection.summary is None
    assert selection.stats['compaction']['fallback'] == 'provider_changed'
    assert selection.stats['compaction']['triggered'] is False
    assert not [event for event in selection.compaction_events
                if event.get('source') == 'local']
    assert not [event for event in selection.compaction_events
                if event.get('type') == 'session.rebuild']


def test_budget_dropped_summary_rolls_back_local_compaction_events(tmp_path, monkeypatch):
    history = []
    for index in range(4):
        history.append(message('user', f'request {index} ' + 'u' * 300,
                               message_id=f'u{index}'))
        history.append(message('assistant', f'reply {index} ' + 'a' * 300,
                               message_id=f'a{index}'))
    history.append(message('user', 'current', message_id='current'))
    big = valid_summary()
    big['sections']['Goal'] = 'G' * 10_000
    monkeypatch.setattr(context_selector, '_build_summary',
                        lambda *args, **kwargs: (big, True))
    config = compaction.CompactionConfig(
        buffer_tokens=100, keep_tokens=100, effective_window_tokens=1000)
    dropped = None
    for budget in range(2500, 10, -10):
        try:
            candidate = select_context(
                history, snapshot=empty_snapshot(), assets={},
                directory=tmp_path, preferences=None, runtime='deepseek',
                budget=budget, compaction=config)
        except context_selector.ContextBudgetError:
            continue
        if 'dropped_summary' in candidate.stats['degradation']:
            dropped = candidate
            break
    assert dropped is not None
    assert dropped.summary is None
    assert dropped.stats['compaction']['triggered'] is False
    assert not [event for event in dropped.compaction_events
                if event.get('phase') in {'compacted', 'fallback'}
                or event.get('type') == 'session.rebuild']
    failures = [event for event in dropped.compaction_events
                if event.get('phase') == 'failed']
    assert len(failures) == 1
    assert failures[0]['error'] == 'summary exceeded context budget'
    assert failures[0]['counted'] is False
    with pytest.raises(context_selector.ContextBudgetError) as caught:
        select_context(
            history, snapshot=empty_snapshot(), assets={},
            directory=tmp_path, preferences=None, runtime='deepseek',
            budget=10, compaction=config)
    error_events = caught.value.stats['compactionEvents']
    assert not [event for event in error_events
                if event.get('phase') in {'compacted', 'fallback'}
                or event.get('type') == 'session.rebuild']
    assert caught.value.stats['compaction']['triggered'] is False
    assert any(event.get('error') == 'summary exceeded context budget'
               for event in error_events)


def test_native_mode_uses_provider_compaction_until_provider_or_model_changes(tmp_path):
    history = []
    for index in range(4):
        history.append(message('user', f'request {index} ' + 'u' * 300,
                               message_id=f'u{index}', runtime='pi', modelConfigId='m1',
                               model='model-a', runtimeModel='model-a'))
        history.append(message('assistant', f'reply {index}', message_id=f'a{index}'))
    history.append(message('user', 'current', message_id='current', runtime='pi',
                           modelConfigId='m1', model='model-a', runtimeModel='model-a'))
    config = compaction.CompactionConfig(
        mode='native', buffer_tokens=100, keep_tokens=150, effective_window_tokens=1000)
    native_selection = select_context(
        history, snapshot=empty_snapshot(), assets={}, directory=tmp_path,
        preferences=None, runtime='pi', budget=100_000, compaction=config)
    assert native_selection.stats['compaction']['triggered'] is False
    assert not [event for event in native_selection.compaction_events
                if event.get('source') == 'local']

    switched = list(history)
    switched[-1] = dict(switched[-1], runtime='claude', modelConfigId='m2',
                        model='model-b', runtimeModel='model-b')
    fallback = select_context(
        switched, snapshot=empty_snapshot(), assets={}, directory=tmp_path,
        preferences=None, runtime='claude', budget=100_000, compaction=config)
    compacted = [event for event in fallback.compaction_events
                 if event.get('source') == 'local' and event.get('phase') == 'compacted']
    assert len(compacted) == 1
    assert compacted[0]['reason'] == 'provider_changed'
    assert compacted[0]['evidence']['fallbackReason'] == 'provider_changed'
    assert compacted[0]['counted'] is True
    assert fallback.summary is not None
    assert any(event['type'] == 'session.rebuild'
               for event in fallback.compaction_events)
    assert 'request 0' in fallback.summary['sections']['Progress(Done·In Progress·Blocked)']


def test_zero_keep_tokens_still_preserves_the_latest_complete_turn(tmp_path):
    history = []
    for index in range(3):
        history.append(message('user', f'request {index} ' + 'u' * 300, message_id=f'u{index}'))
        history.append(message('assistant', f'reply {index} ' + 'a' * 300, message_id=f'a{index}'))
    history.append(message('user', 'current', message_id='current'))
    config = compaction.CompactionConfig(
        buffer_tokens=100, keep_tokens=0, effective_window_tokens=2000)
    selection = select_context(
        history, snapshot=empty_snapshot(), assets={}, directory=tmp_path,
        preferences=None, runtime='deepseek', budget=100_000,
        conversation_id=uuid4(), compaction=config)
    assert selection.summary is not None
    assert selection.stats['recentTurns'] == 1
    assert selection.stats['summaryTurns'] == 2
    compacted = [event for event in selection.compaction_events
                 if event['type'] == 'compaction' and event['phase'] == 'compacted']
    assert len(compacted) == 1
    rendered = '\n'.join(item['content'] for item in selection.messages)
    assert 'request 2 ' + 'u' * 300 in rendered
    assert 'reply 2 ' + 'a' * 300 in rendered
    assert 'Rolling summary checkpoint:' in rendered


def test_keep_larger_than_buffer_with_room_for_all_history_is_a_noop(tmp_path):
    history = []
    for index in range(3):
        history.append(message('user', f'request {index}', message_id=f'u{index}'))
        history.append(message('assistant', f'reply {index}', message_id=f'a{index}'))
    history.append(message('user', 'current', message_id='current'))
    config = compaction.CompactionConfig(
        buffer_tokens=1, keep_tokens=150_000, effective_window_tokens=200_000)
    selection = select_context(
        history, snapshot=empty_snapshot(), assets={}, directory=tmp_path,
        preferences=None, runtime='deepseek', budget=100_000,
        conversation_id=uuid4(), compaction=config)
    assert selection.summary is None
    assert selection.summary_changed is False
    assert selection.rebuild is False
    assert selection.compaction_events == ()
    assert selection.stats['compaction']['triggered'] is False
    assert selection.stats['recentTurns'] == 3
    assert selection.stats['summaryTurns'] == 0
    rendered = '\n'.join(item['content'] for item in selection.messages)
    assert all(f'request {index}' in rendered for index in range(3))
    assert 'Rolling summary checkpoint:' not in rendered


def test_native_mode_without_fallback_delegates_summary_and_rebuild_to_harness(tmp_path):
    history = []
    for index in range(6):
        history.append(message('user', f'request {index} ' + 'u' * 300,
                               message_id=f'u{index}', runtime='pi', modelConfigId='m1',
                               model='model-a', runtimeModel='model-a'))
        history.append(message('assistant', f'reply {index} ' + 'a' * 300, message_id=f'a{index}'))
    history.append(message('user', 'current', message_id='current', runtime='pi',
                           modelConfigId='m1', model='model-a', runtimeModel='model-a'))
    prior = valid_summary(throughTurnId='u0', turnCount=1)
    config = compaction.CompactionConfig(
        mode='native', buffer_tokens=100, keep_tokens=150, effective_window_tokens=1000)
    selection = select_context(
        history, snapshot=empty_snapshot(), assets={}, directory=tmp_path,
        preferences=None, runtime='pi', budget=100_000, prior_summaries=[prior],
        conversation_id=uuid4(), compaction=config)
    assert selection.summary is None
    assert selection.summary_ref is None
    assert selection.summary_changed is False
    assert selection.rebuild is False
    assert selection.compaction_events == ()
    assert selection.stats['compaction']['triggered'] is False
    assert selection.stats['recentTurns'] == 6
    assert selection.stats['summaryTurns'] == 0
    rendered = '\n'.join(item['content'] for item in selection.messages)
    assert all(f'request {index} ' + 'u' * 300 in rendered for index in range(6))
    assert 'Rolling summary checkpoint:' not in rendered


def test_summary_failure_after_initial_summary_removes_local_rebuild_events(
        tmp_path, monkeypatch):
    history = []
    for index in range(4):
        history.append(message('user', f'request {index} ' + 'u' * 300, message_id=f'u{index}'))
        history.append(message('assistant', f'reply {index} ' + 'a' * 300, message_id=f'a{index}'))
    history.append(message('user', 'current', message_id='current'))
    calls = {'count': 0}

    def build(*args, **kwargs):
        calls['count'] += 1
        if calls['count'] == 1:
            return valid_summary(throughTurnId='u2', turnCount=3), True
        raise ValueError('incremental summary failed')

    monkeypatch.setattr(context_selector, '_build_summary', build)
    config = compaction.CompactionConfig(
        buffer_tokens=100, keep_tokens=350, effective_window_tokens=1000)
    selection = select_context(
        history, snapshot=empty_snapshot(), assets={}, directory=tmp_path,
        preferences=None, runtime='deepseek', budget=1200, compaction=config)
    assert calls['count'] >= 2
    assert selection.summary is None
    assert selection.summary_changed is False
    events = selection.compaction_events
    assert not [event for event in events
                if event.get('phase') in {'compacted', 'fallback'}]
    assert not [event for event in events if event.get('type') == 'session.rebuild']
    failures = [event for event in events if event.get('phase') == 'failed']
    assert len(failures) == 1
    assert failures[0]['error'] == 'incremental summary failed'
    assert failures[0]['counted'] is False
    rendered = '\n'.join(item['content'] for item in selection.messages)
    assert 'Rolling summary checkpoint:' not in rendered
    assert rendered.rstrip().endswith('current')


def test_harness_compaction_events_are_normalized_deduplicated_and_counted():
    tracker = compaction.CompactionTracker()
    tracker.observe('pi', {'type': 'compaction_start', 'reason': 'threshold',
                           'tokensBefore': 50000})
    tracker.observe('pi', {'type': 'compaction_end', 'reason': 'threshold',
                           'firstKeptEntryId': 'entry-9', 'aborted': False})
    assert tracker.count == 1
    assert len([event for event in tracker.events
                if event['type'] == 'session.rebuild']) == 1
    assert tracker.evidence[0]['kind'] == 'pi.end'
    assert tracker.evidence[0]['tokensBefore'] == 50000
    assert tracker.events[0]['counted'] is False

    entry = compaction.CompactionTracker()
    entry.observe('pi', {'type': 'compaction', 'summary': 'old', 'firstKeptEntryId': 'e1',
                         'tokensBefore': 800})
    assert entry.count == 1
    assert entry.evidence[0]['kind'] == 'pi.entry'

    opencode = compaction.CompactionTracker()
    raw_part = {'type': 'message.part.updated', 'properties': {'part': {
        'id': 'part-1', 'type': 'compaction', 'messageID': 'msg-1',
        'time': {'time_compacting': True},
        'usage': {'dedupInputTokens': 100, 'dedupCacheReadTokens': 900,
                  'dedupCacheCreationTokens': 1000}}}}
    opencode.observe('opencode', raw_part)
    opencode.observe('opencode', {'type': 'message.part.updated', 'part': {
        'id': 'part-1', 'type': 'compaction', 'messageID': 'msg-1'}})
    opencode.observe('opencode', {'type': 'session.status', 'sessionID': 's1',
                                  'time_compacting': 12, 'part': {'id': 'part-1'}})
    assert opencode.count == 1
    assert opencode.evidence[0]['partId'] == 'part-1'
    counted_event = next(event for event in opencode.events
                         if event['type'] == 'compaction')
    cost = counted_event['cacheCost']
    assert cost['dedupCacheReadTokens'] == 900
    assert cost['dedupCacheCreationTokens'] == 1000
    assert cost['dedupInputTokens'] == 100
    assert cost['cacheHitRatio'] == 0.45

    codex = compaction.CompactionTracker()
    codex.observe('codex', {'type': 'item.started', 'item': {'id': 'c1', 'type': 'compaction'}})
    codex.observe('codex', {'type': 'item.updated', 'item': {'id': 'c1', 'type': 'compaction'}})
    codex.observe('codex', {'type': 'item.completed', 'item': {'id': 'c1', 'type': 'compaction'}})
    assert codex.count == 1
    assert codex.evidence[0]['itemType'] == 'compaction'
    assert codex.evidence[0]['itemId'] == 'c1'

    claude = compaction.CompactionTracker()
    block_event = {'type': 'assistant', 'message': {'id': 'm1', 'content': [
        {'type': 'compaction', 'content': 'summary'}]}, 'session_id': 's1'}
    claude.observe('claude', block_event)
    claude.observe('claude', block_event)
    assert claude.count == 1
    assert claude.evidence[0]['messageId'] == 'm1'
    assert claude.evidence[0]['blockType'] == 'compaction'
    claude.observe('claude', {'type': 'system', 'subtype': 'compact_boundary',
                              'uuid': 'sys-1', 'session_id': 's1'})
    assert claude.count == 2
    assert claude.evidence[1]['subtype'] == 'compact_boundary'

    deepseek = compaction.CompactionTracker()
    update = {'method': 'session/update', 'params': {
        'sessionId': 's1', 'update': {'sessionUpdate': 'compaction',
                                      'time_compacting': 5}}}
    deepseek.observe('deepseek', update)
    deepseek.observe('deepseek', update)
    assert deepseek.count == 1
    assert deepseek.evidence[0]['timeCompacting'] == 5


HARNESS_COMPACTION_FIXTURES = [
    (
        'pi',
        [
            {'type': 'compaction_start', 'reason': 'threshold', 'tokensBefore': 8000,
             'usage': {'inputTokens': 200, 'cacheReadTokens': 600,
                       'cacheCreationTokens': 200}},
            {'type': 'compaction_end', 'reason': 'threshold', 'aborted': False,
             'willRetry': False, 'firstKeptEntryId': 'entry-1',
             'result': {'tokensBefore': 8000}},
        ],
        1,
        'pi.end',
        True,
    ),
    (
        'opencode',
        [
            {'type': 'message.part.updated', 'properties': {'part': {
                'id': 'prt_1', 'messageID': 'msg_1', 'sessionID': 'ses_1',
                'type': 'compaction', 'time': {'time_compacting': True},
                'usage': {'dedupInputTokens': 100, 'dedupCacheReadTokens': 900,
                          'dedupCacheCreationTokens': 1000}}}},
            {'type': 'session.status', 'properties': {
                'sessionID': 'ses_1', 'part': {'id': 'prt_1'},
                'time': {'time_compacting': 12}}},
        ],
        1,
        'opencode.compaction_part',
        True,
    ),
    (
        'codex',
        [
            {'type': 'item.started', 'item': {'id': 'item_1', 'type': 'compaction'}},
            {'type': 'item.updated', 'item': {'id': 'item_1', 'type': 'compaction'}},
            {'type': 'item.completed', 'item': {'id': 'item_1', 'type': 'compaction',
                                                'summary': 'condensed'}},
        ],
        1,
        'codex.compaction_item',
        True,
    ),
    (
        'claude',
        [
            {'type': 'system', 'subtype': 'compact_boundary', 'uuid': 'sys_1',
             'session_id': 'ses_claude', 'compact_metadata': {
                 'trigger': 'auto', 'pre_tokens': 12000}},
        ],
        1,
        'claude.system_compaction',
        True,
    ),
    (
        'workbuddy',
        [
            {'type': 'assistant', 'session_id': 'ses_wb', 'message': {
                'id': 'msg_wb', 'content': [{'type': 'compaction', 'content': 'summary'}]}},
        ],
        1,
        'workbuddy.compaction_block',
        True,
    ),
    (
        'deepseek',
        [
            {'jsonrpc': '2.0', 'method': 'session/update', 'params': {
                'sessionId': 'ses_ds', 'update': {
                    'sessionUpdate': 'compaction', 'time_compacting': 5}}},
        ],
        1,
        'deepseek.compaction_update',
        False,
    ),
]


@pytest.mark.parametrize(
    'runtime, events, expected_count, expected_kind, checks_event_like',
    HARNESS_COMPACTION_FIXTURES)
def test_realistic_harness_compaction_fixtures(
        runtime, events, expected_count, expected_kind, checks_event_like):
    tracker = compaction.CompactionTracker()
    for raw in events:
        if checks_event_like:
            assert native.event_like(runtime, raw)
        tracker.observe(runtime, raw)
    assert tracker.count == expected_count
    assert tracker.evidence[0]['kind'] == expected_kind
    assert sum(event['type'] == 'session.rebuild' for event in tracker.events) == 1
    if runtime == 'pi':
        cost = next(event['cacheCost'] for event in tracker.events
                    if event['type'] == 'compaction' and event['counted'])
        assert cost['cacheReadTokens'] == 600
        assert cost['cacheCreationTokens'] == 200
        assert cost['inputTokens'] == 200
        assert cost['cacheHitRatio'] == 0.6
    if runtime == 'opencode':
        cost = next(event['cacheCost'] for event in tracker.events
                    if event['type'] == 'compaction' and event['counted'])
        assert cost['cacheReadTokens'] == 900
        assert cost['cacheCreationTokens'] == 1000
        assert cost['inputTokens'] == 100
        assert cost['cacheHitRatio'] == 0.45


def test_compaction_report_separates_harness_local_and_session_rebuild():
    tracker = compaction.CompactionTracker()
    tracker.observe('pi', {'type': 'compaction_start', 'reason': 'threshold'})
    tracker.observe('pi', {'type': 'compaction_end', 'reason': 'threshold'})
    local_compaction = compaction.compaction_event(
        source='local', phase='compacted', harness='pi', reason='buffer',
        evidence={'source': 'local', 'summaryId': 's1'},
        session_rebuild=True, counted=True)
    local_rebuild = compaction.session_rebuild_event(
        source='local', harness='pi', reason='buffer',
        evidence={'source': 'local', 'summaryId': 's1'})
    report = compaction.compaction_report(
        [*tracker.events, local_compaction, local_rebuild],
        config=compaction.CompactionConfig(buffer_tokens=150_000, keep_tokens=15_000),
        runtime='pi')
    assert report['mode'] == 'local'
    assert report['compactionCount'] == 1
    assert report['localCompactionCount'] == 1
    assert report['totalCompactionCount'] == 2
    assert len(report['compactionEvidence']) == 1
    assert len(report['localCompactionEvidence']) == 1
    assert report['sessionRebuildCount'] == 2
    assert report['cacheCost'] is None


def test_fingerprints_detect_rewrites_and_provider_changes():
    first = message('user', 'first', message_id='u1', runtime='pi', modelConfigId='m1',
                    model='a', runtimeModel='a')
    second = message('user', 'second', message_id='u2', runtime='pi', modelConfigId='m1',
                     model='a', runtimeModel='a')
    history = [first, message('assistant', 'one', message_id='a1'), second]
    current, resume = compaction.session_fingerprints(history, 'conv-1')
    assert current['conversationId'] == 'conv-1'
    assert current['lastUserMessageId'] == 'u2'
    assert current['turnCount'] == 2
    assert resume['lastUserMessageId'] == 'u1'
    assert resume['turnCount'] == 1
    assert compaction.session_fingerprints(
        history[:1], 'conv-1')[1] is None
    edited = [dict(first, text='edited'), message('assistant', 'one', message_id='a1'), second]
    assert compaction.session_fingerprints(edited, 'conv-1')[1] != resume
    assert compaction.provider_change(history) is None
    switched = [first, message('assistant', 'one'), dict(second, runtime='claude')]
    assert compaction.provider_change(switched) == 'provider_changed'
    model_switched = [first, message('assistant', 'one'), dict(second, runtimeModel='b')]
    assert compaction.provider_change(model_switched) == 'model_changed'


def test_cache_cost_subtracts_openai_cached_prompt_tokens():
    cost = compaction.cache_cost({
        'prompt_tokens': 1000,
        'prompt_tokens_details': {'cached_tokens': 750},
    })
    assert cost['inputTokens'] == 250
    assert cost['cacheReadTokens'] == 750
    assert cost['cacheHitRatio'] == 0.75


def test_cache_cost_does_not_subtract_anthropic_uncached_input_tokens():
    cost = compaction.cache_cost({
        'input_tokens': 100,
        'cache_read_input_tokens': 900,
    })
    assert cost['inputTokens'] == 100
    assert cost['cacheReadTokens'] == 900
    assert cost['cacheHitRatio'] == 0.9
    responses = compaction.cache_cost({
        'input_tokens': 1000,
        'input_tokens_details': {'cached_tokens': 750},
    })
    assert responses['inputTokens'] == 250
    assert responses['cacheReadTokens'] == 750
    assert responses['cacheHitRatio'] == 0.75


def test_cache_cost_preserves_zero_tokens():
    cost = compaction.cache_cost({
        'inputTokens': 0, 'cacheReadTokens': 0, 'cacheCreationTokens': 10})
    assert cost['inputTokens'] == 0
    assert cost['cacheReadTokens'] == 0
    assert cost['cacheCreationTokens'] == 10
    assert cost['cacheHitRatio'] == 0.0


def test_events_omit_cache_cost_when_usage_is_absent():
    event = compaction.compaction_event(
        source='local', phase='compacted', harness='pi', reason='buffer',
        evidence={'source': 'local'}, counted=True)
    rebuild = compaction.session_rebuild_event(
        source='local', harness='pi', reason='buffer', evidence={'source': 'local'})
    assert 'cacheCost' not in event
    assert 'cacheCost' not in rebuild
    priced = compaction.compaction_event(
        source='local', phase='compacted', harness='pi', reason='buffer',
        cache_cost_value={'inputTokens': 2})
    assert priced['cacheCost'] == {'inputTokens': 2}
    tracker = compaction.CompactionTracker()
    observed = tracker.observe('pi', {'type': 'compaction_start', 'reason': 'threshold'})
    assert all('cacheCost' not in record for record in observed)


def test_aborted_or_failed_pi_compaction_is_not_counted_or_rebuilt():
    for end in (
        {'type': 'compaction_end', 'reason': 'threshold', 'aborted': True},
        {'type': 'compaction_end', 'reason': 'threshold', 'aborted': False,
         'errorMessage': 'summarization failed'},
    ):
        tracker = compaction.CompactionTracker()
        tracker.observe('pi', {'type': 'compaction_start', 'reason': 'threshold',
                               'tokensBefore': 8000,
                               'usage': {'inputTokens': 200, 'cacheReadTokens': 600}})
        tracker.observe('pi', end)
        assert tracker.count == 0
        assert tracker.rebuild_required is False
        assert tracker.evidence == []
        assert not [event for event in tracker.events
                    if event.get('type') == 'session.rebuild'
                    or event.get('counted') is True]


def test_opencode_nested_properties_part_session_id():
    raw = {'type': 'message.part.updated', 'properties': {
        'part': {'sessionID': 'nested-part'}}}
    assert native._opencode_session_id(raw, None) == 'nested-part'
    assert native._opencode_session_id({'type': 'text'}, 'previous') == 'previous'


def test_pi_stray_end_and_deepseek_distinct_compactions_are_counted_once():
    pi = compaction.CompactionTracker()
    pi.observe('pi', {'type': 'compaction_start', 'reason': 'threshold'})
    pi.observe('pi', {'type': 'compaction_end', 'reason': 'threshold'})
    pi.observe('pi', {'type': 'compaction_end', 'reason': 'threshold'})
    pi.observe('pi', {'type': 'compaction_end', 'reason': 'threshold'})
    assert pi.count == 1
    assert sum(event['type'] == 'session.rebuild' for event in pi.events) == 1
    stray = compaction.CompactionTracker()
    stray.observe('pi', {'type': 'compaction_end', 'reason': 'threshold'})
    assert stray.count == 0
    assert not [event for event in stray.events if event['type'] == 'session.rebuild']

    deepseek = compaction.CompactionTracker()

    def update(payload):
        return {'method': 'session/update', 'params': {
            'sessionId': 's1', 'update': payload}}

    first = {'sessionUpdate': 'compaction', 'time_compacting': 5, 'tokensBefore': 1000}
    second = {'sessionUpdate': 'compaction', 'time_compacting': 9, 'tokensBefore': 2000}
    identified = {'sessionUpdate': 'compaction', 'compactionId': 'compact-2',
                  'time_compacting': True}
    deepseek.observe('deepseek', update(first))
    deepseek.observe('deepseek', update(first))
    assert deepseek.count == 1
    deepseek.observe('deepseek', update(second))
    deepseek.observe('deepseek', update(second))
    assert deepseek.count == 2
    deepseek.observe('deepseek', update(identified))
    deepseek.observe('deepseek', update(identified))
    assert deepseek.count == 3
    assert [entry['timeCompacting'] for entry in deepseek.evidence] == [5, 9, True]
    assert deepseek.evidence[2]['eventId'] == 'compact-2'
    assert deepseek.evidence[1]['tokensBefore'] == 2000


def test_model_gateway_usage_summary_reports_observed_cache_totals_only():
    gateway = ModelGateway({}, 'auto', 'token', 'project', 'turn')
    gateway._record_completion(200, {
        'promptTokens': 1000, 'cachedPromptTokens': 750,
        'cacheWritePromptTokens': 120, 'cacheMissPromptTokens': 250,
    })
    gateway._record_completion(400, None)
    summary = gateway.usage_summary()
    assert summary['promptTokens'] == 1000
    assert summary['cachedPromptTokens'] == 750
    assert summary['cacheWritePromptTokens'] == 120
    assert summary['cacheMissPromptTokens'] == 250
    assert summary['cacheHitRate'] == 0.75
    for unsupported in ('dedupCacheReadTokens', 'dedupCacheCreationTokens',
                        'dedupInputTokens', 'turnCacheReadMatchesResult', 'turnCostUsd'):
        assert unsupported not in summary
    cost = compaction.cache_cost(summary)
    assert cost['cacheReadTokens'] == 750
    assert cost['cacheCreationTokens'] == 120
    assert cost['inputTokens'] == 250
    assert cost['cacheHitRatio'] == 0.6696
    assert gateway.close() == summary


def test_run_context_fingerprint_resume_and_invalidation(tmp_path):
    selection = {'version': 1}
    directory = tmp_path / 'agent-runs' / 'pi-sessions' / str(uuid4())
    ctx = RunContext(
        runtime='pi', project_id=uuid4(), turn_id=uuid4(), session='s',
        directory=tmp_path, config=None, messages=[{'role': 'user', 'content': 'hi'}],
        selected_skills=[], conversation_id=uuid4(),
        session_fingerprint={'turnCount': 1}, resume_fingerprint={'turnCount': 0})
    ctx.save_native_session('native-1', selection)
    saved = json.loads((ctx.native_session_path() / 'session.json').read_text())
    assert saved['fingerprint'] == {'turnCount': 1}
    next_ctx = RunContext(
        runtime='pi', project_id=ctx.project_id, turn_id=uuid4(), session='s',
        directory=tmp_path, config=None, messages=[{'role': 'user', 'content': 'hi'}],
        selected_skills=[], conversation_id=ctx.conversation_id,
        resume_fingerprint={'turnCount': 1})
    assert next_ctx.native_session(selection)['sessionId'] == 'native-1'
    mismatch = RunContext(
        runtime='pi', project_id=ctx.project_id, turn_id=uuid4(), session='s',
        directory=tmp_path, config=None, messages=[{'role': 'user', 'content': 'hi'}],
        selected_skills=[], conversation_id=ctx.conversation_id,
        resume_fingerprint={'turnCount': 2})
    assert mismatch.native_session(selection) is None
    next_ctx.invalidate_native_session()
    assert not (ctx.native_session_path() / 'session.json').exists()


PI_COMPACTION_CLI = r'''import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if '--version' in args:
    print('1.6.0')
    raise SystemExit(0)
if '--list-models' in args:
    print(os.environ['PI_TABLE'], end='')
    raise SystemExit(0)
if args[:2] == ['auth', 'check']:
    raise SystemExit(0)
sys.stdin.read()
record = os.environ.get('PI_COMPACTION_RECORD')
if record:
    Path(record).write_text(json.dumps({'argv': args, 'cwd': os.getcwd()}))
def emit(value):
    print(json.dumps(value), flush=True)
emit({'type': 'session', 'version': 3, 'id': 'pi-session-1', 'cwd': os.getcwd()})
emit({'type': 'agent_start'})
emit({'type': 'message_start', 'message': {'role': 'assistant', 'content': []}})
emit({'type': 'compaction_start', 'reason': 'threshold', 'tokensBefore': 8000})
emit({'type': 'compaction_end', 'reason': 'threshold', 'aborted': False, 'willRetry': False,
      'firstKeptEntryId': 'entry-1', 'result': {'summary': 'condensed', 'tokensBefore': 8000}})
emit({'type': 'message_update', 'assistantMessageEvent': {'type': 'text_delta', 'delta': 'ok'}})
emit({'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'stop',
      'content': [{'type': 'text', 'text': 'ok'}]}})
emit({'type': 'agent_end', 'messages': [{'role': 'assistant', 'stopReason': 'stop',
      'content': [{'type': 'text', 'text': 'ok'}]}], 'willRetry': False})
emit({'type': 'agent_settled', 'aborted': False})
'''

PI_TABLE = '''provider       model                context  max-out  thinking  images
acme           think-fast           1M       32K      yes      yes
'''


def test_native_pi_compaction_trace_events_and_session_invalidation(
        tmp_path, monkeypatch):
    binary = python_cli(tmp_path / 'pi', PI_COMPACTION_CLI)
    monkeypatch.setattr('opendirector.agent.native.executable', lambda _: str(binary))
    monkeypatch.setattr('opendirector.agent.catalog.executable', lambda _: str(binary))
    monkeypatch.setenv('PI_COMPACTION_RECORD', str(tmp_path / 'record.json'))
    monkeypatch.setenv('PI_TABLE', PI_TABLE)
    directory = tmp_path / 'project'
    conversation_id = uuid4()
    selection = {'model': 'acme/think-fast', 'thinking': 'auto'}
    work_turn = uuid4()
    (directory / 'agent-runs' / str(work_turn) / 'work').mkdir(parents=True)
    first = RunContext(
        runtime='pi', project_id=uuid4(), turn_id=uuid4(), session='s',
        directory=directory, config=None, messages=[{'role': 'user', 'content': 'hi'}],
        selected_skills=[], conversation_id=conversation_id,
        runtime_model='acme/think-fast', thinking='auto',
        session_fingerprint={'turnCount': 1}, resume_fingerprint={'turnCount': 1})
    first.save_native_session('pi-session-1', selection, work_turn_id=work_turn)
    assert first.native_session_id(selection) == 'pi-session-1'

    async def collect(run):
        events = []
        async with aclosing(AgentRuntimes(None, None, None).stream(run)) as stream:
            async for event in stream:
                events.append(event)
        return events

    events = asyncio.run(collect(first))
    assert any(event.get('type') == 'delta' for event in events)
    assert [event['type'] for event in first.compaction_events] == [
        'compaction', 'session.rebuild', 'compaction']
    assert first.compaction_events[0]['counted'] is False
    assert first.compaction_events[0]['evidence']['kind'] == 'pi.start'
    assert first.compaction_events[0]['sessionRebuild'] is False
    assert first.compaction_events[1]['type'] == 'session.rebuild'
    assert first.compaction_events[2]['evidence']['kind'] == 'pi.end'
    assert first.compaction_events[2]['counted'] is True
    assert first.compaction_events[2]['sessionRebuild'] is True
    assert first.compaction_events[2]['evidence']['tokensBefore'] == 8000
    assert not first.native_session_path().joinpath('session.json').exists()
    trace = next(directory.glob(
        f'agent-runs/{first.turn_id}.pi.jsonl')).read_text().splitlines()
    raw = [json.loads(line) for line in trace]
    assert any(record.get('native', {}).get('type') == 'compaction_start'
               for record in raw)
    assert sum(1 for record in raw if record.get('type') == 'compaction'
               and record.get('source') == 'harness') == 2
    assert sum(1 for record in raw if record.get('type') == 'session.rebuild') == 1

    second = RunContext(
        runtime='pi', project_id=first.project_id, turn_id=uuid4(), session='s',
        directory=directory, config=None, messages=[{'role': 'user', 'content': 'next'}],
        selected_skills=[], conversation_id=conversation_id,
        runtime_model='acme/think-fast', thinking='auto',
        session_fingerprint={'turnCount': 2}, resume_fingerprint={'turnCount': 1})
    assert second.native_session(selection) is None


OPENCODE_COMPACTION_CLI = r'''import json, sys
sys.stdin.read()
def emit(value):
    print(json.dumps(value), flush=True)
emit({'type': 'message.part.updated', 'properties': {'part': {
    'id': 'part-1', 'messageID': 'msg-1', 'sessionID': 'session-1',
    'type': 'compaction', 'time': {'time_compacting': True},
    'usage': {'inputTokens': 100, 'cacheReadTokens': 900, 'cacheCreationTokens': 1000}}}})
emit({'type': 'message.part.updated', 'properties': {'part': {
    'id': 'part-1', 'messageID': 'msg-1', 'sessionID': 'session-1',
    'type': 'compaction'}}})
emit({'type': 'session.status', 'properties': {
    'sessionID': 'session-1', 'part': {'id': 'part-1'},
    'time': {'time_compacting': 12}}})
emit({'type': 'text', 'sessionID': 'session-1', 'part': {'type': 'text', 'text': 'ok'}})
emit({'type': 'step_finish', 'sessionID': 'session-1', 'part': {'reason': 'stop'}})
'''


def test_native_opencode_compaction_events_runtime_path_and_trace(tmp_path, monkeypatch):
    binary = python_cli(tmp_path / 'opencode', OPENCODE_COMPACTION_CLI)
    monkeypatch.setattr('opendirector.agent.native.executable', lambda _: str(binary))
    directory = tmp_path / 'project'
    conversation_id = uuid4()
    selection = {'model': 'test-model', 'thinking': 'auto'}
    work_turn = uuid4()
    (directory / 'agent-runs' / str(work_turn) / 'work').mkdir(parents=True)
    first = RunContext(
        runtime='opencode', project_id=uuid4(), turn_id=uuid4(), session='s',
        directory=directory, config=None, messages=[{'role': 'user', 'content': 'hi'}],
        selected_skills=[], conversation_id=conversation_id,
        runtime_model='test-model', thinking='auto',
        session_fingerprint={'turnCount': 1}, resume_fingerprint={'turnCount': 1})
    first.save_native_session('session-1', selection, work_turn_id=work_turn)
    assert first.native_session_id(selection) == 'session-1'

    async def collect(run):
        events = []
        async with aclosing(AgentRuntimes(None, None, None).stream(run)) as stream:
            async for event in stream:
                events.append(event)
        return events

    events = asyncio.run(collect(first))
    assert any(event.get('type') == 'delta' and event['text'] == 'ok' for event in events)
    assert [event['type'] for event in first.compaction_events] == [
        'compaction', 'session.rebuild', 'compaction', 'compaction']
    assert first.compaction_events[0]['counted'] is True
    assert first.compaction_events[0]['evidence']['kind'] == 'opencode.compaction_part'
    assert first.compaction_events[0]['evidence']['partId'] == 'part-1'
    assert first.compaction_events[0]['cacheCost']['cacheReadTokens'] == 900
    assert first.compaction_events[0]['cacheCost']['cacheCreationTokens'] == 1000
    assert first.compaction_events[0]['cacheCost']['inputTokens'] == 100
    assert first.compaction_events[0]['cacheCost']['cacheHitRatio'] == 0.45
    assert first.compaction_events[1]['type'] == 'session.rebuild'
    assert all(event['counted'] is False for event in first.compaction_events[2:])
    assert not first.native_session_path().joinpath('session.json').exists()
    trace = next(directory.glob(
        f'agent-runs/{first.turn_id}.opencode.jsonl')).read_text().splitlines()
    records = [json.loads(line) for line in trace]
    assert sum(1 for record in records
               if record.get('native', {}).get('type') == 'message.part.updated') == 2
    assert sum(1 for record in records
               if record.get('native', {}).get('type') == 'session.status') == 1
    assert sum(1 for record in records if record.get('type') == 'compaction'
               and record.get('source') == 'harness') == 3
    assert sum(1 for record in records if record.get('type') == 'session.rebuild') == 1
    assert not any(record.get('native', {}).get('type') == 'diagnostic'
                   for record in records)


async def empty_skills(*args):
    return []


@pytest.fixture
def compression_assistant(tmp_path, monkeypatch):
    contexts = []
    runs = []

    async def stream(self, run):
        contexts.append(run.messages)
        runs.append(run)
        yield {'type': 'delta', 'text': '已完成。'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    monkeypatch.setattr(agent, 'runtime_available', lambda _: True)
    monkeypatch.setattr(agent, 'skills', empty_skills)
    from opendirector.infrastructure.model_configs import ModelConfigs
    config = {'id': str(uuid4()), 'modelId': 'test-model', 'kind': 'agent',
              'url': 'http://models.test/v1', 'connectionType': 'api',
              'protocol': 'openai', 'authMode': 'none', 'apiKey': ''}
    monkeypatch.setattr(ModelConfigs, 'resolve', lambda *args: dict(config))
    with TestClient(create_app(LocalProjects(tmp_path)), headers={
            'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}) as client:
        pid = str(uuid4())
        root = f'/api/creation/projects/{pid}'
        assert client.post(root + '/commands', json={
            'type': 'project.create', 'projectId': pid,
            'commandId': str(uuid4()), 'payload': {'name': 'compaction'}}).status_code == 200
        assert client.post(root + '/open').status_code == 200
        yield client, root + '/assistant', contexts, runs


def send_turn(client, path, conversation_id, text, turn_id=None):
    response = client.post(path + '/turns', json={
        'id': turn_id or str(uuid4()), 'runtime': 'default',
        'conversationId': conversation_id, 'text': text})
    assert response.status_code == 200, response.text
    return response


def test_api_records_local_compaction_timing_trace_and_summary_ref(
        compression_assistant, monkeypatch, tmp_path):
    client, path, contexts, runs = compression_assistant
    monkeypatch.setenv('OPENDIRECTOR_COMPACTION_BUFFER_TOKENS', '120')
    monkeypatch.setenv('OPENDIRECTOR_COMPACTION_KEEP_TOKENS', '100')
    monkeypatch.setenv('OPENDIRECTOR_COMPACTION_EFFECTIVE_WINDOW_TOKENS', '2000')
    cid = client.get(path).json()['conversationId']
    send_turn(client, path, cid, 'first request ' + 'a' * 600)
    send_turn(client, path, cid, 'second request ' + 'b' * 600)
    turn_id = str(uuid4())
    response = send_turn(client, path, cid, 'third request ' + 'c' * 600, turn_id=turn_id)
    events = [json.loads(line[6:]) for line in response.text.splitlines()
              if line.startswith('data: ')]
    reply = events[-1]['conversation']['messages'][-1]
    assert reply['summaryRef'] is not None
    assert 'Rolling summary checkpoint:' in '\n'.join(
        item['content'] for item in contexts[-1])
    timing = json.loads(next(tmp_path.glob(f'**/agent-runs/timing/{turn_id}.json')).read_text())
    report = timing['summary']['compaction']
    assert report['mode'] == 'local'
    assert report['bufferTokens'] == 120
    assert report['keepTokens'] == 100
    assert report['localCompactionCount'] >= 1
    assert report['compactionCount'] == 0
    assert any(event['source'] == 'local' and event['phase'] == 'compacted'
               for event in report['events'])
    trace = next(tmp_path.glob(
        f'**/agent-runs/{turn_id}.{native.bundled_engine()}.jsonl')).read_text()
    records = [json.loads(line) for line in trace.splitlines() if line]
    assert any(record.get('type') == 'compaction' and record.get('source') == 'local'
               for record in records)
    assert any(record.get('type') == 'session.rebuild' and record.get('source') == 'local'
               for record in records)


def test_api_summary_write_failure_keeps_conversation_and_records_event(
        compression_assistant, monkeypatch, tmp_path):
    client, path, contexts, runs = compression_assistant
    monkeypatch.setenv('OPENDIRECTOR_COMPACTION_BUFFER_TOKENS', '120')
    monkeypatch.setenv('OPENDIRECTOR_COMPACTION_KEEP_TOKENS', '100')
    monkeypatch.setenv('OPENDIRECTOR_COMPACTION_EFFECTIVE_WINDOW_TOKENS', '2000')

    def fail_summary(*args, **kwargs):
        raise OSError('disk full during summary write')

    monkeypatch.setattr(agent.Conversations, 'append_summary', fail_summary)
    cid = client.get(path).json()['conversationId']
    send_turn(client, path, cid, 'first request ' + 'a' * 600)
    send_turn(client, path, cid, 'second request ' + 'b' * 600)
    session_directory = runs[-1].native_session_path()
    session_directory.mkdir(parents=True, exist_ok=True)
    session_file = session_directory / 'session.json'
    session_file.write_text(json.dumps({'sessionId': 'native-summary-failure'}))
    turn_id = str(uuid4())
    response = send_turn(client, path, cid, 'third request ' + 'c' * 600, turn_id=turn_id)
    events = [json.loads(line[6:]) for line in response.text.splitlines()
              if line.startswith('data: ')]
    reply = events[-1]['conversation']['messages'][-1]
    assert reply['status'] == 'complete'
    assert 'summaryRef' not in reply
    assert 'first request' not in '\n'.join(item['content'] for item in contexts[-1])
    assert runs[-1].rebuild_native_context is False
    assert session_file.exists()
    timing = json.loads(next(tmp_path.glob(f'**/agent-runs/timing/{turn_id}.json')).read_text())
    report = timing['summary']['compaction']
    failures = [event for event in report['events']
                if event.get('phase') == 'failed']
    assert len(failures) == 1
    assert failures[0]['reason'] == 'summary_failed'
    assert 'disk full during summary write' in failures[0]['error']
    assert failures[0]['counted'] is False
    assert report['localCompactionCount'] == 0
    assert report['sessionRebuildCount'] == 0
    assert not [event for event in report['events']
                if event.get('phase') in {'compacted', 'fallback'}
                or event.get('type') == 'session.rebuild']
    budget = timing['summary']['contextBudget']
    assert budget['summaryRef'] is None
    assert budget['strategy'] in {'shrunk_recent', 'current_only'}
    assert budget['compaction']['triggered'] is False
    assert budget['summaryTurns'] == 0
    assert budget['tokensEstimate'] == budget['bytes'] // 4
    summary_message = next(
        item for item in contexts[-1]
        if item.get('role') == 'system'
        and 'omitted after summary failure' in str(item.get('content') or ''))
    expected_summary_bytes = len(json.dumps(summary_message, ensure_ascii=False).encode('utf-8'))
    assert budget['layers']['summary']['bytes'] == expected_summary_bytes
    assert budget['layers']['summary']['tokens'] == expected_summary_bytes // 4
    layer_total = sum(layer['bytes'] for layer in budget['layers'].values())
    for layer in budget['layers'].values():
        assert layer['share'] == round(layer['bytes'] / layer_total, 6)
        assert layer['ratio'] == layer['share']
    assert not [event for event in budget['compactionEvents']
                if event.get('phase') == 'compacted'
                or event.get('type') == 'session.rebuild']
    assert any(event.get('phase') == 'failed'
               for event in budget['compactionEvents'])
    trace = next(tmp_path.glob(
        f'**/agent-runs/{turn_id}.{native.bundled_engine()}.jsonl')).read_text()
    records = [json.loads(line) for line in trace.splitlines() if line]
    assert not [record for record in records
                if record.get('type') == 'session.rebuild'
                or record.get('phase') in {'compacted', 'fallback'}]
    assert any(record.get('phase') == 'failed' for record in records)
    saved = client.get(path).json()
    assert all(not message.get('summaryRef') for message in saved['messages'])
    assert [message['text'] for message in saved['messages']
            if message['role'] == 'user'] == [
        'first request ' + 'a' * 600, 'second request ' + 'b' * 600,
        'third request ' + 'c' * 600]


def test_api_summary_failure_rolls_back_compressed_summary_stats(
        compression_assistant, monkeypatch, tmp_path):
    client, path, contexts, runs = compression_assistant
    monkeypatch.setenv('OPENDIRECTOR_COMPACTION_BUFFER_TOKENS', '120')
    monkeypatch.setenv('OPENDIRECTOR_COMPACTION_KEEP_TOKENS', '100')
    monkeypatch.setenv('OPENDIRECTOR_COMPACTION_EFFECTIVE_WINDOW_TOKENS', '2000')

    def fail_summary(*args, **kwargs):
        raise OSError('disk full during compressed summary write')

    monkeypatch.setattr(agent.Conversations, 'append_summary', fail_summary)
    real_select = agent.select_context
    expected = {}

    def select_with_compressed_summary(*args, **kwargs):
        selection = real_select(*args, **kwargs)
        if selection.summary is None:
            return selection
        expected['tombstones'] = int(selection.stats.get('tombstones') or 0)
        sections = dict(selection.summary['sections'])
        critical = sections.get('Critical Context') or ''
        sections['Critical Context'] = (
            f'{critical}\ntombstone asset-1: asset_missing' if critical
            else 'tombstone asset-1: asset_missing')
        bad = {**selection.summary, 'sections': sections}
        messages = []
        for item in selection.messages:
            if (item.get('role') == 'system'
                    and str(item.get('content') or '').startswith('Rolling summary checkpoint:')):
                messages.append({**item, 'content': (
                    str(item.get('content') or '')
                    + '\ntombstone asset-1: asset_missing')})
            else:
                messages.append(item)
        selection.stats['strategy'] = 'compressed_summary'
        selection.stats['degradation'] = ['compressed_summary']
        selection.stats['tombstones'] = expected['tombstones'] + 1
        return replace(
            selection, summary=bad, messages=messages,
            summary_ref={'id': bad['id'], 'throughTurnId': bad['throughTurnId'],
                         'turnCount': bad['turnCount']},
            summary_changed=True)

    monkeypatch.setattr(agent, 'select_context', select_with_compressed_summary)
    cid = client.get(path).json()['conversationId']
    send_turn(client, path, cid, 'first request ' + 'a' * 600)
    send_turn(client, path, cid, 'second request ' + 'b' * 600)
    turn_id = str(uuid4())
    response = send_turn(client, path, cid, 'third request ' + 'c' * 600, turn_id=turn_id)
    events = [json.loads(line[6:]) for line in response.text.splitlines()
              if line.startswith('data: ')]
    reply = events[-1]['conversation']['messages'][-1]
    assert reply['status'] == 'complete'
    assert 'summaryRef' not in reply
    timing = json.loads(next(tmp_path.glob(f'**/agent-runs/timing/{turn_id}.json')).read_text())
    budget = timing['summary']['contextBudget']
    assert budget['summaryRef'] is None
    assert budget['strategy'] in {'shrunk_recent', 'current_only'}
    assert 'compressed_summary' not in budget['degradation']
    assert 'dropped_summary' in budget['degradation']
    assert budget['tombstones'] == expected['tombstones']
    assert budget['compaction']['triggered'] is False
    assert not any('tombstone asset-1' in str(item.get('content') or '')
                   for item in contexts[-1])
    assert any('omitted after summary failure' in str(item.get('content') or '')
               for item in contexts[-1])


def test_api_rejected_summary_rolls_back_selection_and_keeps_native_session(
        compression_assistant, monkeypatch, tmp_path):
    client, path, contexts, runs = compression_assistant
    monkeypatch.setenv('OPENDIRECTOR_COMPACTION_BUFFER_TOKENS', '120')
    monkeypatch.setenv('OPENDIRECTOR_COMPACTION_KEEP_TOKENS', '100')
    monkeypatch.setenv('OPENDIRECTOR_COMPACTION_EFFECTIVE_WINDOW_TOKENS', '2000')
    cid = client.get(path).json()['conversationId']
    send_turn(client, path, cid, 'first request ' + 'a' * 600)
    send_turn(client, path, cid, 'second request ' + 'b' * 600)
    session_directory = runs[-1].native_session_path()
    session_directory.mkdir(parents=True, exist_ok=True)
    session_file = session_directory / 'session.json'
    session_file.write_text(json.dumps({'sessionId': 'native-summary-rejected'}))
    writes = []
    monkeypatch.setattr(
        agent.Conversations, 'append_summary',
        lambda *args, **kwargs: writes.append((args, kwargs)))
    real_select = agent.select_context

    def select_with_unpersistable_summary(*args, **kwargs):
        selection = real_select(*args, **kwargs)
        assert selection.summary is not None
        bad = {**selection.summary, 'complete': False}
        return replace(selection, summary=bad, summary_ref={
            'id': bad['id'], 'throughTurnId': bad['throughTurnId'],
            'turnCount': bad['turnCount']}, summary_changed=True)

    monkeypatch.setattr(agent, 'select_context', select_with_unpersistable_summary)
    turn_id = str(uuid4())
    response = send_turn(client, path, cid, 'third request ' + 'c' * 600, turn_id=turn_id)
    events = [json.loads(line[6:]) for line in response.text.splitlines()
              if line.startswith('data: ')]
    reply = events[-1]['conversation']['messages'][-1]
    assert reply['status'] == 'complete'
    assert 'summaryRef' not in reply
    assert writes == []
    assert runs[-1].rebuild_native_context is False
    assert session_file.exists()
    assert 'first request' not in '\n'.join(item['content'] for item in contexts[-1])
    assert any('omitted after summary failure' in item['content']
               for item in contexts[-1])
    assert not any(item['content'].startswith('Rolling summary checkpoint:')
                   for item in contexts[-1])
    timing = json.loads(next(tmp_path.glob(f'**/agent-runs/timing/{turn_id}.json')).read_text())
    report = timing['summary']['compaction']
    failures = [event for event in report['events']
                if event.get('phase') == 'rejected']
    assert len(failures) == 1
    assert failures[0]['reason'] == 'summary_failed'
    assert failures[0]['error'] == 'summary_truncated'
    assert failures[0]['counted'] is False
    assert report['localCompactionCount'] == 0
    assert report['sessionRebuildCount'] == 0
    assert not [event for event in report['events']
                if event.get('phase') in {'compacted', 'fallback'}
                or event.get('type') == 'session.rebuild']
    budget = timing['summary']['contextBudget']
    assert budget['summaryRef'] is None
    assert budget['strategy'] in {'shrunk_recent', 'current_only'}
    assert budget['compaction']['triggered'] is False
    assert not [event for event in budget['compactionEvents']
                if event.get('phase') in {'compacted', 'fallback'}
                or event.get('type') == 'session.rebuild']
    assert any(event.get('phase') == 'rejected'
               for event in budget['compactionEvents'])
    trace = next(tmp_path.glob(
        f'**/agent-runs/{turn_id}.{native.bundled_engine()}.jsonl')).read_text()
    records = [json.loads(line) for line in trace.splitlines() if line]
    assert not [record for record in records
                if record.get('type') == 'session.rebuild'
                or record.get('phase') in {'compacted', 'fallback'}]
    assert any(record.get('phase') == 'rejected' for record in records)
    saved = client.get(path).json()
    assert all(not message.get('summaryRef') for message in saved['messages'])
    assert [message['text'] for message in saved['messages']
            if message['role'] == 'user'] == [
        'first request ' + 'a' * 600, 'second request ' + 'b' * 600,
        'third request ' + 'c' * 600]


ACCEPTANCE_CONVERSATION_ID = UUID('00000000-0000-0000-0000-000000000582')
ACCEPTANCE_JOB_ID = UUID('00000000-0000-0000-0000-000000000701')
ACCEPTANCE_SPEC_ID = UUID('00000000-0000-0000-0000-000000000702')
ACCEPTANCE_FINGERPRINT = 'sha256:' + 'b' * 64
ACCEPTANCE_RECEIPT = (Path(__file__).resolve().parents[3] / 'docs' / 'development'
                      / 'issue-653-evidence' / 'issue-582-deterministic-acceptance.json')


def _acceptance_turn(index):
    if index == 0:
        user = message(
            'user',
            '不要删除主分支，必须保留资产。token: sk-abcdef123456\n'
            'step 0 request ' + 'u' * 3500,
            message_id='accept-user-0',
            runtime='pi', modelConfigId='m1', model='model-a', runtimeModel='model-a',
            assets=[{'id': 'asset-1', 'name': 'hero.png', 'assetRef': {
                'assetId': 'asset-1', 'revision': 2,
                'fingerprint': ACCEPTANCE_FINGERPRINT, 'kind': 'image'}}])
        assistant = message(
            'assistant', 'step 0 reply ' + 'a' * 3500,
            message_id='accept-assistant-0',
            tools=[{'id': 'call-1', 'name': 'generate_video', 'status': 'complete',
                    'arguments': {'jobId': str(ACCEPTANCE_JOB_ID), 'assetId': 'asset-1'},
                    'result': 'asset-1 ready'}])
        return user, assistant
    user = message(
        'user', f'step {index} request ' + 'u' * 3500,
        message_id=f'accept-user-{index}',
        runtime='pi', modelConfigId='m1', model='model-a', runtimeModel='model-a')
    assistant = message(
        'assistant', f'step {index} reply ' + 'a' * 3500,
        message_id=f'accept-assistant-{index}')
    return user, assistant


def _acceptance_receipt(tmp_path, monkeypatch):
    unfinished = SimpleNamespace(
        id=ACCEPTANCE_JOB_ID, status='running', phase='render',
        execution=SimpleNamespace(kind='video'),
        inputSnapshot=SimpleNamespace(spec=SimpleNamespace(id=ACCEPTANCE_SPEC_ID)),
        originItemId=None, externalTaskId='task-acceptance')
    snapshot = SimpleNamespace(jobs=[unfinished], generationSpecs=(), eventCursor=7)
    config = compaction.CompactionConfig(effective_window_tokens=200_000)
    native_config = compaction.CompactionConfig(mode='native', effective_window_tokens=200_000)
    conversation = []
    prior_summaries = []
    events = []
    metrics = []
    completed = 0
    selection = None
    max_turns = 30
    for index in range(max_turns):
        user, assistant = _acceptance_turn(index)
        history = [*conversation, user]
        full = select_context(
            history, snapshot=snapshot, assets={}, directory=tmp_path,
            preferences=None, runtime='pi', budget=10_000_000,
            conversation_id=ACCEPTANCE_CONVERSATION_ID, compaction=native_config)
        selection = select_context(
            history, snapshot=snapshot, assets={}, directory=tmp_path,
            preferences=None, runtime='pi', budget=10_000_000,
            prior_summaries=prior_summaries,
            conversation_id=ACCEPTANCE_CONVERSATION_ID, compaction=config)
        events.extend(dict(event) for event in selection.compaction_events)
        if selection.summary is not None:
            prior_summaries = [selection.summary]
        if selection.messages and selection.messages[-1].get('role') == 'user' \
                and selection.stats.get('strategy') != 'budget_exceeded':
            completed += 1
        metrics.append({
            'turn': index + 1,
            'fullHistoryTokens': full.stats['tokensEstimate'],
            'fullOccupancyPct': round(
                full.stats['tokensEstimate'] / config.effective_window_tokens * 100, 2),
            'selectedTokens': selection.stats['tokensEstimate'],
            'selectedOccupancyPct': round(
                selection.stats['tokensEstimate'] / config.effective_window_tokens * 100, 2),
            'strategy': selection.stats['strategy'],
            'recentTurns': selection.stats['recentTurns'],
            'summaryTurns': selection.stats['summaryTurns'],
            'summaryPresent': selection.summary is not None,
            'compactionTriggered': selection.stats['compaction']['triggered'],
        })
        conversation.extend([user, assistant])
        if sum(1 for metric in metrics if metric['compactionTriggered']) >= 3:
            break
    triggered = [index for index, metric in enumerate(metrics)
                 if metric['compactionTriggered']]
    if not triggered:
        raise AssertionError('deterministic scenario did not trigger compaction')
    first = triggered[0]
    rendered = '\n'.join(item.get('content') or '' for item in selection.messages)
    summary = selection.summary
    invariants = {
        'summarySchemaValid': compaction.summary_problem(summary) is None,
        'summarySections': sorted((summary or {}).get('sections', {})) == sorted(SUMMARY_SECTIONS),
        'assetIdPreserved': 'asset-1' in rendered,
        'fingerprintPreserved': ACCEPTANCE_FINGERPRINT in rendered,
        'userVetoPreserved': '不要删除主分支' in rendered,
        'providerTokenPreserved': 'sk-abcdef123456' in rendered,
        'unfinishedJobPreserved': (
            str(ACCEPTANCE_JOB_ID) in rendered and str(ACCEPTANCE_SPEC_ID) in rendered),
        'toolIntentAndResultPreserved': (
            'generate_video' in rendered and 'asset-1 ready' in rendered),
        'latestCompleteTurnRetained': f'step {len(metrics) - 2} reply' in rendered,
        'noEmptyReplyPlaceholder': '[empty reply]' not in rendered,
    }
    local_report = compaction.compaction_report(events, config=config, runtime='pi')
    defaults_1m = compaction.compaction_config({})
    defaults_200k = compaction.compaction_config({
        'OPENDIRECTOR_COMPACTION_EFFECTIVE_WINDOW_TOKENS': '200000'})

    directory = tmp_path / 'native-project'
    binary = python_cli(tmp_path / 'pi', PI_COMPACTION_CLI)
    monkeypatch.setattr('opendirector.agent.native.executable', lambda _: str(binary))
    monkeypatch.setattr('opendirector.agent.catalog.executable', lambda _: str(binary))
    monkeypatch.setenv('PI_COMPACTION_RECORD', str(tmp_path / 'record.json'))
    monkeypatch.setenv('PI_TABLE', PI_TABLE)
    harness_selection = {'model': 'acme/think-fast', 'thinking': 'auto'}
    native_project = UUID('00000000-0000-0000-0000-000000000703')
    native_conversation = UUID('00000000-0000-0000-0000-000000000704')
    native_turn = UUID('00000000-0000-0000-0000-000000000705')
    native_work = UUID('00000000-0000-0000-0000-000000000706')
    (directory / 'agent-runs' / str(native_work) / 'work').mkdir(parents=True)
    run = RunContext(
        runtime='pi', project_id=native_project, turn_id=native_turn, session='s',
        directory=directory, config=None, messages=[{'role': 'user', 'content': 'hi'}],
        selected_skills=[], conversation_id=native_conversation,
        runtime_model='acme/think-fast', thinking='auto',
        session_fingerprint={'turnCount': 1}, resume_fingerprint={'turnCount': 1})
    run.save_native_session('pi-session-1', harness_selection, work_turn_id=native_work)

    async def collect(context):
        observed = []
        async with aclosing(AgentRuntimes(None, None, None).stream(context)) as stream:
            async for event in stream:
                observed.append(event)
        return observed

    runtime_events = asyncio.run(collect(run))
    trace = next(directory.glob(
        f'agent-runs/{run.turn_id}.pi.jsonl')).read_text(encoding='utf-8').splitlines()
    records = [json.loads(line) for line in trace]
    resume = RunContext(
        runtime='pi', project_id=native_project, turn_id=UUID(
            '00000000-0000-0000-0000-000000000707'),
        session='s', directory=directory, config=None,
        messages=[{'role': 'user', 'content': 'next'}], selected_skills=[],
        conversation_id=native_conversation, runtime_model='acme/think-fast',
        thinking='auto', session_fingerprint={'turnCount': 2},
        resume_fingerprint={'turnCount': 1})
    harness_report = compaction.compaction_report(
        run.compaction_events, config=native_config, runtime='pi')
    triggers = [metrics[index] for index in triggered]
    return {
        'issue': 582,
        'deterministic': True,
        'evidenceClass': 'local-selector-and-fake-pi-harness',
        'realProviderLongTaskCalibration': 'open',
        'parameters': {
            'defaultEffectiveWindowTokens': defaults_1m.effective_window_tokens,
            'defaultBufferTokens': defaults_1m.effective_buffer_tokens(),
            'defaultKeepTokens': defaults_1m.effective_keep_tokens(),
            'window200kBufferTokens': defaults_200k.effective_buffer_tokens(),
            'window200kKeepTokens': defaults_200k.effective_keep_tokens(),
            'scenarioEffectiveWindowTokens': config.effective_window_tokens,
            'scenarioBufferTokens': config.effective_buffer_tokens(),
            'scenarioKeepTokens': config.effective_keep_tokens(),
            'harnessAutocompactBufferTokens': 33_000,
            'bufferDistinctFromHarnessBuffer': (
                defaults_200k.effective_buffer_tokens() != 33_000),
            'mode': config.mode,
        },
        'completion': {
            'completedTurns': completed,
            'totalTurns': len(metrics),
            'completionRate': round(completed / len(metrics), 4),
        },
        'occupancy': {
            'effectiveWindowTokens': config.effective_window_tokens,
            'beforeTrigger': metrics[first - 1],
            'firstTriggered': metrics[first],
            'final': metrics[-1],
            'triggeredTurns': len(triggered),
            'triggeredMetrics': triggers,
        },
        'turnMetrics': metrics,
        'compaction': {
            'localCompactionCount': local_report['localCompactionCount'],
            'harnessCompactionCount': local_report['compactionCount'],
            'totalCompactionCount': local_report['totalCompactionCount'],
            'sessionRebuildCount': local_report['sessionRebuildCount'],
            'cacheCostOmittedWithoutUsage': all(
                'cacheCost' not in event for event in events),
            'eventsByTurn': [metric['turn'] for metric in metrics
                             if metric['compactionTriggered']],
        },
        'quality': {
            **invariants,
            'allInvariantsHold': all(invariants.values()),
        },
        'fakeHarness': {
            'runtime': 'pi',
            'completed': any(event.get('type') == 'delta' and event.get('text') == 'ok'
                             for event in runtime_events),
            'eventTypes': [event['type'] for event in run.compaction_events],
            'normalizedCompactionCount': harness_report['compactionCount'],
            'localCompactionCount': harness_report['localCompactionCount'],
            'totalCompactionCount': harness_report['totalCompactionCount'],
            'sessionRebuildCount': harness_report['sessionRebuildCount'],
            'cacheCostOmittedWithoutUsage': all(
                'cacheCost' not in event for event in run.compaction_events),
            'rawTraceCompactionRecords': sum(
                1 for record in records
                if record.get('native', {}).get('type') in {'compaction_start', 'compaction_end'}),
            'normalizedTraceCompactionRecords': sum(
                1 for record in records
                if record.get('type') == 'compaction' and record.get('source') == 'harness'),
            'normalizedTraceRebuildRecords': sum(
                1 for record in records if record.get('type') == 'session.rebuild'),
            'nativeSessionInvalidated': not run.native_session_path().joinpath(
                'session.json').exists(),
            'resumeReturnsNone': resume.native_session(harness_selection) is None,
        },
    }


def test_issue_582_deterministic_acceptance_receipt(tmp_path, monkeypatch):
    receipt = _acceptance_receipt(tmp_path, monkeypatch)
    stored = json.loads(ACCEPTANCE_RECEIPT.read_text(encoding='utf-8'))
    assert stored == receipt
    assert receipt['deterministic'] is True
    assert receipt['realProviderLongTaskCalibration'] == 'open'
    assert receipt['completion']['completedTurns'] == receipt['completion']['totalTurns']
    assert receipt['completion']['completionRate'] == 1.0
    assert receipt['parameters'] == {
        'defaultEffectiveWindowTokens': 1_000_000,
        'defaultBufferTokens': 150_000,
        'defaultKeepTokens': 15_000,
        'window200kBufferTokens': 30_000,
        'window200kKeepTokens': 15_000,
        'scenarioEffectiveWindowTokens': 200_000,
        'scenarioBufferTokens': 30_000,
        'scenarioKeepTokens': 15_000,
        'harnessAutocompactBufferTokens': 33_000,
        'bufferDistinctFromHarnessBuffer': True,
        'mode': 'local',
    }
    assert receipt['compaction']['localCompactionCount'] >= 3
    assert receipt['compaction']['harnessCompactionCount'] == 0
    assert receipt['compaction']['sessionRebuildCount'] == \
        receipt['compaction']['localCompactionCount']
    assert receipt['compaction']['cacheCostOmittedWithoutUsage'] is True
    assert receipt['quality']['allInvariantsHold'] is True
    assert receipt['occupancy']['beforeTrigger']['compactionTriggered'] is False
    assert receipt['occupancy']['firstTriggered']['compactionTriggered'] is True
    assert receipt['occupancy']['firstTriggered']['summaryPresent'] is True
    assert receipt['occupancy']['firstTriggered']['selectedTokens'] < \
        receipt['occupancy']['firstTriggered']['fullHistoryTokens']
    assert receipt['fakeHarness']['completed'] is True
    assert receipt['fakeHarness']['normalizedCompactionCount'] == 1
    assert receipt['fakeHarness']['localCompactionCount'] == 0
    assert receipt['fakeHarness']['sessionRebuildCount'] == 1
    assert receipt['fakeHarness']['cacheCostOmittedWithoutUsage'] is True
    assert receipt['fakeHarness']['rawTraceCompactionRecords'] == 2
    assert receipt['fakeHarness']['normalizedTraceCompactionRecords'] == 2
    assert receipt['fakeHarness']['normalizedTraceRebuildRecords'] == 1
    assert receipt['fakeHarness']['nativeSessionInvalidated'] is True
    assert receipt['fakeHarness']['resumeReturnsNone'] is True
