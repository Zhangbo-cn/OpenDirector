from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path

from opendirector.agent.budget import estimate_context

SUMMARY_SECTIONS = (
    'Goal',
    'Constraints & Preferences',
    'Progress(Done·In Progress·Blocked)',
    'Key Decisions',
    'Next Steps',
    'Critical Context',
)
DEFAULT_COMPACTION_MODE = 'local'
DEFAULT_BUFFER_RATIO = 0.15
DEFAULT_KEEP_TOKENS = 15_000
DEFAULT_EFFECTIVE_WINDOW_TOKENS = 1_000_000
DEFAULT_OUTPUT_RESERVE_TOKENS = 0
MODE_ENV = 'OPENDIRECTOR_COMPACTION_MODE'
BUFFER_TOKENS_ENV = 'OPENDIRECTOR_COMPACTION_BUFFER_TOKENS'
BUFFER_ENV = 'OPENDIRECTOR_COMPACTION_BUFFER'
BUFFER_RATIO_ENV = 'OPENDIRECTOR_COMPACTION_BUFFER_RATIO'
KEEP_TOKENS_ENV = 'OPENDIRECTOR_COMPACTION_KEEP_TOKENS'
KEEP_ENV = 'OPENDIRECTOR_COMPACTION_KEEP'
EFFECTIVE_WINDOW_ENV = 'OPENDIRECTOR_COMPACTION_EFFECTIVE_WINDOW_TOKENS'
EFFECTIVE_WINDOW_ALIAS_ENV = 'OPENDIRECTOR_EFFECTIVE_WINDOW_TOKENS'
CONTEXT_WINDOW_ENV = 'OPENDIRECTOR_CONTEXT_WINDOW_TOKENS'
CONTEXT_BUFFER_TOKENS_ENV = 'OPENDIRECTOR_CONTEXT_BUFFER_TOKENS'
CONTEXT_BUFFER_ENV = 'OPENDIRECTOR_CONTEXT_BUFFER'
CONTEXT_KEEP_TOKENS_ENV = 'OPENDIRECTOR_CONTEXT_KEEP_TOKENS'
CONTEXT_KEEP_ENV = 'OPENDIRECTOR_CONTEXT_KEEP'
OUTPUT_RESERVE_ENV = 'OPENDIRECTOR_COMPACTION_OUTPUT_RESERVE_TOKENS'


@dataclass(frozen=True)
class CompactionConfig:
    mode: str = DEFAULT_COMPACTION_MODE
    buffer_ratio: float = DEFAULT_BUFFER_RATIO
    buffer_tokens: int | None = None
    keep_tokens: int = DEFAULT_KEEP_TOKENS
    effective_window_tokens: int = DEFAULT_EFFECTIVE_WINDOW_TOKENS
    output_reserve_tokens: int = DEFAULT_OUTPUT_RESERVE_TOKENS

    def effective_buffer_tokens(self) -> int:
        if self.buffer_tokens is not None:
            return max(0, self.buffer_tokens)
        ratio = self.buffer_ratio
        if ratio > 1:
            ratio = ratio / 100
        return max(0, round(self.effective_window_tokens * max(0.0, ratio)))

    def effective_keep_tokens(self) -> int:
        available = (self.effective_window_tokens
                     - self.effective_buffer_tokens()
                     - max(0, self.output_reserve_tokens))
        return max(0, min(self.keep_tokens, available))

    def as_dict(self) -> dict:
        return {
            'mode': self.mode,
            'bufferRatio': self.buffer_ratio,
            'bufferTokens': self.effective_buffer_tokens(),
            'keepTokens': self.effective_keep_tokens(),
            'effectiveWindowTokens': self.effective_window_tokens,
            'outputReserveTokens': self.output_reserve_tokens,
        }


def _int_env(source, name: str, *, minimum: int = 0) -> int | None:
    raw = source.get(name)
    if raw is None:
        return None
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if value >= minimum else None


