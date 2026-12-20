# Issue #582 deterministic acceptance evidence

This document records deterministic, locally reproducible acceptance evidence for
[#582](https://github.com/ThinkFlowLab/OpenDirector/issues/582) and the
[#653](https://github.com/ThinkFlowLab/OpenDirector/issues/653) calibration definitions.
It is not a real-provider long-task calibration: real-provider long-task completion,
occupancy, compaction, quality and cache before/after measurements remain an open blocker for
closing #582's long-task calibration criterion and for promoting the provisional `buffer` /
`keep` values.

- Machine-readable receipt:
  [issue-582-deterministic-acceptance.json](issue-653-evidence/issue-582-deterministic-acceptance.json)
- Receipt verifier:
  `test_issue_582_deterministic_acceptance_receipt` in
  [test_compaction.py](../../tests/python/agent/test_compaction.py)
- Reproduce:
  `PYTHONPATH=packages/core/src:apps/api/src /home/ubuntu/projects/OpenDirector/.venv/bin/python -m pytest tests/python/agent/test_compaction.py -q`

The verifier recomputes the receipt from fixed inputs and requires equality with the committed
JSON file. It uses no network, no external model and no wall-clock or random identifiers.

## Deterministic fixture

Local selector scenario:

- Fixed conversation, unfinished job, generation spec and asset fingerprints; a running job,
  frozen asset reference, explicit user veto (`不要删除主分支`), provider token
  (`sk-abcdef123456`), and a `generate_video` tool call with result `asset-1 ready` are present
  from turn 1.
- 20 turns of deterministic transcript growth; every turn runs `select_context` in local mode
  with the previous persisted summary and with provisional 200k-window parameters. A parallel
  native-mode selection of the same history measures untrimmed full-history tokens without local
  compaction.
- The scenario stops after three turns reach the `buffer` trigger.

Fake harness scenario:

- The actual `AgentRuntimes.stream` runtime path runs the fake Pi CLI from the test suite
  (`PI_COMPACTION_CLI`) with a saved native session and fixed fingerprints.
- The fake CLI emits a Pi `compaction_start` / `compaction_end` pair and a successful reply.
- The verifier records normalized events, raw and normalized trace retention, session
  invalidation, and next-turn resume behavior.

## Parameter selection

| Parameter | Value | Source |
| --- | ---: | --- |
| Default effective window | 1,000,000 | defaults |
| Default `buffer` at 1M | 150,000 | 15% effective window |
| Default `keep` | 15,000 | provisional #653 value |
| `buffer` at 200k | 30,000 | 15% effective window |
| `keep` at 200k | 15,000 | provisional #653 value |
| Harness `autocompactBufferTokens` | 33,000 | separate harness accounting |
| Scenario mode / window / buffer / keep | local / 200,000 / 30,000 / 15,000 | accepted receipt |

The 15% / 15,000 values remain provisional starting points from #653; they are not calibrated.

## Receipt results

| Metric | Value |
| --- | --- |
| Completion | 20/20 turns (`1.0`) in the deterministic selector loop; fake Pi harness reply completed |
| Triggered turns | 18, 19, 20 (threshold 30,000 reached at turn 18 with 31,366 full-history tokens) |
| Local compaction count | 3 |
| Harness compaction count | 0 (local scenario); 1 (fake Pi harness scenario) |
| Total compaction count | 3 (local scenario); 1 (fake Pi harness scenario) |
| Session rebuild count | 3 (local scenario); 1 (fake Pi harness scenario) |
| Cache cost key omitted without usage | true (local and fake Pi harness events) |
| Real-provider long-task calibration | open |

Before/after occupancy and strategy metrics:

| Point | Turn | Full history tokens (occupancy of 200k) | Selected tokens (occupancy of 200k) | Strategy | Recent / summary turns | Triggered |
| --- | ---: | ---: | ---: | --- | --- | --- |
| Before trigger | 17 | 29,590 (14.79%) | 9,905 (4.95%) | summary | 4 / 12 | false |
| First triggered | 18 | 31,366 (15.68%) | 11,680 (5.84%) | summary | 5 / 12 | true |
| Final | 20 | 34,916 (17.46%) | 15,231 (7.62%) | summary | 7 / 12 | true |

Quality and retention invariants (all true in the receipt):

- summary schema valid with all six required string sections;
- asset ID and fingerprint preserved;
- explicit user veto preserved;
- provider token preserved;
- unfinished job and spec ID preserved;
- tool intent (`generate_video`) and its result (`asset-1 ready`) preserved together;
- latest complete turn retained;
- no empty reply placeholder rendered.

Fake Pi harness receipt:

| Check | Value |
| --- | --- |
| Reply completed | true |
| Normalized event types | `compaction`, `session.rebuild`, `compaction` |
| Normalized / local / total compactions | 1 / 0 / 1 |
| Session rebuild count | 1 |
| Raw trace compaction records | 2 |
| Normalized trace compaction records | 2 |
| Normalized trace rebuild records | 1 |
| Cache cost omitted without usage | true |
| Native session invalidated | true |
| Next-turn resume returns no session | true |

## Review-fix regressions in the same suite

- `cacheCost` is omitted from `compaction` and `session.rebuild` events when no usage exists;
  verified directly and through the fake Pi runtime trace.
- Initial local summary failure rolls back `rebuild`, `summaryRef`, strategy to
  `shrunk_recent` / `current_only` fallback, and `compaction.triggered=false`, while keeping the
  omitted-turn note.
- Pi stray or duplicate `compaction_end` records without an open start are not counted.
- Deepseek updates dedupe repeated identical events but count distinct compactions using event
  identity or time/counter fields, retaining evidence fields.
- API summary rejection (`phase='rejected'`) does not persist a summary or write to storage,
  records the readable failure event, rolls back timing/trace compaction claims, preserves the
  native session, and leaves saved conversation messages intact.

## Validation commands and results

```bash
PYTHONPATH=packages/core/src:apps/api/src /home/ubuntu/projects/OpenDirector/.venv/bin/python -m pytest \
  tests/python/agent/test_compaction.py tests/python/agent/test_context_selector.py -q
# 44 passed

PYTHONPATH=packages/core/src:apps/api/src /home/ubuntu/projects/OpenDirector/.venv/bin/python -m pytest \
  tests/python/agent/test_compaction.py tests/python/agent/test_context_selector.py \
  tests/python/agent/test_agent_gateway.py tests/python/agent/test_native_sessions.py \
  tests/python/agent/test_context_budget.py tests/python/agent/test_assistant_conversation_trace.py \
  tests/python/agent/test_assistant_conversations.py tests/test_assistant_queued_context.py \
  tests/python/agent/test_native_runtime.py tests/python/agent/test_pi_runtime.py \
  tests/python/agent/test_pi_compaction.py tests/python/agent/test_deepseek_runtime.py \
  tests/python/agent/test_agent_timing.py tests/python/agent/test_antigravity_runtime.py \
  tests/python/agent/test_jiuwenswarm_runtime.py tests/python/agent/test_agent_visual_gate.py \
  tests/python/agent/test_assistant_capability_parameters.py tests/python/agent/test_assistant_queue.py \
  tests/python/agent/test_assistant_revision.py tests/python/agent/test_runtime_catalog.py \
  tests/python/agent/test_memory_store.py -q
# 656 passed, 24 skipped in 473.04s

node --test tests/web/agent/*.test.ts
# 213 passed, 0 failed
```

The worktree linked the repository's installed `node_modules` while running the broader suite so
the bundled runtime dependency checks exercised the same path as an installed checkout.

Material gap: this evidence uses deterministic local selection and a fake Pi harness only. It
does not measure a real provider/model on a long task, does not validate real LLM task
completion or result quality, and does not close the #653/#582 long-task calibration blocker.
