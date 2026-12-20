# Issue #653 L4 上下文占用标定基线（Claude Code 三轮复跑）

本文是 [#653](https://github.com/ThinkFlowLab/OpenDirector/issues/653) L4 四轮标定基线的核对与勘误版报告，并给出供 [#579](https://github.com/ThinkFlowLab/OpenDirector/issues/579) D3 与 [#582](https://github.com/ThinkFlowLab/OpenDirector/issues/582) 使用的上下文占用、缓存与压缩计数口径，以及 `buffer` / `keep` 的临时参数建议。

- 原始报告：[#653 comment 7413807860](https://github.com/ThinkFlowLab/OpenDirector/issues/653#issuecomment-7413807860)
- #579 基线通告：[#579 comment 7413819199](https://github.com/ThinkFlowLab/OpenDirector/issues/579#issuecomment-7413819199)
- 复核意见（PASS 87/100，含 P2/P3 问题）：[#653 comment 7416405810](https://github.com/ThinkFlowLab/OpenDirector/issues/653#issuecomment-7416405810)
- 原始脱敏数据包：[rfc653-l4-baseline-2026-12-04.zip](https://github.com/user-attachments/files/35874231/rfc653-l4-baseline-2026-12-04.zip)，sha256 `f183121fab33f3087605b867b3d75a0958e0bbc960b5fe7e52434fbc8aa5d419`
- 本次核对的仓库内结构化证据（从数据包逐字节复制）：
  - [baseline-3x-summary.json](issue-653-evidence/baseline-3x-summary.json)，sha256 `023122139805503b04f2db948507db2812bba41281479072e19e76e54a43950a`
  - [sample-c-audit.json](issue-653-evidence/sample-c-audit.json)，sha256 `8fcf530deb979baf5d1f69012d2478dd6b34986cb4d2a6b4a1840a848e744ed9`

数据包中的原始 `.claude.jsonl`、逐轮工程快照与 `rfc653_bench.py` 仍只存在于上述 GitHub 附件；仓库内只固化两份脱敏 JSON 计数证据。本文的逐轮请求/缓存/峰值/守恒、压缩计数与离线回读均已从附件原始轨迹与快照重新解析核对；耗时、费用与工程核对字段引用数据包摘要，工程正文另行人工抽查。未修改测量值。

## 测量环境与工作负载

| 项 | 值 |
| --- | --- |
| 测量代码 SHA | `728b40774628307f315a2b29c466237a8c434a11` (`main`) |
| CLI / 模型 | `Claude Code 2.1.332` / `claude-opus-5-5` |
| 有效窗口 / `maxOutputTokens` | `1,000,000` / `128,000` |
| 工具集 | `Bash`, `Read`, `Skill`（`--strict-mcp-config`，空 MCP，`--setting-sources ''`） |
| 已加载插件 | `opendirector@inline (0.1.7)`、`cc-plugin-agents-md@builtin`、`cc-plugin-telemetry@builtin`、`cc-plugin-privacy@builtin`、`cc-plugin-plugin-authoring@builtin` |
| Skills | 24 个（OpenDirector 插件 6 个，Claude Code 内置 18 个） |
| 隔离方式 | `OPENDIRECTOR_ROOT=<WS_ROOT>`（`/tmp` 下，无父仓库 `AutoMem`）；`OPENDIRECTOR_API_URL=http://127.0.0.1:8051`；每轮前 `/open` 续租约 |
| 采样方式 | 起点：`claude -p "/context" --no-session-persistence --verbose --system-prompt ... --output-format stream-json --plugin-dir ... --tools Skill,Bash,Read --strict-mcp-config --mcp-config '{"mcpServers":{}}' --setting-sources '' --model claude-opus-5-5`；各轮末增加 `--resume <session_id> --fork-session --no-session-persistence`，旁路采样 `duration_api_ms=0`，不向主对话追加消息 |

工作负载为同一四轮中文画布创作场景，每轮结束后核对工程内容：

| 轮次 | 任务 |
| --- | --- |
| T1 建结构 | 创建「总纲」与「开场」「冲突」「结局」三个分场文本节点，填写非空内容，关联分场与总纲并在画布上清楚排版 |
| T2 改冲突 | 把「冲突」改写得更紧张并加入倒计时元素，同时更新「总纲」保持两者一致 |
| T3 加角色 | 新增「角色设定」文本节点，写两个主要角色的姓名、动机与说话风格，并和总纲及三个分场关联 |
| T4 改结局并排版 | 将结局改为开放式结局并同步总纲，按「角色设定、总纲、开场、冲突、结局」从左到右排列 |

三次独立复跑的会话标识：

| 运行 | 项目 ID | 对话 ID | 唯一的模型请求 `message.id` 数 |
| --- | --- | --- | ---: |
| Run 1 (`rfc653-l4-run1`) | `ae061984-d31f-401a-9e50-2ce5007c7775` | `6ee1f861-d5b2-57eb-82d2-30d2ead7893e` | 30 |
| Run 2 (`rfc653-l4-run2`) | `42e06c45-ee80-417f-bb5a-374753dce033` | `a4857c61-43cd-59e4-88de-41674a1d02db` | 36 |
| Run 3 (`rfc653-l4-run3`) | `1201b014-cbcb-473a-ad92-6481aecc816c` | `457a7c4e-a29a-5957-af68-ebb11381d98a` | 23 |

三轮共 89 个唯一 `message.id`，跨轮/跨运行零重复；每轮 `dedup_cache_read` 与轮末 `result.usage.cache_read_input_tokens` 在 12/12 轮精确相等。

## 三轮汇总结果（已核对）

| 运行 | 总耗时 | 模型请求数 | T4 单请求峰值输入（占 1M） | 累计去重 `cache_read` | 累计 `cache_creation` | 压缩次数 | 总费用 | 严格 System+Tools (`4,129`) 占比 | API 校准启动固定项 (`~7.1k`) 占比 | 数学上界 (`~9.1k`) | 对话历史下界 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Run 1 | 269.7s | 30 | 51,187 (5.12%) | 967,170 | 51,185 | 0 | $0.950 | 12.4% | 21.4% | ≤27.3% | ≥72.7% |
| Run 2 | 269.1s | 36 | 54,369 (5.44%) | 1,264,053 | 50,238 | 0 | $1.011 | 11.8% | 20.1% | ≤25.5% | ≥74.5% |
| Run 3 | 241.0s | 23 | 48,663 (4.87%) | 705,193 | 44,532 | 0 | $0.815 | 13.5% | 22.8% | ≤29.0% | ≥71.0% |
| **中位数** | **269.1s** | **30** | **51,187 (5.12%)** | **967,170** | **50,238** | **0** | **$0.950** | **12.4%** | **21.4%** | **≤27.3%** | **≥72.7%** |

精确守恒检查（无隐性压缩）：

```text
Run 1: T1_req1_cache_read(0)     + sum(dedup_cache_creation, 51,185) + T4_last_input(2) = 51,187 == T4_peak_input
Run 2: T1_req1_cache_read(4,129) + sum(dedup_cache_creation, 50,238) + T4_last_input(2) = 54,369 == T4_peak_input
Run 3: T1_req1_cache_read(4,129) + sum(dedup_cache_creation, 44,532) + T4_last_input(2) = 48,663 == T4_peak_input
```

### 逐轮中位数与范围（n = 3）

| 轮次 | 请求数 中位数 [范围] | 单请求峰值 中位数 [范围] | 去重 `cache_read` 中位数 [范围] | 净增 `cache_creation` 中位数 | 启动固定项 (`~7.1k`) 占比中位数 | 上界 (`~9.1k`) 中位数 | 对话历史下界中位数 | 压缩次数 | 工程结果核对 |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| 起点 (P0) | — | — | — | — | — | — | — | — | 原生 `/context`：三轮完全一致 `4.1k / 1m`；`usedTokens=4,100`，`Free space=962,900`，`Autocompact buffer=33,000` |
| T1 建结构 | 12 [10–20] | 31,425 [29,690–37,529] | 245,854 [204,817–535,824] | 29,688 | 31.9% | ≤40.8% | ≥59.2% | 0 | 自动化 3/3 通过（4 个文本节点完整）；但 Run 1 T1 `groupCount=0`、无分组/文本互链，关联目标为 2/3 完整 + 1/3 部分；三轮 `formal references=0` 为已知文本互连缺口 |
| T2 改冲突 | 4 [3–4] | 35,536 [33,347–41,539] | 125,670 [98,011–157,705] | 4,010 | 21.8% | ≤27.9% | ≥72.1% | 0 | 自动化 3/3 通过（冲突与总纲均加入倒计时） |
| T3 加角色 | 6 [6–8] | 44,316 [40,906–47,373] | 266,734 [228,635–309,203] | 5,834 | 18.4% | ≤23.6% | ≥76.4% | 0 | 自动化 3/3 通过（5 个文本节点，双角色姓名/动机/说话风格；`references=0`） |
| T4 改结局并排版 | 6 [4–6] | 51,187 [48,663–54,369] | 286,443 [173,730–303,790] | 6,996 | 14.9% | ≤19.1% | ≥80.9% | 0 | 自动化 2/3 + 人工确认 1/3：Run 2 T4 `outline_synced_ending=false` 为关键词漏匹配，正文与总纲均为开放式结局；三轮阅读顺序 `x` 均严格递增 |

Run 2 T4 人工核对正文：结局写「切黑：她上没上车，没有答案」，总纲写「画面定格切黑，去留留给观众」，两者一致；自动化关键词集合未命中「切黑/留给观众」。三轮最终阅读顺序 `x`：Run 1 `[0, 500, 1100, 1600, 2100]`、Run 2 `[60, 520, 1100, 1580, 2060]`、Run 3 `[40, 540, 1040, 1540, 2040]`。

### 窗口快照与数据来源

三次运行的 15 个基线采样点（起点 + 12 轮末）`status` 均为 `ok`，无缺失：

- 起点均为 `native_context_live_startup`：`System prompt 1,100`、`System tools 30`、`Skills 3,000`、`Memory files 0`、`Messages 10`、`Autocompact buffer 33,000`、`Free space 962,900`，`usedTokens=4,100`（`/context` 显示为 `4.1k / 1m`），`deferredItems=[]`。
- 12 轮末均为 `native_context_resume_fork`。Run 1 的 T1→T4 `usedTokens` 依次 `29,900 / 33,600 / 44,500 / 51,400`，Run 2 `37,800 / 41,700 / 47,600 / 54,400`，Run 3 `31,700 / 35,800 / 41,200 / 48,900`；`Autocompact buffer` 始终 `33,000`，T4 `Free space` 分别为 `915,600 / 912,600 / 918,100`。
- 原生 `/context` 分类 token 是四舍五入后的显示值（如 `1.1k`、`3k`、`33k`）；`usedTokens` 在本数据中等于 `effectiveWindow - freeSpaceTokens - autocompactBufferTokens`，不能把各分类的舍入值当精确 token 边界。

## 口径定义（供 #581 / #582 复用）

### 上下文占用

| 指标 | 定义 | 本基线值 / 数据来源 |
| --- | --- | --- |
| `effectiveWindow` | 模型有效上下文窗口 token | `1,000,000`；来自原生 `/context` 快照与轮末 `modelUsage` 上下文窗口 |
| `requestTotalInput` | 单次模型请求 `input_tokens + cache_creation_input_tokens + cache_read_input_tokens`；同一 `message.id` 只保留最后一次出现（去重） | 原生日志 `assistant.message.usage` |
| `peakInputTokens` | 单轮内所有去重请求 `requestTotalInput` 的最大值，即单轮请求输入峰值 | T4 中位数 `51,187`，范围 `48,663–54,369` |
| `windowOccupancyPct` | `peakInputTokens / effectiveWindow * 100` | T4 中位数 `5.12%`，范围 `4.87%–5.44%` |
| `snapshotUsedTokens` | 原生 `/context` 报告的本窗口已用 token（不含 Free space 与 Autocompact buffer）；状态为 `missing` 时表示未知，不能当作 0 | 基线全部 `status=ok`；Sample C 的 T1–T3 为 `missing` |
| `snapshotOccupancyPct` | `snapshotUsedTokens / effectiveWindow * 100` | T4 原生快照中位数 `51,400`，`5.14%` |
| `autocompactBufferTokens` | CLI 原生保留缓冲；与 #582 产品参数 `buffer` 分开记录，不能假设相等 | 恒为 `33,000`（`3.3%`） |
| `freeSpaceTokens` | 原生 `/context` 报告的空闲空间 | T4 中位数 `915,600`，范围 `912,600–918,100` |
| 快照分类 | `System prompt`、`System tools`、`Skills`、`Memory files`、`Messages` 分别列出；`deferredItems`、`memoryFiles` 单独保留 | 基线无 `Memory files`、`deferredItems=[]` |
| `sourceKind` / `status` | 标明原生报告或估算/缺失：基线起点 `native_context_live_startup`，轮末 `native_context_resume_fork`；旁路恢复改变分类时标 `reconstructed_estimate_resume_fork` 并附 `caveats`；无法采样时 `missing` | Sample C 历史轮末为 `reconstructed_estimate_resume_fork` |

### 缓存与固定前缀

缓存读取分母与窗口构成分母不同：窗口占用看单请求峰值，缓存占比看整轮/整跑累计去重 `cache_read`。

| 指标 | 定义 |
| --- | --- |
| `dedupCacheReadTokens` | 按 `message.id` 去重后，对每个请求保留最后一次 usage，求 `cache_read_input_tokens` 之和（缓存命中） |
| `dedupCacheCreationTokens` | 同上口径的 `cache_creation_input_tokens` 之和（前缀重建/写入） |
| `dedupInputTokens` | 同上口径的非缓存 `input_tokens` 之和 |
| `turnCacheReadMatchesResult` | `dedupCacheReadTokens == result.usage.cache_read_input_tokens`；基线 12/12 为真 |
| `cacheHitRatio` | 如需比率：`sum(cache_read) / (sum(input) + sum(cache_creation) + sum(cache_read))`，分子分母必须来自同一去重请求集合；报告中沿用原口径直接以累计 `cache_read` 为分母计算固定前缀占比 |
| `turnCostUsd` | 轮末累计费用与上一轮累计费用之差；整跑费用为轮末 `result` 的费用 |
| `monotonicDrops` | 相邻去重请求 `requestTotalInput` 下降的索引列表；用于发现上下文被静默截断/压缩的迹象，基线全 0 |

固定前缀与匹配公式（`F_strict = 4,129` 为 API 首缓存断点的精确 System+Tools token；`F_startup = 7,129 ≈ 4,129 + 约 3,000 Skills`，Skills 值来自原生 `/context` 的 `3k`，是 API 校准估算而非精确边界；`C_upper` 为 T1 首请求 `requestTotalInput`，包含 T1 首条用户提示，Run 1 `9,111`、Run 2/3 `9,105`；`N` 为去重请求数；`r0` 为 T1 首请求实际 `cacheRead`，Run 1 冷缓存 `0`、Run 2/3 热缓存 `4,129`）：

```text
严格 System+Tools 占比 = (r0 + (N - 1) * 4,129) / 累计去重 cache_read
启动固定项占比估算    = (r0 + (N - 1) * 7,129) / 累计去重 cache_read
固定前缀上界占比      = (r0 + (N - 1) * C_upper) / 累计去重 cache_read
对话与工具历史下界    = 1 - 固定前缀上界占比
```

- 整跑公式直接用整跑 `N` 与累计 `cache_read`；逐轮公式中 T1 用 `r0 + (N_T1 - 1) * F`，T2–T4 因续聊首请求已命中暖前缀，用 `N_turn * F`（上界同理用 `N_turn * C_upper`）。
- 结果：严格 System+Tools 整跑中位数 `12.4%`（范围 `11.8%–13.5%`）；启动固定项估算整跑中位数 `21.4%`（范围 `20.1%–22.8%`），逐轮中位数 `31.9% → 21.8% → 18.4% → 14.9%`；上界整跑中位数 `≤27.3%`（范围 `25.5%–29.0%`），逐轮中位数 `≤40.8% → 27.9% → 23.6% → 19.1%`；对话历史下界整跑中位数 `≥72.7%`（范围 `71.0%–74.5%`），逐轮中位数 `≥59.2% → 72.1% → 76.4% → 80.9%`。
- 首请求口径说明：若错误地把 `7,129` 也计到首请求（即 `N * 7,129 / 累计 cache_read`），整跑范围为 `20.3%–23.2%`（中位数 `22.1%`）；报告采用的 `20.1%–22.8%` 是上面的首请求校正公式。Run 1 冷启动首请求 `cache_read=0`，Run 2/3 热启动首请求 `cache_read=4,129`，它们都只读取了严格 System+Tools 断点，Skills 约 `3.0k` 在首请求以 `cache_creation` 写入，因此启动固定项不是每请求都精确命中的量。

### 压缩次数与证据

`compactionCount` 只统计原生轨迹中显式可观察的 harness 压缩证据，不把普通上下文增长或估算变化算作压缩：

1. 系统事件 `type=system` 且 `subtype` 小写包含 `compact`；
2. 助手消息 `content` block 的 `type` 小写包含 `compact`。

每条命中都写入 `compactionEvidence`（事件来源、`subtype` 或 `messageId`/`blockType`），因此可审计。对 #582 的跨 harness 口径，应把各 harness 的原生压缩证据归一到可计数的 `compaction` 事件并保留原始证据：Pi 的 `compaction` 会话条目 / `compaction_start`、`compaction_end`（适配层为 `{type:"compaction", active, reason?}`），OpenCode 的压缩 part 与 `time_compacting`，Codex 的 compaction item，Claude 的 compaction block；同一次压缩的开始/结束对只计一次，并单独记录 `session.rebuild`。本地摘要触发的压缩也应记同类事件并标明来源，便于和 harness 压缩区分。压缩前后对比至少记录：

- 完成率：自动化工程核对通过轮数 / 总轮数；人工裁决另列，不改写自动化结果。
- 上下文占用：压缩前后每轮 `peakInputTokens`、`windowOccupancyPct`、原生快照 `usedTokens`/`freeSpaceTokens`/`autocompactBufferTokens`。
- 压缩次数与证据：`compactionCount`、`compactionEvidence`、`monotonicDrops`。
- 结果质量：结构化工程核对 checks 与人工核对说明。
- 缓存命中与重建成本：压缩前后 `dedupCacheReadTokens`、`dedupCacheCreationTokens`、`turnCacheReadMatchesResult`、`turnCostUsd`；压缩导致前缀重建时，下一次请求的 `cache_creation` 与 `cache_read` 骤降应在 trace 中可见。
- 守恒诊断：对无压缩、单调增长区间，`T1_req1_cache_read + sum(dedup_cache_creation) + T4_lastRequest.input_tokens == T4_peakInputTokens`；本次三轮全部精确成立。

本次基线结果：**12/12 轮 `compactionCount=0`、`monotonicDrops=[]`**，无任何 `compact` 系统事件或 compaction block；所有轮次请求输入单调递增并满足守恒。

## 对 #579 D3 / #582 的参数建议（临时值，未完成压缩标定）

基线事实：

- 4 轮任务结束时单请求输入峰值中位数 `51,187 tokens`（最大 `54,369`，占 1M 窗口 `5.44%`）；原生快照 `Free space` 始终大于 `912k`，`Autocompact buffer` 固定 `33k`。
- 全程 0 次压缩、0 次请求输入下降；T1 单轮净增 `cache_creation` 中位数 `29,688`，T2–T4 仅 `4,010 / 5,834 / 6,996`，说明 T1 引入的历史占后续上下文增长的主体，短中程任务远未触及窗口压缩触发条件。
- 累计 `cache_read` 中，对话与工具历史下界占 `≥71.0%–74.5%`（中位数 `≥72.7%`），严格 System+Tools 固定前缀仅 `11.8%–13.5%`，API 校准启动固定项约 `20.1%–22.8%`。固定前缀不是缓存读取的大头，但每次压缩/折叠会改变前缀并产生重建成本。

因此：

| 参数 | 建议起点 | 理由与限制 |
| --- | --- | --- |
| `buffer` | 保留 RFC #579 初值 **15% 有效窗口**（1M 窗口下为 `150,000` tokens；200k 窗口下为 `30,000` tokens）；实现前需在 #582 明确它是「预留余量」还是「占用触发阈值」，并与原生 `autocompactBufferTokens=33,000` 分开记账 | 本基线最大占用仅 `5.44%`，两种语义下都未触发压缩，无法用本数据验证该值；15% 与原生 33k 缓冲不同量级，不应混写 |
| `keep` | 保留 RFC #579 初值 **15,000 tokens 原文**（最近轮次原文 + 摘要）；同时约束不超过 `effectiveWindow - buffer` 及输出预留后的可用预算 | T2–T4 每轮净增约 `4.0k / 5.8k / 7.0k`，15k 大致覆盖最近两轮的净新增，而 T1 约 `29.7k` 的工具/schema 历史应优先折叠/摘要；该保留长度尚未在真实压缩前后对照中验证 |

**未满足的标定条件（阻塞 #582 验收，也阻塞 #579 D3 从初值变为定值）**：本次 L4 四轮基线没有触发任何压缩，缺少压缩前/后的完成率、上下文占用、压缩次数、结果质量与缓存命中/重建成本对比。关闭 #579 D3 / #582「长任务标定报告」前，必须在会实际触发压缩的长任务（更长会话或更小有效窗口）上记录至少一次真实压缩事件及前后指标，再决定是否调整 `buffer` / `keep`；在此之前只能把 15% / 15,000 作为临时起点，不能宣称为已标定参数。短中程任务（如本基线）优先价值仍是稳定前缀，并配合 #581 折叠历史工具结果、控制前缀重建成本。

## #653 验收项核对

| 验收项 | 证据与结果 | 判定 |
| --- | --- | --- |
| 1. 固定代码、CLI、模型与插件，独立复跑三次；每轮核对工程内容并附窗口占用、缓存读数、压缩事件及数据来源 | 固定 `main @ 728b4077`、`Claude Code 2.1.332`、`claude-opus-5-5`、插件与 24 Skills；Run 1–3 共 12 轮、15 个采样点 `status=ok`；12/12 去重缓存读取与轮末 usage 精确对齐；三轮 0 压缩并满足守恒；`baseline-3x-summary.json` 记录逐轮快照、`sourceKind`、`turnUsage`、`businessVerification` | 满足；但需按本文勘误理解工程核对：自动化 `11/12` 通过（Run 2 T4 为关键词漏匹配，人工确认同步），Run 1 T1 关联目标部分缺失，三轮 `formal references=0` 为已知缺口 |
| 2. 用样本 C 第 2 轮校验去重缓存读取 `140,434` 与轮末 usage 对齐；另行验证历史会话分类快照，旁路恢复改变上下文时标记重建估算 | 样本 C（项目 `0494089d-6c87-4f8a-bce2-5345e79c3ba8`，对话 `fc5b16b6-db10-51d5-899a-129426b4c376`，harness session `39aff0c1-5864-4d8a-afee-e45874ac9fc4`）T2 `dedupCacheReadTokens=140,434`，与 `result.usage.cache_read_input_tokens=140,434` 相等；4 轮均对齐（T1 `201,965` / T2 `140,434` / T3 `282,290` / T4 `229,363`），0 压缩 | 满足；历史旁路快照 `sourceKind=reconstructed_estimate_resume_fork`，附 caveat 精确说明分类偏移：原生报告 `System prompt 1100→756`、`System tools 110→110`，快照 `usedTokens=49,200 / 1m` 与 API 峰值 `49,180` 基本对齐（`/context` 取整差异），但分类拆分为重建估算。原报告所写 `System tools 3.0k→110` 是把 API 校准的 tool schemas 估算误写为原生分类，现予更正 |
| 3. 关闭并重开报告后可定位起点与任一轮末；清理详细 trace 后仍可读取快照，不调用模型或重放对话 | 报告位于可重开的 GitHub issue 评论并附数据包；`snapshots/` 18 个文件共 `117,537` 字节（`114.8 KiB`），`snapshots-sample-c/` 6 个文件 `21,075` 字节；拷贝到零 `.jsonl` 目录后执行 `python3 rfc653_bench.py read --snapshots-dir snapshots` 返回 3 个对话各 5 个点，`--project ae061984-... --point 3` 唯一定位 Run 1 T3，`--point 4` 返回 3 个对话各 1 点；脚本 `read` 只读 JSON，不调用模型 | 满足；但脚本位置有 P3 限制（见下） |

## 与原报告的差异、限制和复现说明

1. **工程核对措辞更正**：原报告「12/12 轮均达到预期」与 `allBusinessPassed=false` 冲突；准确说法是自动化 `11/12`（Run 2 T4 `outline_synced_ending=false`，人工核对正文确认同步），且 Run 1 T1 `groupCount=0`、无 group/text 互链，自动化仅凭 4 个不同位置通过，因此关联目标不是 3/3 完整；三轮 `formal references=0` 是文本互连已知缺口。
2. **样本 C 分类偏移更正**：原生 `/context` 偏移是 `System prompt 1100→756`、`System tools 110→110`；`~3.0k` 是 API 校准下对 tool schema 的推断，不是原生 `System tools` 分类值。样本 C 的对话 ID 为 `fc5b16b6-...`，`39aff0c1-...` 是 harness 会话 ID，二者应分别标注。
3. **固定前缀公式澄清**：报告 `4,129 / ~7.1k / ~9.1k` 分别对应严格 System+Tools、加上原生 `/context` 的 `3k` Skills 估算、以及 T1 首请求总输入上界；`~7.1k` 不是精确 token 值。占比采用首请求实际 `cache_read` 校正公式；若不校正，`7,129` 每请求口径会得到 `20.3%–23.2%`。上界包含 T1 首条用户提示，因此对话历史下界是保守下界。
4. **脚本与数据包限制**：
   - `rfc653_bench.py` 在导入时执行 `REPO = Path(__file__).resolve().parents[3]`，若解压到 `/tmp/rfc653-shallow/` 这类浅目录，`read` 会在第 30 行 `IndexError`；原数据包的嵌套目录 `.../rfc653-l4-baseline-2026-12-04/rfc653_bench.py` 深度足够可运行。复现时应保留至少四级嵌套路径，后续修脚本需移除浅目录依赖。
   - `baseline-3x-summary.json` 中保存的 `prefixBounds` 不是本报告最终口径：脚本用 Point-0 原生非消息合计 `4,130` 作为 `startupFixedPerReq`（未加 API 校准的约 `3.0k` tool schemas），且把 `strictSysToolsPerReq` 设为 T1 首请求 `cache_read`（Run 1 为 `0`，导致 Run 1 所有轮 `strictSysToolsSharePct=0`）。本报告的严格 System+Tools `12.4%` 与启动固定项 `21.4%` 是按上节公式重算的结果；`prefixBounds` 中的上界/下界字段与报告一致。接入 #582 时应显式采用本文件的公式，不能直接取脚本的 `startupFixedSharePctEst` 或 Run 1 的 `strictSysToolsSharePct`。
   - 数据包 `README.md` 只写了 `read` 命令，没有逐步 `run` 配方（服务启动、`--ws-root`、脚本放置）；`audit-sample-c` 还引用旧的 `notes/agent-cli-bench/...` 路径，未包含在当前包内；因此“重新执行完整采样”目前不能只照 README 独立完成，本报告的复跑结论来自附件中的原始记录与脚本核对，而非本次从零重跑采样。
   - 原始轨迹只在 GitHub 附件中，未纳入仓库；仓库内固化两份 JSON 摘要以支持计数复核。附件下载 sha256 为 `f183121fab33f3087605b867b3d75a0958e0bbc960b5fe7e52434fbc8aa5d419`。
5. **未覆盖范围**：只有 `Claude Code 2.1.332` 单一 harness、`claude-opus-5-5` 与 1M 窗口；未包含其他 provider/模型、小窗口或真正触发压缩的长任务，也未测量 OpenDirector 自身本地摘要/压缩（#582 尚未实现）。这些均属于后续二期/长任务标定，不应从本基线外推。

### 核对命令

```bash
# 下载并核对附件摘要
sha256sum rfc653-l4-baseline-2026-12-04.zip
# f183121fab33f3087605b867b3d75a0958e0bbc960b5fe7e52434fbc8aa5d419

# 解压到足够深的目录（避免脚本 parents[3] 越界）
unzip -q rfc653-l4-baseline-2026-12-04.zip -d /tmp/rfc653-audit
cd /tmp/rfc653-audit/rfc653-l4-baseline-2026-12-04

# 离线回读（可先把 snapshots 拷到不含任何 .claude.jsonl 的目录再执行）
python3 rfc653_bench.py read --snapshots-dir snapshots
python3 rfc653_bench.py read --snapshots-dir snapshots --project ae061984-d31f-401a-9e50-2ce5007c7775 --point 3
python3 rfc653_bench.py read --snapshots-dir snapshots --point 4

# 结构化摘要核对（仓库内证据）
sha256sum docs/development/issue-653-evidence/baseline-3x-summary.json
# 023122139805503b04f2db948507db2812bba41281479072e19e76e54a43950a
sha256sum docs/development/issue-653-evidence/sample-c-audit.json
# 8fcf530deb979baf5d1f69012d2478dd6b34986cb4d2a6b4a1840a848e744ed9
```

本次另用临时 Python 脚本对附件中 3 次运行与样本 C 的全部 `.claude.jsonl` 逐请求解析：按 `message.id` 去重并保留最后 usage，核对 `requestsCount`、`dedupInputTokens`、`dedupCacheCreationTokens`、`dedupCacheReadTokens`、`peakInputTokens`、首末请求、`compactionCount`、`monotonicDrops`、`systemSubtypes` 与 `result.usage`，结果与 `baseline-3x-summary.json` 及 `sample-c-audit.json` 全部一致；同时用 `baseline-3x-summary.json` 重算了上表全部中位数、范围与占比公式。临时脚本未提交仓库，复核数据见仓库内两份 JSON。