def _ratio_env(source, name: str) -> float | None:
    raw = source.get(name)
    if raw is None:
        return None
    text = str(raw).strip()
    try:
        if text.endswith('%'):
            value = float(text[:-1]) / 100
        else:
            value = float(text)
    except ValueError:
        return None
    if value <= 0:
        return None
    if value > 1:
        value = value / 100
    return value if 0 < value <= 1 else None


def compaction_config(env=None) -> CompactionConfig:
    source = os.environ if env is None else env
    mode_raw = str(source.get(MODE_ENV, DEFAULT_COMPACTION_MODE) or '').strip().lower()
    mode = 'native' if mode_raw in {'native', 'provider', 'provider-native', 'provider_native'} else 'local'
    effective_window = (_int_env(source, EFFECTIVE_WINDOW_ENV, minimum=1)
                        or _int_env(source, EFFECTIVE_WINDOW_ALIAS_ENV, minimum=1)
                        or _int_env(source, CONTEXT_WINDOW_ENV, minimum=1)
                        or DEFAULT_EFFECTIVE_WINDOW_TOKENS)
    buffer_tokens = _int_env(source, BUFFER_TOKENS_ENV, minimum=1)
    if buffer_tokens is None:
        buffer_tokens = _int_env(source, CONTEXT_BUFFER_TOKENS_ENV, minimum=1)
    ratio = _ratio_env(source, BUFFER_RATIO_ENV)
    if buffer_tokens is None and ratio is None:
        for name in (BUFFER_ENV, CONTEXT_BUFFER_ENV):
            raw_buffer = source.get(name)
            if raw_buffer is None:
                continue
            text = str(raw_buffer).strip()
            if text.endswith('%'):
                ratio = _ratio_env(source, name)
            else:
                try:
                    numeric = float(text)
                except ValueError:
                    numeric = None
                if numeric is not None and 0 < numeric <= 1:
                    ratio = numeric
                elif numeric is not None and numeric > 1:
                    buffer_tokens = max(1, round(numeric))
            if ratio is not None or buffer_tokens is not None:
                break
    keep_tokens = None
    for name in (KEEP_TOKENS_ENV, CONTEXT_KEEP_TOKENS_ENV, KEEP_ENV, CONTEXT_KEEP_ENV):
        if source.get(name) is not None:
            keep_tokens = _int_env(source, name, minimum=0)
            if keep_tokens is not None:
                break
    if keep_tokens is None:
        keep_tokens = DEFAULT_KEEP_TOKENS
    output_reserve = _int_env(source, OUTPUT_RESERVE_ENV, minimum=0)
    if output_reserve is None:
        output_reserve = DEFAULT_OUTPUT_RESERVE_TOKENS
    return CompactionConfig(
        mode=mode,
        buffer_ratio=ratio if ratio is not None else DEFAULT_BUFFER_RATIO,
        buffer_tokens=buffer_tokens,
        keep_tokens=keep_tokens,
        effective_window_tokens=effective_window,
        output_reserve_tokens=output_reserve,
    )


def summary_schema() -> dict:
    return {
        'version': 1,
        'fields': {
            'id': 'string',
            'version': 1,
            'throughTurnId': 'string|null',
            'turnCount': 'integer',
            'sections': 'object<string,string>',
        },
        'sections': list(SUMMARY_SECTIONS),
        'incremental': True,
        'preserveVerbatim': [
            'assetId', 'fingerprint', 'unfinishedJobs', 'userVetoes', 'providerTokens',
        ],
    }


def summary_problem(summary: object) -> str | None:
    if not isinstance(summary, dict):
        return 'summary_not_object'
    if summary.get('version') != 1:
        return 'summary_version_unsupported'
    identity = summary.get('id')
    if not isinstance(identity, str) or not identity:
        return 'summary_id_missing'
    through = summary.get('throughTurnId')
    if through is not None and not isinstance(through, str):
        return 'summary_through_turn_invalid'
    turn_count = summary.get('turnCount')
    if not isinstance(turn_count, int) or isinstance(turn_count, bool) or turn_count < 0:
        return 'summary_turn_count_invalid'
    sections = summary.get('sections')
    if not isinstance(sections, dict):
        return 'summary_sections_missing'
    for name in SUMMARY_SECTIONS:
        if name not in sections:
            return f'summary_section_missing:{name}'
        if not isinstance(sections[name], str):
            return f'summary_section_invalid:{name}'
    if summary.get('truncated') is True or summary.get('complete') is False:
        return 'summary_truncated'
    return None


