"""Budgeted context selection, execution summaries and frozen reference rendering."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any
from uuid import UUID, uuid5

from pydantic import ValidationError

from opendirector.agent import compaction as compaction_runtime
from opendirector.agent.budget import (
    ContextBudgetError,
    context_budget_bytes,
    estimate_context,
    format_bytes,
    omitted_note,
)
from opendirector.agent.compaction import SUMMARY_SECTIONS, CompactionConfig
from opendirector.agent.references import TurnReference
from opendirector.agent.tools import runtime_instructions

DEFAULT_RECENT_TURNS = 4
LAYER_ORDER = ('system', 'current', 'state', 'recent', 'summary', 'references')
_VETO_MARKERS = (
    '必须', '不要', '不得', '禁止', '禁用', '否决', '拒绝', '取消', '记住', '偏好',
    '保持', 'prefer', 'must', 'never', 'always', 'remember', 'keep ', 'use ',
    'veto', 'do not', "don't", 'must not', 'not allowed',
)
_TOKEN_PATTERN = re.compile(
    r'(?i)(?:bearer\s+\S+|sk-[A-Za-z0-9_-]{8,}|'
    r'(?:api[_-]?key|access[_-]?token|provider[_-]?token|token|secret|password|密码|令牌)\s*[:=：]\s*\S+)'
)
_REFERENCE_INSTRUCTION = (
    '\nThese are asset references, not visual observations. '
    'Inspect media with available tools before describing its contents.'
)
_PREFERENCE_INSTRUCTION = (
    '\nUse these models for new generation unless the user explicitly requests another. '
    'If unavailable or unsuitable, explain and ask before substituting. '
    'Keep existing nodes on their configured models unless the user requests a change.'
)
_STATUS_ANNOTATED = {'stopped', 'interrupted'}
_TOOL_OBJECT_KEYS = (
    'jobId', 'assetId', 'taskId', 'itemId', 'specId', 'editorId', 'objectId',
    'commandId', 'projectId', 'queryId',
)


@dataclass(frozen=True)
class Selection:
    messages: list[dict]
    stats: dict
    summary: dict | None
    summary_ref: dict | None
    summary_changed: bool
    rebuild: bool
    compaction_events: tuple[dict, ...] = ()


def _first_line(value: Any, limit: int = 160) -> str:
    if not isinstance(value, str):
        value = '' if value is None else str(value)
    line = ' '.join(value.split())
    return line if len(line) <= limit else line[:limit - 1] + '…'


def _collapsed(value: Any, limit: int = 160) -> str:
    if value is None:
        return '-'
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            text = str(value)
    text = ' '.join(text.split())
    if not text:
        return '-'
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _related_object_id(tool: dict) -> str | None:
    for container in (tool, tool.get('arguments'), tool.get('result')):
        if not isinstance(container, dict):
            continue
        for key in _TOOL_OBJECT_KEYS:
            value = container.get(key)
            if isinstance(value, (str, int)) and str(value):
                return str(value)
    result = tool.get('result')
    if isinstance(result, str):
        try:
            parsed = json.loads(result)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            for key in _TOOL_OBJECT_KEYS:
                value = parsed.get(key)
                if isinstance(value, (str, int)) and str(value):
                    return str(value)
    return None


def _tool_receipt(tool: dict) -> dict:
    allowed = (
        'id', 'name', 'status', 'arguments', 'result', 'resultTruncated', 'error',
        'code', 'errorCode', 'message', 'taskId', 'waitOutcome', 'jobId', 'assetId',
        'objectId', 'itemId', 'specId',
    )
    return {key: tool[key] for key in allowed if key in tool}


def _tool_summary_line(tool: dict) -> str:
    name = tool.get('name') or tool.get('id') or 'tool'
    status = tool.get('status') or 'unknown'
    code = tool.get('errorCode') or tool.get('code') or '-'
    object_id = _related_object_id(tool) or '-'
    result = tool.get('result')
    if result is None or result == '':
        result = tool.get('error') or tool.get('message') or tool.get('waitOutcome')
    return (f'- {name}: status={status}; code={code}; objectId={object_id}; '
            f'result={_collapsed(result)}')


def _group_turns(messages: list[dict]) -> list[list[dict]]:
    turns: list[list[dict]] = []
    for message in messages:
        if message.get('role') == 'user' or not turns:
            turns.append([message])
        else:
            turns[-1].append(message)
    return turns


def _turn_user(turn: list[dict]) -> dict | None:
    return next((message for message in turn if message.get('role') == 'user'), None)


def _turn_user_id(turn: list[dict]) -> str | None:
    user = _turn_user(turn)
    return str(user.get('id')) if user and user.get('id') is not None else None


def _asset_problem(asset_id: Any, fingerprint: Any, revision: Any, kind: Any,
                   assets: dict[str, Any]) -> tuple[Any, str | None]:
    if asset_id is None:
        return None, 'asset_missing'
    asset = assets.get(str(asset_id))
    if asset is None:
        return asset, 'asset_missing'
    if fingerprint is not None and str(fingerprint) != asset.fingerprint:
        return asset, 'fingerprint_mismatch'
    if revision is not None:
        try:
            if int(revision) > int(asset.revision):
                return asset, 'revision_unavailable'
        except (TypeError, ValueError):
            return asset, 'revision_invalid'
    if kind is not None and kind != asset.kind:
        return asset, 'kind_mismatch'
    return asset, None


def _attachment_frozen(attachment: dict) -> tuple[dict, Any, Any, Any, Any]:
    frozen = attachment.get('assetRef')
    if isinstance(frozen, dict):
        return ({
            **frozen,
        }, frozen.get('assetId') or frozen.get('id') or attachment.get('id'),
            frozen.get('fingerprint', attachment.get('fingerprint')),
            frozen.get('revision', attachment.get('revision')),
            frozen.get('kind', attachment.get('kind')))
    asset_id = attachment.get('id') or attachment.get('assetId')
    fingerprint = attachment.get('fingerprint')
    revision = attachment.get('revision')
    kind = attachment.get('kind')
    frozen = {'assetId': str(asset_id) if asset_id is not None else None,
              'fingerprint': fingerprint, 'revision': revision, 'kind': kind}
    return frozen, asset_id, fingerprint, revision, kind


def _tombstone_reference(raw: Any, reason: str, frozen: Any) -> dict:
    entry = ({key: value for key, value in raw.items() if key != 'pinned'}
             if isinstance(raw, dict) else {'raw': raw})
    entry['status'] = 'tombstone'
    entry['tombstone'] = {'reason': reason, 'assetRef': frozen}
    entry['pinned'] = {'binding': 'tombstone', 'status': 'tombstone', 'reason': reason}
    return entry


def _attachment_tombstone(attachment: dict, frozen: dict, asset_id: Any,
                          revision: Any, kind: Any, reason: str) -> dict:
    return {
        'id': str(asset_id) if asset_id is not None else None,
        'name': attachment.get('name'),
        'kind': kind or attachment.get('kind') or 'unknown',
        'status': 'tombstone',
        'tombstone': {'reason': reason, 'assetRef': {
            'assetId': str(asset_id) if asset_id is not None else None,
            'revision': revision,
            'fingerprint': frozen.get('fingerprint'),
            'kind': kind or attachment.get('kind'),
        }},
        'assetRef': frozen,
    }


def _render_references(message: dict, assets: dict[str, Any], directory: Path | None) -> tuple[str, list[str]]:
    additions = []
    tombstones = []
    bound = []
    for raw in message.get('turnReferences') or []:
        frozen = raw.get('asset') if isinstance(raw, dict) else None
        try:
            reference = TurnReference.model_validate(raw)
        except (ValidationError, TypeError, ValueError):
            entry = _tombstone_reference(raw, 'reference_invalid', frozen)
            bound.append(entry)
            tombstones.append(entry)
            continue
        _, problem = _asset_problem(reference.asset.assetId, reference.asset.fingerprint,
                                    reference.asset.revision, reference.asset.kind, assets)
        if problem is not None:
            entry = _tombstone_reference(reference.model_dump(mode='json', exclude_none=True),
                                         problem, reference.asset.model_dump(mode='json'))
            bound.append(entry)
            tombstones.append(entry)
            continue
        bound.append(reference.observation())
    if bound:
        additions.append('\nProject references in chat order: ' + json.dumps(bound, ensure_ascii=False))
    references = []
    for attachment in message.get('assets') or []:
        if not isinstance(attachment, dict):
            continue
        frozen, asset_id, fingerprint, revision, kind = _attachment_frozen(attachment)
        asset, problem = _asset_problem(asset_id, fingerprint, revision, kind, assets)
        if problem is not None:
            entry = _attachment_tombstone(attachment, frozen, asset_id, revision, kind, problem)
            references.append(entry)
            tombstones.append(entry)
            continue
        references.append({
            'id': str(asset.id),
            'name': attachment.get('name') or asset.name,
            'kind': asset.kind,
            'path': str((directory / asset.path).resolve()) if directory is not None else asset.path,
            'metadata': asset.metadata.model_dump(mode='json', exclude_none=True),
        })
    if references:
        additions.append('\nReferenced project assets: ' + json.dumps(references, ensure_ascii=False))
        additions.append(_REFERENCE_INSTRUCTION)
    return ''.join(additions), tombstones


def _message_text(message: dict) -> str:
    text = message.get('text')
    if not isinstance(text, str):
        text = '' if text is None else str(text)
    status = message.get('status')
    role = message.get('role')
    if status in _STATUS_ANNOTATED:
        base = text if text.strip() else '[interrupted]'
        return base + f'\n[status: {status}]'
    if not text.strip() and role == 'assistant':
        return '[empty reply]'
    return text


def _render_message(message: dict, *, full_tools: bool, assets: dict[str, Any],
                    directory: Path | None,
                    decisions_by_message: dict[str, dict] | None = None) -> dict:
    content = _message_text(message)
    tools = [tool for tool in message.get('tools') or [] if isinstance(tool, dict)]
    if message.get('role') == 'assistant' and tools:
        if full_tools:
            content += '\nTool receipts: ' + json.dumps(
                [_tool_receipt(tool) for tool in tools], ensure_ascii=False)
        else:
            content += '\nExecution summary:\n' + '\n'.join(_tool_summary_line(tool) for tool in tools)
    decision = None
    if message.get('role') == 'assistant' and decisions_by_message:
        decision = decisions_by_message.get(str(message.get('id')))
        if decision is not None:
            content += ('\nAsked user decision (' + decision['requestId'] + '): '
                        + json.dumps(decision.get('questions', []), ensure_ascii=False))
    references, tombstones = _render_references(message, assets, directory)
    content += references
    return {
        'message': {'role': message.get('role'), 'content': content},
        'references': references,
        'tombstones': tombstones,
        'hasTools': bool(tools),
        'decision': decision,
    }


def _render_turn(turn: list[dict], *, full_tools: bool, assets: dict[str, Any],
                 directory: Path | None,
                 decisions_by_message: dict[str, dict] | None = None) -> list[dict]:
    records: list[dict] = []
    for message in turn:
        record = _render_message(message, full_tools=full_tools, assets=assets,
                                 directory=directory,
                                 decisions_by_message=decisions_by_message)
        decision = record.pop('decision', None)
        records.append(record)
        if decision is not None and decision.get('status') == 'completed':
            records.append({
                'message': {
                    'role': 'user',
                    'content': ('Previous answers to decision (' + decision['requestId'] + '): '
                                + json.dumps(decision.get('answers', {}), ensure_ascii=False)),
                },
                'references': '',
                'tombstones': [],
                'hasTools': False,
            })
    return records


def _segment_and_reference_content(history: list[dict], current_segment: dict | None,
                                   reference_message: dict | None, assets: dict[str, Any],
                                   directory: Path | None,
                                   current_is_last: bool) -> tuple[str, str, list[dict]]:
    if current_segment is None and (not reference_message or current_is_last):
        return '', '', []
    task = current_segment['task'] if current_segment else None
    original_request = refinement_request = None
    if current_segment is not None:
        for message in history:
            if message.get('role') != 'user':
                continue
            text = message.get('text') or '(empty reply)'
            if message.get('id') == task.get('taskId'):
                original_request = text
            elif message.get('id') == task.get('latestTurnId'):
                refinement_request = text
    parts: list[str] = []
    if current_segment is not None:
        from opendirector.agent.decisions import (
            build_continuation_prompt_block,
            build_execution_prompt_block,
        )
        block = (build_continuation_prompt_block(task, current_segment['decision'])
                 if current_segment['kind'] == 'continuation' else build_execution_prompt_block(task))
        if original_request:
            block += '\n\nOriginal request for this task:\n' + original_request
        if refinement_request:
            block += '\n\nLatest user refinement request for this decision:\n' + refinement_request
        parts.append(block)
    sources = ''
    tombstones: list[dict] = []
    if reference_message:
        sources, tombstones = _render_references(reference_message, assets, directory)
        if sources:
            parts.append('\n\nCurrent task inputs:' + sources)
    return ''.join(parts), sources, tombstones


def _preferences_suffix(preferences: dict | None) -> str:
    if not preferences:
        return ''
    return ('\nUser model preferences for this turn: ' + json.dumps(preferences, ensure_ascii=False)
            + _PREFERENCE_INSTRUCTION)


def _tombstone_line(entry: dict) -> str:
    return f'tombstone {entry.get("name") or entry.get("id")}: {entry.get("tombstone", {}).get("reason")}'


def _turn_info(turn: list[dict], assets: dict[str, Any], directory: Path | None) -> dict:
    user = next((message for message in turn if message.get('role') == 'user'), None)
    assistant = [message for message in turn if message.get('role') == 'assistant']
    user_text = _first_line(user.get('text') if user else '')
    raw_user_text = user.get('text') if user and isinstance(user.get('text'), str) else ''
    assistant_text = ''
    blocked = []
    tools = []
    tombstones = []
    references = []
    vetoes = []
    tokens = []
    for line in raw_user_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if any(marker in stripped.casefold() for marker in _VETO_MARKERS):
            vetoes.append(stripped)
        tokens.extend(match.group(0) for match in _TOKEN_PATTERN.finditer(stripped))
    for message in assistant:
        text = _first_line(message.get('text'))
        if text:
            assistant_text = text
        status = message.get('status')
        if status in _STATUS_ANNOTATED:
            blocked.append(f'{_first_line(message.get("id"))} {status}: {text or "[interrupted]"}')
        for tool in message.get('tools') or []:
            if not isinstance(tool, dict):
                continue
            tools.append(tool)
            if tool.get('status') == 'failed':
                blocked.append(_tool_summary_line(tool))
    for message in turn:
        _, found = _render_references(message, assets, directory)
        tombstones.extend(found)
        for attachment in message.get('assets') or []:
            if not isinstance(attachment, dict):
                continue
            frozen, asset_id, fingerprint, revision, kind = _attachment_frozen(attachment)
            if asset_id is None and fingerprint is None:
                continue
            references.append(
                f'ref assetId={asset_id} fingerprint={fingerprint} revision={revision} kind={kind}')
        for raw in message.get('turnReferences') or []:
            if not isinstance(raw, dict):
                continue
            frozen = raw.get('asset') if isinstance(raw.get('asset'), dict) else {}
            asset_id = frozen.get('assetId') or raw.get('assetId')
            fingerprint = frozen.get('fingerprint') or raw.get('fingerprint')
            revision = frozen.get('revision') or raw.get('revision')
            kind = frozen.get('kind') or raw.get('kind')
            if asset_id is None and fingerprint is None:
                continue
            references.append(
                f'ref assetId={asset_id} fingerprint={fingerprint} revision={revision} kind={kind}')
    return {'user': user_text, 'assistant': assistant_text, 'blocked': blocked,
            'tools': tools, 'tombstones': tombstones,
            'references': references, 'vetoes': vetoes, 'tokens': tokens,
            'user_id': _turn_user_id(turn)}


def _parse_sections(prior: dict | None) -> dict[str, list[str]]:
    sections = {name: [] for name in SUMMARY_SECTIONS}
    if not isinstance(prior, dict):
        return sections
    raw = prior.get('sections')
    if isinstance(raw, dict):
        for name in SUMMARY_SECTIONS:
            value = raw.get(name)
            if isinstance(value, list):
                sections[name] = [str(item) for item in value if str(item)]
            elif isinstance(value, str):
                sections[name] = [line for line in value.splitlines() if line]
    elif isinstance(prior.get('text'), str):
        sections['Critical Context'] = [prior['text']]
    return sections


def _unique_append(lines: list[str], values: list[str], limit: int) -> list[str]:
    merged = list(lines)
    for value in values:
        if value and value not in merged:
            merged.append(value)
    if limit <= 0:
        return []
    if len(merged) > limit:
        if limit == 1:
            return [f'… {len(merged)} earlier entries omitted']
        head_count = 0 if limit == 2 else max(1, (limit - 1) // 4)
        tail_count = limit - 1 - head_count
        head = merged[:head_count]
        tail = merged[-tail_count:] if tail_count else []
        omitted = len(merged) - head_count - tail_count
        merged = [*head, f'… {omitted} earlier entries omitted', *tail]
    return merged


def _is_empty_assistant(message: dict) -> bool:
    if message.get('role') != 'assistant':
        return False
    if message.get('status') in _STATUS_ANNOTATED:
        return False
    text = message.get('text')
    if isinstance(text, str) and text.strip():
        return False
    if any(isinstance(tool, dict) for tool in message.get('tools') or []):
        return False
    if message.get('assets') or message.get('turnReferences'):
        return False
    return True


def _without_empty_assistants(turn: list[dict]) -> list[dict]:
    return [message for message in turn if not _is_empty_assistant(message)]


def _build_summary(prior: dict | None, turns: list[list[dict]], *, total_turns: int,
                   assets: dict[str, Any], directory: Path | None,
                   conversation_id: UUID | None,
                   revalidation_turns: list[list[dict]] | None = None,
                   snapshot: Any = None, omit_empty: bool = False) -> tuple[dict, bool]:
    sections = _parse_sections(prior)
    prepared_turns = [_without_empty_assistants(turn) if omit_empty else turn for turn in turns]
    infos = [_turn_info(turn, assets, directory) for turn in prepared_turns]
    new_goal = next((info['user'] for info in infos if info['user']), '')
    if sections['Goal'] == [] and new_goal:
        sections['Goal'] = [new_goal]
    constraints = []
    for info in infos:
        text = info['user']
        lowered = text.casefold()
        if text and any(marker in lowered for marker in _VETO_MARKERS):
            constraints.append(text)
        for veto in info['vetoes']:
            constraints.append(veto)
        for token in info['tokens']:
            constraints.append(f'token: {token}')
    sections['Constraints & Preferences'] = _unique_append(
        sections['Constraints & Preferences'], constraints, 32)
    progress = []
    for info in infos:
        if info['user'] and info['assistant']:
            progress.append(f'u: {info["user"]} | a: {info["assistant"]}')
        elif info['user']:
            progress.append(f'u: {info["user"]}')
        elif info['assistant']:
            progress.append(f'a: {info["assistant"]}')
    sections['Progress(Done·In Progress·Blocked)'] = _unique_append(
        sections['Progress(Done·In Progress·Blocked)'], progress, 24)
    decisions = [info['assistant'] for info in infos if info['assistant']]
    sections['Key Decisions'] = _unique_append(sections['Key Decisions'], decisions, 12)
    blocked = [line for info in infos for line in info['blocked']]
    sections['Progress(Done·In Progress·Blocked)'] = _unique_append(
        sections['Progress(Done·In Progress·Blocked)'],
        [f'blocked: {line}' for line in blocked], 28)
    if infos and infos[-1]['user']:
        sections['Next Steps'] = [infos[-1]['user']]
    critical = [_tool_summary_line(tool) for info in infos for tool in info['tools']]
    if revalidation_turns is not None:
        sections['Critical Context'] = [
            line for line in sections['Critical Context'] if not line.startswith('tombstone ')
        ]
        critical_tombstones = []
        for turn in revalidation_turns:
            for message in turn:
                _, found = _render_references(message, assets, directory)
                critical_tombstones.extend(_tombstone_line(entry) for entry in found)
    else:
        critical_tombstones = [_tombstone_line(entry)
                               for info in infos for entry in info['tombstones']]
    critical.extend(critical_tombstones)
    critical.extend(ref for info in infos for ref in info['references'])
    for info in infos:
        critical.extend(f'token: {token}' for token in info['tokens'])
    if snapshot is not None:
        for job in getattr(snapshot, 'jobs', ()) or ():
            if getattr(job, 'status', None) not in {'queued', 'running'}:
                continue
            spec = getattr(getattr(job, 'inputSnapshot', None), 'spec', None)
            critical.append(
                f'unfinished job {getattr(job, "id", None)}: status={getattr(job, "status", None)}; '
                f'phase={getattr(job, "phase", None)}; specId={getattr(spec, "id", None)}')
    sections['Critical Context'] = _unique_append(sections['Critical Context'], critical, 48)
    through = next((info['user_id'] for info in reversed(infos) if info['user_id']), None)
    if through is None and isinstance(prior, dict):
        through = prior.get('throughTurnId')
    previous_count = int((prior or {}).get('turnCount') or 0) if isinstance(prior, dict) else 0
    count = (max(previous_count, total_turns) if through == (prior or {}).get('throughTurnId')
             else max(previous_count + len(infos), total_turns))
    seed = conversation_id or UUID(int=0)
    try:
        through_id = UUID(str(through)) if through else UUID(int=0)
    except (TypeError, ValueError):
        through_id = UUID(int=0)
    summary_id = str(uuid5(seed, f'summary:{through_id}'))
    stored_sections = {name: '\n'.join(sections[name]) for name in SUMMARY_SECTIONS}
    summary = {
        'id': summary_id,
        'version': 1,
        'throughTurnId': str(through) if through else None,
        'turnCount': count,
        'sections': stored_sections,
    }
    changed = not isinstance(prior, dict) or prior.get('id') != summary_id \
        or prior.get('sections') != stored_sections
    return summary, changed


def _summary_text(summary: dict, *, limit: int | None = None) -> str:
    sections = summary.get('sections') if isinstance(summary, dict) else None
    lines = ['Rolling summary checkpoint:']
    if isinstance(sections, dict):
        for name in SUMMARY_SECTIONS:
            value = sections.get(name)
            if isinstance(value, list):
                value = '\n'.join(str(item) for item in value)
            elif value is None:
                value = ''
            lines.append(f'[{name}]\n{value}')
    elif isinstance(summary, dict) and summary.get('text'):
        lines.append(str(summary['text']))
    text = '\n'.join(lines)
    if limit is not None:
        encoded = text.encode('utf-8')
        if len(encoded) > limit:
            if limit <= 0:
                return ''
            ellipsis = '…'.encode('utf-8')
            budget = limit - len(ellipsis)
            if budget <= 0:
                return encoded[:limit].decode('utf-8', errors='ignore')
            return encoded[:budget].decode('utf-8', errors='ignore') + '…'
    return text


def _summary_ref(summary: dict | None) -> dict | None:
    if not summary:
        return None
    return {
        'id': summary.get('id'),
        'throughTurnId': summary.get('throughTurnId'),
        'turnCount': summary.get('turnCount'),
    }


def _state_payload(snapshot: Any) -> dict | None:
    if snapshot is None:
        return None
    unfinished = [job for job in snapshot.jobs if job.status in {'queued', 'running'}]
    specs = list(snapshot.generationSpecs)
    if not unfinished and not specs:
        return None
    jobs = [{
        'id': str(job.id),
        'kind': job.execution.kind,
        'status': job.status,
        'phase': job.phase,
        'specId': str(job.inputSnapshot.spec.id),
        'originItemId': str(job.originItemId) if job.originItemId else None,
        'externalTaskId': job.externalTaskId,
    } for job in unfinished]
    compact_specs = [{
        'id': str(spec.id),
        'kind': spec.kind,
        'purpose': spec.purpose,
        'modelConfigId': str(spec.modelConfigId) if spec.modelConfigId else None,
        'prompt': _collapsed(spec.prompt, 160),
        'currentResultId': str(spec.currentResultId) if spec.currentResultId else None,
    } for spec in specs[:25]]
    return {
        'unfinishedJobs': jobs,
        'specs': compact_specs,
        'eventCursor': snapshot.eventCursor,
        'changeCursor': snapshot.eventCursor,
    }


def _state_message(snapshot: Any) -> dict | None:
    payload = _state_payload(snapshot)
    if payload is None:
        return None
    return {'role': 'system',
            'content': 'Unfinished work state: ' + json.dumps(payload, ensure_ascii=False)}


def _estimate(messages: list[dict], reserve: int) -> int:
    return estimate_context(messages).bytes + reserve


def _layer_stats(messages: list[dict], layer_of: list[tuple[str, int]], system_bytes: int) -> tuple[dict, int]:
    totals = {name: 0 for name in LAYER_ORDER}
    totals['system'] += system_bytes
    for message, (layer, ref_bytes) in zip(messages, layer_of):
        size = len(json.dumps(message, ensure_ascii=False).encode('utf-8'))
        refs = min(max(0, ref_bytes), size)
        totals[layer] += size - refs
        totals['references'] += refs
    denominator = sum(totals.values()) or 1
    layers = {}
    for name in LAYER_ORDER:
        value = totals[name]
        share = round(value / denominator, 6)
        layers[name] = {'bytes': value, 'tokens': value // 4, 'share': share, 'ratio': share}
    return layers, denominator


def select_context(history: list[dict], *, snapshot: Any, assets: dict[str, Any],
                   directory: Path | None, preferences: dict | None, runtime: str,
                   reserve: int = 0, budget: int | None = None,
                   prior_summaries: list[dict] | None = None,
                   conversation_id: UUID | None = None,
                   recent_turns: int = DEFAULT_RECENT_TURNS,
                   decisions_by_message: dict[str, dict] | None = None,
                   current_segment: dict | None = None,
                   reference_message: dict | None = None,
                   compaction: CompactionConfig | None = None) -> Selection:
    if current_segment is None and (not history or history[-1].get('role') != 'user'):
        raise ValueError('history must end at the current user message')
    if current_segment is None:
        current = history[-1]
        historical_source = history[:-1]
    else:
        current = {'role': 'user', 'text': '', 'status': 'complete'}
        historical_source = list(history)
    config = compaction_runtime.compaction_config() if compaction is None else compaction
    historical = _group_turns([
        message for message in historical_source
        if message.get('status') not in {'queued', 'cancelled', 'streaming'}
    ])
    reference_id = (reference_message or {}).get('id')
    current_id = current.get('id')
    current_is_last = reference_id is not None and reference_id == current_id
    trailing = _segment_and_reference_content(
        history, current_segment, reference_message, assets, directory, current_is_last)
    if trailing:
        current = {**current, 'text': (current.get('text') or '') + trailing}
    current_rendered = _render_message(current, full_tools=False, assets=assets,
                                       directory=directory,
                                       decisions_by_message=decisions_by_message)
    current_content = current_rendered['message']['content'] + _preferences_suffix(preferences)
    current_message = {'role': 'user', 'content': current_content}
    current_refs_bytes = len(current_rendered['references'].encode('utf-8'))
    events: list[dict] = []
    native_mode = config.mode in {'native', 'provider', 'provider-native', 'provider_native'}
    fallback_reason = compaction_runtime.provider_change(history) if native_mode else None
    delegated_native = native_mode and fallback_reason is None
    active_local = not delegated_native
    local_event = None
    if fallback_reason:
        local_event = compaction_runtime.compaction_event(
            source='local', phase='fallback', harness=runtime, reason=fallback_reason,
            evidence={'source': 'local', 'mode': 'native', 'fallbackReason': fallback_reason},
            session_rebuild=True, counted=False)
        events.append(local_event)

    def turn_tokens(turn: list[dict]) -> int:
        records = _render_turn(turn, full_tools=False, assets=assets, directory=directory,
                               decisions_by_message=decisions_by_message)
        return estimate_context([record['message'] for record in records]).tokens

    full_window = [current_message]
    for turn in historical:
        full_window.extend(record['message'] for record in _render_turn(
            turn, full_tools=False, assets=assets, directory=directory,
            decisions_by_message=decisions_by_message))
    full_tokens = estimate_context(full_window).tokens
    threshold_reached = active_local and compaction_runtime.should_compact(full_tokens, config)
    keep_count = None
    if active_local:
        keep_count = compaction_runtime.keep_turn_count(
            historical, config.effective_keep_tokens(), measure=turn_tokens)
    keep_blocks_compaction = (
        active_local and not fallback_reason and threshold_reached
        and keep_count is not None and keep_count >= len(historical))
    triggered = threshold_reached and not keep_blocks_compaction
    stripped_compaction = active_local and (triggered or fallback_reason is not None)
    if delegated_native or keep_blocks_compaction:
        recent_limit = len(historical)
    elif stripped_compaction:
        recent_limit = keep_count if keep_count is not None else 0
    else:
        recent_limit = max(0, recent_turns)
    cutoff = len(historical) - recent_limit if recent_limit else len(historical)
    prior = None if delegated_native else (prior_summaries[-1] if prior_summaries else None)
    if prior is not None and not isinstance(prior, dict):
        prior = None
    prior_through = prior.get('throughTurnId') if prior else None
    covered = None
    if prior_through:
        covered = next((index for index, turn in enumerate(historical)
                        if _turn_user_id(turn) == str(prior_through)), None)
        if covered is None:
            prior = None
        else:
            cutoff = max(cutoff, covered + 1)
    cutoff = max(0, min(cutoff, len(historical)))
    summary_turns = historical[:cutoff]
    recent = historical[cutoff:]
    if covered is not None:
        turns_to_summarize = historical[covered + 1:cutoff] if covered + 1 < cutoff else []
    else:
        turns_to_summarize = list(summary_turns)
    summary = None
    summary_changed = False
    summary_revalidation_turns = list(summary_turns)
    summary_failure = None

    def local_compaction_success(event: dict) -> bool:
        return event.get('source') == 'local' and (
            event.get('type') == 'session.rebuild'
            or (event.get('type') == 'compaction'
                and event.get('phase') in {'compacted', 'fallback'}))

    def fail_summary(error: Exception) -> None:
        nonlocal summary, summary_changed, summary_failure, local_event
        summary = None
        summary_changed = False
        local_event = None
        if summary_failure is not None:
            return
        summary_failure = compaction_runtime.failure_event(runtime=runtime, error=error)
        events[:] = [event for event in events if not local_compaction_success(event)]
        events.append(summary_failure)

    def build_summary(prior_obj, turns, total_turns, *, revalidation_turns=None):
        nonlocal summary_failure
        if summary_failure is not None:
            return None, False
        try:
            built, changed = _build_summary(
                prior_obj, turns, total_turns=total_turns, assets=assets,
                directory=directory, conversation_id=conversation_id,
                revalidation_turns=revalidation_turns,
                snapshot=snapshot, omit_empty=stripped_compaction)
            problem = compaction_runtime.summary_problem(built)
            if problem:
                raise ValueError(problem)
            return built, changed
        except Exception as error:
            fail_summary(error)
            return None, False

    if not delegated_native and (summary_turns or prior is not None):
        summary, summary_changed = build_summary(
            prior, turns_to_summarize,
            len(summary_turns) or int((prior or {}).get('turnCount') or 0),
            revalidation_turns=summary_turns if summary_turns else None)
    local_success = summary_failure is None and isinstance(summary, dict)
    if fallback_reason and local_event is not None:
        evidence = {
            'source': 'local',
            'mode': config.mode,
            'bufferTokens': config.effective_buffer_tokens(),
            'keepTokens': config.effective_keep_tokens(),
            'effectiveWindowTokens': config.effective_window_tokens,
            'summaryId': summary.get('id') if isinstance(summary, dict) else None,
            'throughTurnId': summary.get('throughTurnId') if isinstance(summary, dict) else None,
            'turnCount': summary.get('turnCount') if isinstance(summary, dict) else None,
        }
        local_event['phase'] = 'compacted'
        local_event['reason'] = fallback_reason
        local_event['counted'] = True
        local_event['evidence'].update(evidence)
        local_event['beforeTokens'] = full_tokens
        events.append(compaction_runtime.session_rebuild_event(
            source='local', harness=runtime, reason=local_event['reason'],
            evidence=dict(local_event['evidence'])))
    elif (triggered and local_success and (summary_changed or summary_turns)):
        evidence = {
            'source': 'local',
            'mode': config.mode,
            'bufferTokens': config.effective_buffer_tokens(),
            'keepTokens': config.effective_keep_tokens(),
            'effectiveWindowTokens': config.effective_window_tokens,
            'summaryId': summary.get('id'),
            'throughTurnId': summary.get('throughTurnId'),
            'turnCount': summary.get('turnCount'),
        }
        local_event = compaction_runtime.compaction_event(
            source='local', phase='compacted', harness=runtime, reason='buffer',
            evidence=evidence, session_rebuild=True, counted=True,
            before_tokens=full_tokens)
        events.append(local_event)
        events.append(compaction_runtime.session_rebuild_event(
            source='local', harness=runtime, reason=local_event['reason'],
            evidence=dict(local_event['evidence'])))
    system_bytes = len(runtime_instructions(runtime).encode('utf-8'))
    state_msg = _state_message(snapshot)
    reference_id = (reference_message or {}).get('id')
    current_id = current.get('id')
    current_is_last = reference_id is not None and reference_id == current_id
    trailing, segment_references, segment_tombstones = _segment_and_reference_content(
        history, current_segment, reference_message, assets, directory, current_is_last)
    if trailing:
        current = {**current, 'text': (current.get('text') or '') + trailing}
    current_rendered = _render_message(current, full_tools=False, assets=assets,
                                       directory=directory,
                                       decisions_by_message=decisions_by_message)
    current_content = current_rendered['message']['content'] + _preferences_suffix(preferences)
    current_message = {'role': 'user', 'content': current_content}
    current_refs_bytes = (len(current_rendered['references'].encode('utf-8'))
                          + len(segment_references.encode('utf-8')))
    current_tombstones = [*current_rendered['tombstones'], *segment_tombstones]
    limit = context_budget_bytes() if budget is None else budget
    reserved = max(0, reserve)
    degradation: list[str] = []
    dropped_recent = 0

    def assemble(recent_list: list[list[dict]], *, full_latest: bool,
                 summary_obj: dict | None, summary_limit: int | None,
                 state: dict | None, current_obj: dict = current_message,
                 current_refs: int = current_refs_bytes,
                 note_turns: int = 0, include_note: bool = True) -> tuple[list[dict], list[tuple[str, int]], int]:
        messages: list[dict] = []
        tags: list[tuple[str, int]] = []
        tombstones = len(current_tombstones)
        if state is not None:
            messages.append(state)
            tags.append(('state', 0))
        if summary_obj is not None:
            text = _summary_text(summary_obj, limit=summary_limit)
            if text:
                messages.append({'role': 'system', 'content': text})
                tags.append(('summary', 0))
                tombstones += sum(1 for line in text.splitlines()
                                  if line.startswith('tombstone '))
        for index, turn in enumerate(recent_list):
            is_latest = full_latest and index == len(recent_list) - 1
            rendered_turn = _without_empty_assistants(turn) if stripped_compaction else turn
            for record in _render_turn(rendered_turn, full_tools=is_latest, assets=assets,
                                       directory=directory,
                                       decisions_by_message=decisions_by_message):
                messages.append(record['message'])
                tags.append(('recent', len(record['references'].encode('utf-8'))))
                tombstones += len(record['tombstones'])
        final_current = dict(current_obj)
        if note_turns and include_note:
            note = omitted_note(note_turns)
            content = final_current.get('content')
            final_current['content'] = note if content is None else f'{note}\n{content}'
        messages.append(final_current)
        tags.append(('current', current_refs))
        return messages, tags, tombstones

    def compaction_stats() -> dict:
        return {
            **config.as_dict(),
            'triggered': bool(summary_failure is None and (triggered or fallback_reason)),
            'fallback': fallback_reason,
            'events': [dict(event) for event in events],
        }

    def finish(messages: list[dict], tags: list[tuple[str, int]], strategy: str,
               tombstones: int) -> Selection:
        estimate = estimate_context(messages)
        if local_event is not None and (local_event.get('phase') == 'compacted'
                                        or local_event.get('phase') == 'fallback'):
            local_event['afterTokens'] = estimate.tokens
        layers, _ = _layer_stats(messages, tags, system_bytes)
        omitted = len(summary_turns) + dropped_recent
        stats = {
            'bytes': estimate.bytes,
            'tokensEstimate': estimate.tokens,
            'omittedTurns': omitted,
            'reserve': reserved,
            'limit': limit,
            'layers': layers,
            'layerOrder': list(LAYER_ORDER),
            'strategy': strategy,
            'degradation': list(degradation),
            'recentTurns': len(recent),
            'summaryTurns': len(summary_turns) + dropped_recent,
            'summaryRef': _summary_ref(summary),
            'tombstones': tombstones,
            'compaction': compaction_stats(),
            'compactionEvents': [dict(event) for event in events],
        }
        rebuild = False if summary_failure is not None else bool(
            omitted or degradation or summary or any(
                event.get('type') == 'session.rebuild' for event in events))
        return Selection(messages=messages, stats=stats, summary=summary, summary_ref=_summary_ref(summary),
                         summary_changed=summary_changed, rebuild=rebuild,
                         compaction_events=tuple(dict(event) for event in events))

    def over(messages: list[dict]) -> bool:
        return _estimate(messages, reserved) > limit

    full_latest = True
    if summary:
        strategy = 'summary'
    elif summary_failure is not None:
        strategy = 'shrunk_recent' if recent else 'current_only'
    else:
        strategy = 'full'
    initial_note_turns = 0 if summary is not None else len(summary_turns)
    messages, tags, tombstones = assemble(recent, full_latest=full_latest, summary_obj=summary,
                                          summary_limit=None, state=state_msg,
                                          note_turns=initial_note_turns)
    if not over(messages):
        return finish(messages, tags, strategy, tombstones)
    if recent:
        latest_turn = recent[-1]
        if any(message.get('role') == 'assistant' and message.get('tools') for message in latest_turn):
            full_latest = False
            degradation.append('folded_tools')
            messages, tags, tombstones = assemble(recent, full_latest=full_latest, summary_obj=summary,
                                                  summary_limit=None, state=state_msg,
                                                  note_turns=initial_note_turns)
            if not over(messages):
                return finish(messages, tags, 'folded_tools', tombstones)
    while recent:
        dropped = recent.pop(0)
        dropped_recent += 1
        if summary is not None:
            summary_revalidation_turns.append(dropped)
            built, changed = build_summary(
                summary, [dropped],
                len(summary_turns) + dropped_recent,
                revalidation_turns=summary_revalidation_turns)
            if built is not None:
                summary = built
            summary_changed = summary_changed or changed
        if 'shrunk_recent' not in degradation:
            degradation.append('shrunk_recent')
        note_turns = 0 if summary is not None else len(summary_turns) + dropped_recent
        messages, tags, tombstones = assemble(recent, full_latest=full_latest, summary_obj=summary,
                                              summary_limit=None, state=state_msg, note_turns=note_turns)
        if not over(messages):
            return finish(messages, tags, 'shrunk_recent', tombstones)
    if summary is not None:
        full_text = _summary_text(summary)
        full_bytes = len(full_text.encode('utf-8'))
        lengths = []
        size = full_bytes // 2
        while size > 0:
            lengths.append(size)
            size //= 2
        lengths.extend([256, 128])
        for cap in lengths:
            if cap >= full_bytes:
                continue
            if 'compressed_summary' not in degradation:
                degradation.append('compressed_summary')
            messages, tags, tombstones = assemble([], full_latest=full_latest, summary_obj=summary,
                                                  summary_limit=cap, state=state_msg)
            if not over(messages):
                return finish(messages, tags, 'compressed_summary', tombstones)
    if summary is not None:
        degradation.append('dropped_summary')
        summary = None
        summary_changed = False
    if state_msg is not None:
        note_turns = len(summary_turns) + dropped_recent
        messages, tags, tombstones = assemble([], full_latest=full_latest, summary_obj=None,
                                              summary_limit=None, state=state_msg,
                                              note_turns=note_turns)
        if not over(messages):
            if note_turns and not dropped_recent and 'current_only' not in degradation:
                degradation.append('current_only')
            return finish(messages, tags,
                          'shrunk_recent' if dropped_recent
                          else ('current_only' if note_turns else 'full'), tombstones)
        degradation.append('dropped_state')
    bare_messages = [current_message]
    note_turns = len(summary_turns) + dropped_recent
    if not over(bare_messages):
        for include_note in (True, False):
            if not note_turns and include_note:
                continue
            messages, tags, tombstones = assemble([], full_latest=full_latest, summary_obj=None,
                                                  summary_limit=None, state=None, note_turns=note_turns,
                                                  include_note=include_note)
            if not over(messages):
                if note_turns and 'current_only' not in degradation:
                    degradation.append('current_only')
                return finish(messages, tags, 'current_only' if note_turns else strategy, tombstones)
        if note_turns == 0:
            messages, tags, tombstones = assemble([], full_latest=full_latest, summary_obj=None,
                                                  summary_limit=None, state=None)
            return finish(messages, tags, strategy, tombstones)
    estimate = estimate_context(bare_messages)
    layers, _ = _layer_stats(bare_messages, [('current', current_refs_bytes)], system_bytes)
    stats = {
        'bytes': estimate.bytes,
        'tokensEstimate': estimate.tokens,
        'omittedTurns': len(summary_turns) + dropped_recent,
        'reserve': reserved,
        'limit': limit,
        'layers': layers,
        'layerOrder': list(LAYER_ORDER),
        'strategy': 'budget_exceeded',
        'degradation': list(degradation),
        'recentTurns': 0,
        'summaryTurns': len(summary_turns) + dropped_recent,
        'summaryRef': None,
        'tombstones': len(current_tombstones),
        'compaction': compaction_stats(),
        'compactionEvents': [dict(event) for event in events],
    }
    raise ContextBudgetError(
        f'本轮上下文约 {format_bytes(estimate.bytes)}，超过请求预算 {format_bytes(limit)}。'
        '请先精简当前消息，或移除部分附件或引用；也可新建对话或清理已归档对话后重试。', stats)
