# Issue #650 / Seed Audio 1.5 验收报告

日期：2026-12-05
验证分支：`feat/seed-audio-1-5-minimal`（工作区 `/tmp/od-seed`）
真实模型：`doubao-seed-audio-1-5-261128`（Ark 北京 `/api/v3`）
证据根目录：`evidence/seed-audio-1-5/`（随 PR 分支发布，见 `receipts/README.md`）

## 一、结论摘要

- **适配器、业务服务、Agent 工具链与画布前端已连通**：音频节点提供翻配/文生音频/参考生音频/分轨操作、目标语与源语、SRT 选择、预置音色与注册音色输入、可播放配音成片开关；结果卡可直接播放视频，版本历史展示主结果、音轨与字幕附件。
- **Prompt 1「视频重配音」已可按验收方式完成**：翻配 API 本身拒绝文本输入，因此 Prompt 1 走 `text2audio + 视频参考 + outputVideo`；真实请求携带完整 2475 字符 Prompt 与视频，产物为 19.767 秒可播放 MP4（画面复制、生成声轨混入），19.2–19.8s 尾段实测 −66.1 dB mean，收束到静音，独立复合音轨同时保留。
- **中文→英文翻译翻配通过**：19.876s 成片、独立复合音轨、六句英文目标字幕与六句中文源字幕（SRT+JSONL）全部落库并可重开。
- **同源 ja/ko 通过**；**审定 SRT 翻配通过**（返回字幕与审定文件逐条一致）；**分轨**得到 `speaker/sfx/bgm` 三轨并本地混出 `composite` 轨。
- **画布验收链路已在浏览器验证**：节点版本徽标 4、对话框「共 4 个版本」与「附件产物（4）」一致；英文界面显示 “Side artifacts (4)”；中英文字幕可逐条展开查看；视频结果可播放。
- **无效输入现在是本地 input 错误**：越界 SRT 在发请求前被拒绝，分类为 `input`，中英文都有具体提示；不再误报为 provider 故障。
- 已知外部限制：注册自有音色的**上传**需要有效的 Ark 项目名；本环境无法创建/获知该项目名，已有 `file-…` 音色 ID 返回 404。适配器已按 `file://` 方案发送并在单测中固定，但真实复用未能验证（预置音色已验证）。

## 二、验证方法

- 在线场景均走真实业务路径：`CreationProjects(LocalProjects(...))` → `generationSpec.create` / `canvas.show` / `generationSpec.update` / `reference.add` / `generation.submit`，不是直接调 HTTP。
- 服务与 TOS 存储通过 `ModelConfigs.save` / `save_storage` 注册；视频/音频用 TOS 预签名 URL 交给 Ark；结果由适配器下载、落库并记录 provenance。
- 媒体用 `ffprobe`、`ffmpeg volumedetect`、SSIM 与 SHA-256 校验；请求体保存在每个场景的 `receipt.json`。
- 画布用 Playwright + 系统 Chrome，连接本地 API（127.0.0.1:18000）与 Vite（127.0.0.1:5173），分别在中文与 en-US 浏览器语言下截图。
- 场景驱动：`/tmp/seed_live.py <scenario>`，每个场景独立 data root 与证据目录。

## 三、逐条验收

### Agent / 业务流程

#### 1. 视频重配音（19.8s 视频 + Prompt 1）—— ✅ 通过（经 outputVideo 路径）

- 场景 `video_prompt1`：`taskType=text2audio`、视频参考、`outputVideo=true`、Prompt 1。
- 请求体：`content=[text(2475 字符), video_url]`，视频经 TOS 发布为 https 地址。
- 产物：`primary.mp4` 11,780,355 B，视频 19.7667s / 音频 19.760s；`audio_track composite:0` 保留。
- 尾段 19.2–19.8s：mean −66.1 dB / max −47.9 dB，符合“渐弱至静音”；整段 mean −20.9 dB / max −3.4 dB。
- 结论：Prompt（对白、音效、配乐、收尾）由 text2audio 执行，结果回贴为可播放视频，满足“按 Prompt 重新生成并交付成片”的验收方式。翻配 API 不接受文本，因此不使用 dubbing 路径执行 Prompt 1。