def validate_summary(summary: object) -> bool:
    return summary_problem(summary) is None


def should_compact(window_tokens: int, config: CompactionConfig) -> bool:
    return window_tokens >= config.effective_buffer_tokens()


def estimate_tokens(messages: list[dict]) -> int:
    return estimate_context(messages).tokens


def keep_turn_count(turns: list[list[dict]], keep_tokens: int, measure=None) -> int:
    if not turns:
        return 0
    measured = measure or (lambda turn: estimate_tokens(turn))
    total = 0
    kept = 0
    for turn in reversed(turns):
        size = max(0, int(measured(turn)))
        if kept and total + size > keep_tokens:
            break
        total += size
        kept += 1
        if kept and total >= keep_tokens:
            break
    return kept


def turn_boundary_cut(turns: list[list[dict]], keep_tokens: int, measure=None) -> int:
    return len(turns) - keep_turn_count(turns, keep_tokens, measure)


def _canonical_hash(value: object) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _active_users(history: list[dict]) -> list[int]:
    return [index for index, message in enumerate(history)
            if isinstance(message, dict) and message.get('role') == 'user'
            and message.get('status') not in {'queued', 'cancelled', 'streaming'}]


def _fingerprint(history: list[dict], conversation_id) -> dict | None:
    users = _active_users(history)
    if not users:
        return None
    last_index = users[-1]
    boundary = history[:last_index + 1]
    last_user = history[last_index]
    return {
        'conversationId': str(conversation_id) if conversation_id is not None else None,
        'lastUserMessageId': str(last_user.get('id')) if last_user.get('id') is not None else None,
        'turnCount': len(users),
        'historyHash': _canonical_hash(boundary),
    }


def session_fingerprints(history: list[dict], conversation_id) -> tuple[dict | None, dict | None]:
    current = _fingerprint(history, conversation_id)
    users = _active_users(history)
    if len(users) < 2 or current is None:
        return current, None
    previous_boundary = history[:users[-2] + 1]
    previous_user = history[users[-2]]
    previous_users = [message for message in previous_boundary
                      if isinstance(message, dict) and message.get('role') == 'user'
                      and message.get('status') not in {'queued', 'cancelled', 'streaming'}]
    previous = {
        'conversationId': current['conversationId'],
        'lastUserMessageId': str(previous_user.get('id')) if previous_user.get('id') is not None else None,
        'turnCount': len(previous_users),
        'historyHash': _canonical_hash(previous_boundary),
    }
    return current, previous


def history_fingerprint(history: list[dict], conversation_id) -> dict | None:
    return _fingerprint(history, conversation_id)


def _turn_profile(history: list[dict], user_index: int) -> dict:
    user = history[user_index]
    profile = {key: user.get(key) for key in ('runtime', 'modelConfigId', 'model', 'runtimeModel')}
    for message in history[user_index + 1:]:
        if not isinstance(message, dict):
            continue
        if message.get('role') == 'user':
            break
        if message.get('role') != 'assistant':
            continue
        for key in ('runtime', 'modelConfigId', 'model', 'runtimeModel'):
            if profile.get(key) is None and message.get(key) is not None:
                profile[key] = message.get(key)
    return profile


