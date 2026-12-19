# PR #1079 follow-up: F1–F4 root causes, fixes, and evidence

- Previous head: `c11250642616197a0330cb3d9d505ea65c3133d6`
- New head: `c8f6ff2370b8bee8b58d5ae7a18aa57d0bef9ba1` (tree `02fee47c876b16c9c075b1a2c71c6dee2e0b920c`)
- PR base commit: `717edb351dd412aeec150c73b62940a0c76b48b3`
- Fixtures/model doubles: Pi 1.10 CLI against loopback mock providers; browser fixture with scripted compaction events. No real provider was called.

## F1 — provider-neutral summarization call disables thinking

Root cause: `pi_compaction.js` called `ctx.modelRegistry.complete(...)` with `reasoning: "off"`. `complete` takes the low-level API-specific `ModelsApiStreamOptions`, which does not include `reasoning`, so the provider-neutral option was never transformed for the provider. In installed Pi 1.10, `dist/core/compaction/compaction.js` `createSummarizationOptions` omits `reasoning` when the level is `off`, while `dist/api/anthropic-messages.js` `streamSimpleWith` checks `if (!options?.reasoning)` to disable thinking; passing the literal string `"off"` would be truthy and wrongly enable thinking with an invalid budget. A direct probe confirmed that `"off"` produced `thinking: {"type":"enabled","budget_tokens":1024}` and a null `max_tokens`.

Fix: call `ctx.modelRegistry.streamSimple(model, context, options).result()`, provide Pi's exact summarization system prompt, and omit the `reasoning` property so every provider's simple-options conversion maps it to thinking disabled. Keep `maxTokens` bounded by the model/context budget.

Evidence:
- `provider-options-anthropic.log`: direct Anthropic-messages mock provider receives main request with `thinking.type == "enabled"`, `max_tokens == 6815`; summary request with `thinking == {"type":"disabled"}`, `max_tokens == 4096`, and the summarization system prompt.
- `tests/web/agent/piCompaction.test.ts` asserts `streamSimple` usage and that `reasoning` is absent.
- `tests/python/agent/test_pi_compaction.py::test_real_pi_anthropic_summary_disables_thinking` failed on `c1125064` and passes on `c8f6ff23`.

## F2 — structural compaction detection

Root cause: `model_gateway.py` concatenated text from every message role and checked for the substring `context summarization assistant`, so ordinary conversation that quoted or discussed that phrase was classified as a compaction request and had its reasoning/output settings altered.

Fix: inspect only `system`/`developer` messages and require the text (string or text blocks) to start, after leading whitespace, with Pi's summarization system prompt prefix `You are a context summarization assistant. Your task is to read a conversation`. The extension and Pi's built-in summarizer both send that exact system prompt.

Evidence:
- `tests/python/providers/test_model_gateway.py::test_compaction_detection_requires_summarization_system_message` covers system/developer matches and ignores user/assistant/tool quotes and a non-leading system mention. It failed on `c1125064` and passes on `c8f6ff23`.
- Existing gateway compaction tests now include ordinary conversations quoting the phrase and assert their reasoning/max-token behavior is unchanged.

## F3 — consecutive threshold failure breaker

Root cause: `pi.py` keyed the threshold breaker on `(reason, errorMessage, tokensBefore)`, so two consecutive threshold failures with different error wording reset the count and could loop indefinitely; an aborted failure also was not treated as a reset boundary.

Fix: count consecutive threshold failures regardless of error text, reset only on a successful (non-error) compaction or an aborted compaction, and keep overflow behavior unchanged.

Evidence:
- `tests/python/agent/test_pi_runtime.py::test_repeated_threshold_compaction_failures_stop_the_turn` uses two different error messages and asserts `pi_compaction_failed`.
- `test_threshold_compaction_break_resets_on_abort_and_counts_changing_errors` verifies an abort clears the counter and two later differing failures raise.
- Both failed on `c1125064` and pass on `c8f6ff23`; the real-Pi failure test also passes on `c8f6ff23`.

## F4 — context-window-derived input budgets

Root cause: `pi_compaction.js` used fixed 60,000-character conversation and 16,000-character previous-summary caps and never read `model.contextWindow`, so a small-context model could receive a prompt larger than its available input budget (especially with dense CJK text), and custom instructions were unbounded.

Fix: derive the output cap from `model.maxTokens` and `model.contextWindow`, reserve system/base/custom prompt overhead, derive input character budget from `(contextWindow - maxTokens - overheadTokens) * 0.75`, allocate at most 25% of input to the previous summary and the remainder (capped at 60,000) to conversation, and clip custom instructions to a context-derived limit (capped at 2,000). All clipping reports truncation markers.

Evidence:
- `tests/web/agent/piCompaction.test.ts::bounds CJK prompt inputs by the model context window` uses `contextWindow: 12000`, `maxTokens: 16384`, 25k previous summary, 50k CJK conversation, and 5k CJK custom focus; it asserts each section is bounded and truncation is reported. It failed on `c1125064` and passes on `c8f6ff23`.
- Existing real-Pi en/zh small-context compaction tests pass on `c8f6ff23`.

## Compaction stream state regression test

The web hook now routes compaction progress through `nextCompactingNow` in `apps/web/src/features/assistant/compactionState.ts`. `tests/web/agent/assistantCompactionStream.test.ts` streams scripted `{type:"compaction", active}` events through `attachChat` and verifies progress turns on and clears on completion, delta, thinking, tool, and end events while sources/plan events preserve the current state. All 35 targeted web tests pass on `c8f6ff23`.

## Validation on new head

- Targeted Python (`test_pi_runtime.py`, `test_pi_compaction.py`, `test_model_gateway.py`, `test_bundled_pi.py`): **60 passed**.
- Full agent + gateway Python (`tests/python/agent tests/python/providers/test_model_gateway.py`): **1499 passed, 111 skipped**.
- Targeted web unit (`assistantCompactionStream`, `piCompaction`, `assistantActivity`, `assistantFailure`, `piTrace`): **35 passed**.
- Full `npm test`: **1369 passed, 1 unrelated pre-existing failure** (`tests/web/ci/browserHost.test.ts` expects no Node on PATH; this environment has `/usr/bin/node`).
- `node scripts/check-i18n.mjs`: 4914 keys, 0 problems.
- `npm run check:brands`: 31 provider presets, 41 project badges.
- `npm run build`: exit 0.
- `assistant_activity.mjs` browser lane: exit 0; browser locale check: 125 pages, 0 problems; browser manifest: OK.
- Failing-before on `c1125064` with the follow-up tests: Python **9 failed, 46 passed**; web **4 failed, 2 passed**.
- Browser evidence recaptured on `c8f6ff23` with scripted fixture (no real model): `receipt.json`, screenshots 01–09, `compaction-workflow.mp4` (H.264, 1440x1000, 37.52s), `compaction-workflow.webm`, `compaction-workflow.gif` inline preview, plus base comparison 00-* from `717edb35` and `before-receipt.json`.