#### 2. 视频翻译（中文视频 + Prompt 2）—— ✅ 通过（音色/情绪无客观声学判定）

- 场景 `dubbing_translation`（`targetLanguage=en`）：
  - `primary.mp4` 9,465,143 B / 19.876s（1920×1080，30fps）；`audio_track composite:0` 19.775986s。
  - `target_srt` 六句英文，`target_jsonl`，`source_srt` 六句中文，`source_jsonl`。
  - 原画面与源视频按 640 宽比较 SSIM `All:0.982250`（Y 0.977124），说明画面保留。
  - 字幕最后一句止于 19.775s，与 19.8s 成片同步。
- Agent 链路：`test_the_assistant_dubs_a_video_into_the_target_language` 断言翻配请求无 text、产物角色 `primary/audio_track/subtitle`、采用项为视频；`test_the_assistant_places_the_dubbed_voice_on_the_timeline` 断言独立音轨可写入时间线。
- 局限：音色相似度、情绪、原声残留没有 ASR/声纹工具做客观判定；以服务商字幕、时长与音轨证据为准。

#### 3. 定位产物、重开 provenance —— ✅

- 全新 `LocalProjects` 实例重开项目 `03052168-…`：10 个 job、13 个 result、16 个资产全部恢复；job `dc446487` 的 6 个结果（视频、复合音轨、target/source SRT+JSONL）与全部资产的 `provenance.jobId` 一致。
- 节点 `eeeeeeee-…` 重开后版本列表 4 条（两次翻配的 primary + composite），附件 4 条（target/source SRT+JSONL），当前结果为首映英文视频。
- 失败历史保留 3 个 `failed` job（provider 返回 `SpeechContentNotSpecifiedByPrompt`），未生成结果，便于用户复核。

### 画布

#### 4. 画布自动翻译配音 UI —— ✅

- 音频节点组合器提供：操作选择（语音生成 / 视频重配音 / 分轨）、目标语/源语、SRT 选择（仅 `application/x-subrip`）、预置音色 datalist 与注册音色输入、可播放配音成片开关。
- 结果卡：音频节点当前资产为视频时渲染可播放视频卡；视频/音轨/字幕都在版本历史中可查看。
- 截图：`2-version-list.png`（中文：徽标 4、共 4 个版本、附件产物 4、字幕展开）、`ui-18-dialog-en.png`（英文：Side artifacts (4)、Target subtitles · English）。
- 版本徽标与对话框使用同一过滤：附件（字幕）不进入版本列表，但可在“附件产物”面板审阅。

#### 5. 同源多语种 ja/ko —— ✅

- `dubbing_ja` / `dubbing_ko`：同一 19.8s 源视频，成片 19.876s、复合音轨 19.775986s、六句目标字幕。
- 术语一致：リーマン予想 / 리만 가설；100万ドル / 100만 달러；1/2の直線 / 1/2 선。
- 每个语种是独立 job 与独立版本集；节点版本带 `targetLanguage` 标识。

#### 6. 按字幕重配音（审定 UTF-8 SRT）—— ✅

- `srt_dubbing`：`targetLanguage=en` + 审定 SRT；返回 `primary.mp4` 19.876s、复合音轨、target/source 字幕。
- 返回的 `target_srt` 与 `approved-en.srt` 逐条一致（服务商只在末尾追加一个空行：468 B vs 467 B）。
- 本地校验：UTF-8（含 BOM）、时间行、结束不早于开始、开始严格递增、**每条 cue 的结束时间**都在视频时长 +500ms 内。
- `srt_out_of_range`：19.8s 时间轴 SRT 配 5s 视频，在提交前被本地拒绝：`category=input`、`stage=submit`、消息“字幕时间轴超出视频时长，请改用与该视频对应的 SRT。”，未发出网络请求。
- 时间线采用：Agent 测试断言独立音轨可写入时间线并被引用。