def provider_change(history: list[dict]) -> str | None:
    users = [index for index, message in enumerate(history)
             if isinstance(message, dict) and message.get('role') == 'user'
             and message.get('status') not in {'queued', 'cancelled', 'streaming'}]
    if len(users) < 2:
        return None
    previous = _turn_profile(history, users[-2])
    current = _turn_profile(history, users[-1])
    if previous.get('runtime') != current.get('runtime'):
        return 'provider_changed'
    for key in ('modelConfigId', 'model', 'runtimeModel'):
        if previous.get(key) is not None and current.get(key) is not None \
                and previous.get(key) != current.get(key):
            return 'model_changed'
    if any(previous.get(key) != current.get(key) for key in ('modelConfigId', 'model', 'runtimeModel')):
        return 'model_changed'
    return None


def compaction_event(*, source: str, phase: str, harness: str | None = None,
                     reason: str | None = None, active: bool = False,
                     evidence: dict | None = None, session_rebuild: bool = False,
                     cache_cost_value: dict | None = None, counted: bool = True,
                     before_tokens: int | None = None, after_tokens: int | None = None,
                     error: str | None = None, **extra) -> dict:
    record = {
        'type': 'compaction',
        'event': 'compaction',
        'source': source,
        'phase': phase,
        'active': active,
        'reason': reason,
        'harness': harness,
        'evidence': evidence or {'source': source},
        'sessionRebuild': bool(session_rebuild),
        'counted': bool(counted),
    }
    if cache_cost_value is not None:
        record['cacheCost'] = cache_cost_value
    if before_tokens is not None:
        record['beforeTokens'] = before_tokens
    if after_tokens is not None:
        record['afterTokens'] = after_tokens
    if error is not None:
        record['error'] = error
    record.update(extra)
    return record


def session_rebuild_event(*, source: str, harness: str | None, reason: str | None,
                          evidence: dict | None = None,
                          cache_cost_value: dict | None = None) -> dict:
    record = {
        'type': 'session.rebuild',
        'event': 'session.rebuild',
        'source': source,
        'harness': harness,
        'reason': reason,
        'evidence': evidence or {'source': source},
    }
    if cache_cost_value is not None:
        record['cacheCost'] = cache_cost_value
    return record


def failure_event(*, runtime: str | None, error: str | Exception,
                  phase: str = 'failed') -> dict:
    readable = str(error).strip() or type(error).__name__
    return compaction_event(
        source='local', phase=phase, harness=runtime, reason='summary_failed',
        active=False, counted=False, session_rebuild=False,
        evidence={'source': 'local', 'error': readable[:400]},
        error=readable[:400],
    )


def _token(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _first_token(*values: object) -> int | None:
    for value in values:
        token = _token(value)
        if token is not None:
            return token
    return None


def cache_cost(usage: object) -> dict | None:
    if not isinstance(usage, dict):
        return None
    prompt_details = usage.get('prompt_tokens_details') or usage.get('input_tokens_details') or {}
    if not isinstance(prompt_details, dict):
        prompt_details = {}
    read_tokens = _first_token(
        usage.get('cacheReadTokens'), usage.get('dedupCacheReadTokens'),
        usage.get('cachedPromptTokens'), prompt_details.get('cached_tokens'),
        usage.get('cache_read_input_tokens'), usage.get('prompt_cache_hit_tokens'))
    explicit_input = _first_token(
        usage.get('inputTokens'), usage.get('dedupInputTokens'),
        usage.get('cacheMissPromptTokens'))
    if explicit_input is not None:
        input_tokens = explicit_input
    else:
        total_input = _first_token(
            usage.get('promptTokens'), usage.get('prompt_tokens'))
        if total_input is not None:
            if read_tokens is not None:
                input_tokens = max(0, total_input - read_tokens)
            else:
                input_tokens = total_input
        else:
            input_tokens = _first_token(usage.get('input_tokens'))
            anthropic_style = (
                'cache_read_input_tokens' in usage
                or 'cache_creation_input_tokens' in usage)
            if (input_tokens is not None and read_tokens is not None
                    and not anthropic_style):
                input_tokens = max(0, input_tokens - read_tokens)
    creation_tokens = _first_token(
        usage.get('cacheCreationTokens'), usage.get('dedupCacheCreationTokens'),
        usage.get('cacheWritePromptTokens'), usage.get('cache_creation_input_tokens'))
    if input_tokens is None and read_tokens is None and creation_tokens is None:
        return None
    hit_ratio = None
    if read_tokens is not None:
        denominator = (input_tokens or 0) + (creation_tokens or 0) + read_tokens
        if denominator > 0:
            hit_ratio = round(read_tokens / denominator, 4)
    return {
        'cacheReadTokens': read_tokens,
        'cacheCreationTokens': creation_tokens,
        'inputTokens': input_tokens,
        'cacheHitRatio': hit_ratio,
        'dedupCacheReadTokens': read_tokens,
        'dedupCacheCreationTokens': creation_tokens,
        'dedupInputTokens': input_tokens,
    }


def _payload_views(raw: dict) -> list[dict]:
    views = [raw]
    for key in ('properties', 'data', 'payload'):
        nested = raw.get(key)
        if isinstance(nested, dict) and nested is not raw:
            views.append(nested)
    return views


def _usage_from_event(raw: dict) -> object:
    candidates = []
    for view in _payload_views(raw):
        candidates.extend([view.get('usage'), view.get('result'), view.get('message'),
                           view.get('part'), view.get('item'), view])
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        usage = candidate.get('usage')
        if isinstance(usage, dict):
            return usage
        nested = candidate.get('result')
        if isinstance(nested, dict) and isinstance(nested.get('usage'), dict):
            return nested['usage']
    return None


def _raw_key(runtime: str, raw: dict) -> str:
    part = raw.get('part') if isinstance(raw.get('part'), dict) else {}
    item = raw.get('item') if isinstance(raw.get('item'), dict) else {}
    identity = (raw.get('id') or part.get('id') or item.get('id') or raw.get('uuid')
                or raw.get('sessionID') or raw.get('session_id'))
    if identity is not None:
        return f'{runtime}:{identity}'
    return f'{runtime}:{_canonical_hash(raw)}'


def detect_compaction(runtime: str, raw: dict) -> list[dict]:
    if not isinstance(raw, dict):
        return []
    runtime = runtime.lower()
    entries: list[dict] = []
    views = _payload_views(raw)
    event_type = raw.get('event') if runtime == 'antigravity' else raw.get('type')
    if not isinstance(event_type, str) or not event_type:
        event_type = next((view.get('type') for view in views[1:]
                           if isinstance(view.get('type'), str)), '')
    event_type = event_type if isinstance(event_type, str) else ''
    original_raw = raw
    payload = {}
    for view in reversed(views):
        payload.update(view)
    raw = payload
    if runtime == 'pi':
        if event_type in {'compaction_start', 'compaction_end', 'compaction'}:
            phase = 'entry' if event_type == 'compaction' else event_type.removeprefix('compaction_')
            entries.append({
                'kind': f'pi.{event_type}',
                'phase': phase,
                'active': event_type == 'compaction_start',
                'reason': raw.get('reason'),
                'rawType': event_type,
                'tokensBefore': raw.get('tokensBefore'),
                'firstKeptEntryId': raw.get('firstKeptEntryId'),
                'aborted': raw.get('aborted'),
                'willRetry': raw.get('willRetry'),
                'errorMessage': raw.get('errorMessage'),
            })
    elif runtime == 'opencode':
        part = raw.get('part') if isinstance(raw.get('part'), dict) else {}
        part_type = str(part.get('type') or raw.get('partType') or '')
        part_time = part.get('time') if isinstance(part.get('time'), dict) else {}
        time_compacting = None
        for container in (
            raw,
            part,
            raw.get('time') if isinstance(raw.get('time'), dict) else {},
            part_time,
        ):
            if isinstance(container, dict) and 'time_compacting' in container:
                time_compacting = container.get('time_compacting')
                break
            if isinstance(container, dict) and 'timeCompacting' in container:
                time_compacting = container.get('timeCompacting')
                break
        if 'compact' in part_type.lower() or 'compact' in event_type.lower():
            entries.append({
                'kind': 'opencode.compaction_part',
                'phase': 'part',
                'active': False,
                'reason': raw.get('reason') or part.get('reason'),
                'rawType': event_type or part_type,
                'partType': part_type or event_type,
                'partId': part.get('id') or raw.get('id'),
                'blockType': part_type or event_type,
                'messageId': raw.get('messageID') or raw.get('messageId'),
                'sessionId': raw.get('sessionID') or raw.get('sessionId'),
                'timeCompacting': time_compacting,
            })
        if time_compacting is not None and not entries:
            entries.append({
                'kind': 'opencode.time_compacting',
                'phase': 'time',
                'active': False,
                'reason': raw.get('reason') or part.get('reason'),
                'rawType': event_type or part_type,
                'partType': part_type,
                'partId': part.get('id') or raw.get('id'),
                'blockType': part_type or event_type,
                'sessionId': raw.get('sessionID') or raw.get('sessionId'),
                'timeCompacting': time_compacting,
            })
    elif runtime == 'codex':
        item = raw.get('item') if isinstance(raw.get('item'), dict) else {}
        item_type = str(item.get('type') or '')
        if 'compact' in item_type.lower() or 'compact' in event_type.lower():
            entries.append({
                'kind': 'codex.compaction_item',
                'phase': event_type or 'item',
                'active': False,
                'reason': item.get('reason') or raw.get('reason'),
                'rawType': event_type,
                'itemType': item_type or event_type,
                'blockType': item_type or event_type,
                'itemId': item.get('id') or raw.get('id'),
                'messageId': raw.get('messageId') or raw.get('itemId'),
            })
    elif runtime in {'claude', 'workbuddy'}:
        if event_type == 'system' and 'compact' in str(raw.get('subtype') or '').lower():
            entries.append({
                'kind': f'{runtime}.system_compaction',
                'phase': 'system',
                'active': False,
                'reason': raw.get('subtype'),
                'rawType': event_type,
                'subtype': raw.get('subtype'),
                'sessionId': raw.get('session_id') or raw.get('sessionId'),
                'messageId': raw.get('uuid') or raw.get('id'),
            })
        message = raw.get('message') if isinstance(raw.get('message'), dict) else {}
        content = message.get('content') if isinstance(message.get('content'), list) else []
        if not content and isinstance(raw.get('content'), list):
            content = raw.get('content')
        block = raw.get('content_block') or raw.get('contentBlock')
        if isinstance(block, dict):
            content = [*content, block]
        for index, block in enumerate(content):
            if not isinstance(block, dict):
                continue
            block_type = str(block.get('type') or '')
            if 'compact' in block_type.lower():
                entries.append({
                    'kind': f'{runtime}.compaction_block',
                    'phase': 'block',
                    'active': False,
                    'reason': block_type,
                    'rawType': event_type,
                    'messageId': message.get('id') or raw.get('messageId'),
                    'blockType': block_type,
                    'blockIndex': index,
                    'sessionId': raw.get('session_id') or raw.get('sessionId'),
                })
        if event_type == 'compaction' or 'compact' in event_type.lower():
            entries.append({
                'kind': f'{runtime}.compaction_block',
                'phase': 'block',
                'active': False,
                'reason': raw.get('reason') or event_type,
                'rawType': event_type,
                'messageId': raw.get('messageId') or raw.get('id'),
                'blockType': event_type,
                'sessionId': raw.get('session_id') or raw.get('sessionId'),
            })
    elif runtime == 'deepseek':
        if raw.get('method') == 'session/update':
            params = raw.get('params') if isinstance(raw.get('params'), dict) else {}
            update = params.get('update') if isinstance(params.get('update'), dict) else {}
            kind = str(update.get('sessionUpdate') or update.get('kind') or '')
            time_compacting = update.get('time_compacting', update.get('timeCompacting'))
            if 'compact' in kind.lower() or time_compacting is not None:
                identity = next((
                    source.get(key) for source in (update, params)
                    for key in ('compactionId', 'compaction_id', 'eventId', 'event_id',
                                'messageId', 'message_id')
                    if source.get(key) is not None), None)
                if identity is None:
                    identity = raw.get('id')
                tokens_before = next((
                    source.get(key) for source in (update, params)
                    for key in ('tokensBefore', 'tokens_before')
                    if source.get(key) is not None), None)
                tokens_after = next((
                    source.get(key) for source in (update, params)
                    for key in ('tokensAfter', 'tokens_after')
                    if source.get(key) is not None), None)
                entry = {
                    'kind': 'deepseek.compaction_update',
                    'phase': 'update',
                    'active': False,
                    'reason': kind or 'time_compacting',
                    'rawType': kind or 'session/update',
                    'blockType': kind or None,
                    'timeCompacting': time_compacting,
                    'sessionId': params.get('sessionId'),
                }
                if identity is not None:
                    entry['eventId'] = identity
                if tokens_before is not None:
                    entry['tokensBefore'] = tokens_before
                if tokens_after is not None:
                    entry['tokensAfter'] = tokens_after
                entries.append(entry)
    elif 'compact' in event_type.lower():
        entries.append({
            'kind': f'{runtime}.compaction',
            'phase': 'event',
            'active': False,
            'reason': raw.get('reason') or event_type,
            'rawType': event_type,
            'blockType': event_type,
        })
    usage = _usage_from_event(original_raw)
    cost = cache_cost(usage)
    for entry in entries:
        entry['cacheCost'] = cost
    return entries


class CompactionTracker:
    def __init__(self, source: str = 'harness'):
        self.source = source
        self.events: list[dict] = []
        self.count = 0
        self._counted: set[tuple] = set()
        self._pi_open = 0
        self._pi_pairs = 0
        self._pi_entries = 0
        self._pi_pending: dict | None = None
        self.rebuild_required = False

    @property
    def evidence(self) -> list[dict]:
        return [event['evidence'] for event in self.events
                if event.get('type') == 'compaction' and event.get('counted')]

    @property
    def compaction_evidence(self) -> list[dict]:
        return self.evidence

    def _pi_counted(self, entry: dict) -> bool:
        kind = entry['kind']
        if kind == 'pi.compaction_start':
            if self._pi_open == 0:
                self._pi_open = 1
                self._pi_pairs += 1
                self._pi_pending = {
                    key: value for key, value in entry.items()
                    if key not in {'kind', 'phase', 'active'}
                }
            return False
        if kind == 'pi.compaction_end':
            if self._pi_open == 0:
                return False
            self._pi_open -= 1
            pending, self._pi_pending = self._pi_pending or {}, None
            for key, value in pending.items():
                if key not in entry or entry.get(key) is None:
                    entry[key] = value
            if entry.get('aborted') is True or entry.get('errorMessage'):
                return False
            return True
        if kind == 'pi.compaction':
            if self._pi_pairs > 0 or self._pi_entries > 0:
                return False
            self._pi_entries += 1
            return True
        return False

    def observe(self, runtime: str, raw: dict) -> list[dict]:
        records: list[dict] = []
        normalized_runtime = runtime.lower()
        for entry in detect_compaction(normalized_runtime, raw):
            kind = entry['kind']
            key = _raw_key(normalized_runtime, raw)
            evidence_key = None
            if kind.startswith('pi.'):
                counted = self._pi_counted(entry)
            elif kind == 'opencode.time_compacting':
                evidence_key = ('opencode', entry.get('partId') or raw.get('id') or key)
                counted = evidence_key not in self._counted
            elif kind == 'opencode.compaction_part':
                evidence_key = ('opencode', entry.get('partId') or raw.get('id') or key)
                counted = evidence_key not in self._counted
            elif kind == 'codex.compaction_item':
                evidence_key = ('codex', entry.get('itemId') or key)
                phase = entry.get('phase', '')
                counted = False if phase in {'item.started', 'item.updated'} \
                    else evidence_key not in self._counted
            elif kind.startswith(('claude.', 'workbuddy.')):
                if 'block' in kind:
                    evidence_key = (kind, entry.get('messageId') or key,
                                    entry.get('blockIndex'), entry.get('blockType'))
                else:
                    evidence_key = (kind, entry.get('messageId') or key)
                counted = evidence_key not in self._counted
            elif kind.startswith('deepseek.'):
                if entry.get('eventId') is not None:
                    evidence_key = (
                        'deepseek', entry.get('sessionId'), entry['eventId'])
                else:
                    evidence_key = (
                        'deepseek', entry.get('sessionId'), kind,
                        entry.get('timeCompacting'),
                        entry.get('tokensBefore'), entry.get('tokensAfter'),
                        _canonical_hash(raw),
                    )
                counted = evidence_key not in self._counted
            else:
                evidence_key = (kind, key)
                counted = evidence_key not in self._counted
            if counted and evidence_key is not None:
                if evidence_key in self._counted:
                    counted = False
                else:
                    self._counted.add(evidence_key)
            if counted:
                self.count += 1
                self.rebuild_required = True
            cost = entry.pop('cacheCost', None)
            if kind.startswith('pi.'):
                entry['kind'] = {'pi.compaction_start': 'pi.start',
                                 'pi.compaction_end': 'pi.end',
                                 'pi.compaction': 'pi.entry'}.get(kind, kind)
                entry.pop('rawType', None)
            record = compaction_event(
                source='harness', phase=entry.get('phase') or 'event',
                harness=normalized_runtime, reason=entry.get('reason'),
                active=bool(entry.get('active')), evidence=entry,
                session_rebuild=self.rebuild_required,
                cache_cost_value=cost, counted=counted,
            )
            if counted:
                rebuilt = session_rebuild_event(
                    source='harness', harness=normalized_runtime,
                    reason=entry.get('reason'), evidence=entry,
                    cache_cost_value=cost,
                )
                ordered = ([rebuilt, record] if kind == 'pi.compaction_end'
                           else [record, rebuilt])
                self.events.extend(ordered)
                records.extend(ordered)
            else:
                self.events.append(record)
                records.append(record)
        return records


def normalize_compaction(runtime: str, raw: dict,
                         tracker: CompactionTracker | None = None) -> list[dict]:
    return (tracker or CompactionTracker()).observe(runtime, raw)


def compaction_report(events: list[dict], config: CompactionConfig | None = None,
                      runtime: str | None = None) -> dict:
    config = config or compaction_config()
    compaction_events = [event for event in events
                         if isinstance(event, dict) and event.get('type') == 'compaction']
    rebuilds = [event for event in events
                if isinstance(event, dict) and event.get('type') == 'session.rebuild']
    harness = [event for event in compaction_events
               if event.get('source') == 'harness' and event.get('counted')]
    local = [event for event in compaction_events
             if event.get('source') == 'local']
    counted_local = [event for event in local if event.get('counted')]
    cache = [event.get('cacheCost') for event in events
             if isinstance(event, dict) and event.get('cacheCost')]
    return {
        'runtime': runtime,
        'mode': config.mode,
        'bufferTokens': config.effective_buffer_tokens(),
        'keepTokens': config.effective_keep_tokens(),
        'effectiveWindowTokens': config.effective_window_tokens,
        'compactionCount': len(harness),
        'localCompactionCount': len(counted_local),
        'totalCompactionCount': len(harness) + len(counted_local),
        'compactionEvidence': [event.get('evidence') for event in harness],
        'localCompactionEvidence': [event.get('evidence') for event in counted_local],
        'sessionRebuildCount': len(rebuilds),
        'sessionRebuilds': rebuilds,
        'cacheCosts': cache,
        'cacheCost': cache[-1] if cache else None,
        'events': list(events),
    }


def append_trace(directory, turn_id, runtime: str, events: list[dict]) -> Path | None:
    if not events:
        return None
    root = Path(directory)
    path = root / 'agent-runs' / f'{turn_id}.{runtime}.jsonl'
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as output:
            for event in events:
                output.write(json.dumps(event, ensure_ascii=False) + '\n')
            output.flush()
        return path
    except OSError:
        return None