#### 7. 文生音频 —— ✅

- `text2audio_mp3` 60,068 B / 2.403s；`text2audio_wav` 684,082 B / 3.757s（44.1kHz）。
- 预置音色 `speaker://zh_female_vv_uranus_bigtts` 场景成功（`voice_preset`）。

#### 8. 图片参考 —— ✅

- `image_ref`：场景图 + 台词；`primary.mp3` 78,040 B / 3.527s；请求 `text + image_url`。

#### 9. 音频参考 —— ✅

- `audio_ref`：角色样音 + 新台词；`primary.mp3` 87,235 B / 4.101s；请求 `text + audio_url`。

#### 10. 视频参考（含按需生成可播放配音视频）—— ✅

- `video_ref`：带时点 Prompt + 5s 视频；音频产物 5.042s。
- `video_prompt1`：Prompt 1 + 19.8s 视频 + `outputVideo`；输出可播放 MP4（见第 1 条）。
- `test_a_playable_revoice_video_needs_a_video_reference` 与 `test_a_playable_revoice_video_accepts_one_video_reference` 固定作用域与媒体清单。

#### 11. 音视频参考 —— ✅

- `video_audio_ref`：视频 + 角色样音 + 台词；请求 `text + audio_url + video_url`，输出 5.042s 音频。

#### 12. 音频分轨 + 复合 —— ✅

- `separation_real`：真实课堂人声 19.8s；服务商返回 `speaker` / `sfx` / `bgm` 三 stem；适配器保留首轨 stem 身份（`speaker:0`），本地用 ffmpeg `amix` 生成 `composite:0`；三路 stem 均 19.800816s，本地混出的 `composite` 为 19.826939s；全部 44.1kHz 立体声，sha256 各不相同（`measurements.json`）。
- `test_separation_keeps_the_stem_identity_of_the_adopted_result` 固定 stem 身份。

#### 13. 固定音色复用 —— ⚠️ 预置已通，注册音色受外部限制

- 预置音色：真实 `voice_preset` 场景成功；六个预置音色在 2026-12-05 逐一请求均返回 200 + 1 个音频产物（`scenarios/voice_presets/receipt.json`）；`voice_uri` 把裸 ID 映射为 `speaker://`。
- 注册音色：`voice_uri` 把 `file-…` 或 `file://…` 映射为 `file://`；请求体单测覆盖。
- 未能真实验证：本环境没有可用的 Ark 项目名，注册上传返回 `InvalidParameter: Project is invalid`；已有 `file-v-<redacted>` 返回 404 `ResourceNotFound`。这是账户/项目配置问题，不是适配器协议问题。

### 交互与回归

#### 14. 中英文交互、无效输入、下载失败、重开、TTS 回归 —— ✅

- 双语：新增的后端校验错误在 `localization.py` 与前端 `errors.ts`（zh-CN/en-US）同时提供具体文案；`check:i18n` 3917 keys、0 problems。
- 无效输入：本地验证覆盖 UTF-8/格式/顺序/范围/音色作用域/成片作用域/参考组合；越界 SRT 真实提交得到 `category=input` 的本地失败。
- 下载失败：`test_generation_errors.py` 的 submit/poll/download/cancel 阶段测试；`test_generation_recovery.py` 覆盖下载中断恢复且不重复提交。
- 重开：见第 3 条。
- TTS/音色/Agent 回归：`test_agent_tools_voices.py`、`test_voice_library.py` 等通过。

### 交付任务

- 用户旅程与画布走查：✅ `docs/development/seed-audio-1-5-canvas.md`。
- 方舟适配器：✅ 实测与单测覆盖文本/参考/翻配/分轨/成片、SRT、音色方案、结果解析。
- 项目工作流：✅ 语言记录在结果与版本上、SRT 附件可审阅、重开与独立重试保留 provenance。
- 画布与 Agent：✅ 画布控件、结果卡、版本/附件面板；Agent 提交、产物定位与时间线放置。
- 端到端：✅ 主要验收链路已在真实模型与浏览器中走通；注册音色复用待账户侧解决。

## 四、重开 provenance 复现

```bash
cd /tmp/od-seed
PYTHONPATH=packages/core/src:apps/api/src \
/home/ubuntu/projects/OpenDirector/.venv/bin/python - <<'EOF'
from pathlib import Path
from opendirector.wiring import configure_runtime
configure_runtime()
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.application.creation_history import CreationHistory

projects = CreationProjects(LocalProjects(Path('/tmp/od-seed')))
pid = '03052168-c90e-4bd7-a714-a95e2ab961ea'
snap, facts, _ = projects.snapshot_with_history_facts(pid)
listing = CreationHistory(projects).node_versions(pid, 'eeeeeeee-1111-4222-8333-444444444446')
print('jobs', len(snap.jobs), 'results', len(snap.results), 'assets', len(snap.assets))
print('versions', [(v['role'], v.get('track'), v.get('targetLanguage')) for v in listing['versions']])
print('artifacts', [(v['role'], v.get('variant')) for v in listing['artifacts']])
for a in snap.assets:
    if a.provenance and a.provenance.jobId:
        print(a.kind, a.name[:40], '->', a.provenance.jobId)
EOF
```

输出确认：4 个版本、4 个附件，6 个生成资产指向同一英文翻配 job。

## 五、测试与检查

在最终代码 `67d99a27` 上运行（该提交之后的提交只改文档与忽略规则）：

- `pytest tests/test_result_artifacts.py tests/test_generation_errors.py -q` → 46 passed
- `pytest tests/test_seed_audio.py tests/test_agent_seed_audio.py tests/test_creation_assets.py tests/test_creation_canvas_service.py tests/test_creation_generation_service.py tests/test_creation_history_service.py tests/test_creation_node_versions.py tests/test_result_artifacts.py tests/test_generation_errors.py tests/test_generation_recovery.py -q` → 279 passed
- `npm test` → 1125 pass, 0 fail
- `npm run build`、`npm run check:i18n`（3917 keys, 0 problems）、`scripts/generate_contracts.py --check`、`lint-imports` → 通过
- 完整 CPU 套件、浏览器 journey 与 wheel 安装由 Release checks 在 PR tip 上运行。

## 六、证据索引

| 路径 | 内容 |
| --- | --- |
| `receipts/video_prompt1/`、`media/prompt1-primary.mp4` | Prompt 1 + 视频 + outputVideo：19.767s 成片、尾段 −66.1 dB、画面 SSIM 1.000、复合轨 |
| `receipts/dubbing_translation/`、`media/dubbing-translation-*` | 中→英翻配：成片、复合轨、中/英 SRT+JSONL、请求体 |
| `receipts/dubbing_ja/`、`receipts/dubbing_ko/` | 同源日/韩翻配及字幕 |
| `receipts/srt_dubbing/` | 审定 SRT 翻配；`audited-input.srt` 与返回 `subtitle-target_srt.srt` 逐条一致 |
| `receipts/srt_out_of_range/` | 本地 input 拒绝，未发请求 |
| `receipts/text2audio_mp3/`、`receipts/text2audio_wav/` | 文生音频 |
| `receipts/image_ref/`、`audio_ref/`、`video_ref/`、`video_audio_ref/` | 各类参考生音频 |
| `receipts/separation_real/`、`media/separation/`、`receipts/voice_preset/` | 分轨与复合轨、预置音色 |
| `measurements.json` | 媒体 probe、SHA-256、尾段音量、SSIM、字幕时间、审定 SRT 对比 |
| `reopen.json` | 新实例重开工程后的 job/result/asset 计数与 provenance |
| `2-version-list.png`、`3-artifacts.png` | 中文版本历史、附件字幕展开 |
| `ui-18-dialog-en.png`、`ui-18-history-en.png` | 英文版本历史与 Side artifacts |
| `1-node-video.png`、`result-adopted.png` | 节点播放视频、英文翻配结果 |
| `demo.gif` | 从播放成片到打开版本/附件面板的画布走查 |
