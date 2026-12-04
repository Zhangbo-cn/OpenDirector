# Seed Audio 1.5 receipts

These receipts were produced on 2026-12-05 by `generation.submit` through the
business service (`CreationProjects` → `LocalProjects`), with provider
`doubao-seed-audio-1-5-261128` on `https://ark.cn-beijing.volces.com/api/v3`.
The source picture is [`media/source-classroom.mp4`](../media/source-classroom.mp4)
(19.776 s, SHA-256 `5c3a222b…`).

Every `receipt.json` records the accepted parameters, the request body, the
business result and the probed output media. Presigned object-storage URLs and
Ark file IDs were replaced with `[redacted]` / `<redacted>`; no credential,
Authorization header or signing key is present in this directory.

| Scenario | What it shows |
| --- | --- |
| [video_prompt1](video_prompt1/receipt.json) | Prompt 1 (2475 characters) + video + `outputVideo` → playable MP4 and composite track. Published outputs: [`prompt1-primary.mp4`](../media/prompt1-primary.mp4), [`prompt1-composite.mp3`](../media/prompt1-composite.mp3). |
| [dubbing_translation](dubbing_translation/receipt.json) | zh→en dubbing: video, composite track, target/source SRT and JSONL. Published outputs: [`dubbing-translation-primary.mp4`](../media/dubbing-translation-primary.mp4), [`dubbing-translation-composite.wav`](../media/dubbing-translation-composite.wav); subtitles next to the receipt. |
| [dubbing_ja](dubbing_ja/receipt.json), [dubbing_ko](dubbing_ko/receipt.json) | Same source, target `ja` / `ko`, six target cues each. |
| [srt_dubbing](srt_dubbing/receipt.json) | Audited SRT dubbing; compare [`audited-input.srt`](srt_dubbing/audited-input.srt) with [`subtitle-target_srt.srt`](srt_dubbing/subtitle-target_srt.srt). |
| [srt_out_of_range](srt_out_of_range/receipt.json) | Refused locally as `category=input`; no provider request. |
| [separation_real](separation_real/receipt.json) | `speaker` / `sfx` / `bgm` stems plus the local `composite` track. Published audio: [`media/separation/`](../media/separation/). |
| [text2audio_mp3](text2audio_mp3/receipt.json), [text2audio_wav](text2audio_wav/receipt.json) | Text-to-audio in both formats. |
| [image_ref](image_ref/receipt.json), [audio_ref](audio_ref/receipt.json), [video_ref](video_ref/receipt.json), [video_audio_ref](video_audio_ref/receipt.json) | Reference inputs. |
| [voice_preset](voice_preset/receipt.json), [voice_presets](voice_presets/receipt.json) | One live preset request and all six measured presets (HTTP 200, one audio each). |
| [voice_registered](voice_registered/receipt.json) | Expected failure: the stored `file-v-…` voice answers 404 because this account cannot create an Ark project, so registered-voice use is not verified live. |

Derived measurements (probe, SHA-256, tail volume, SSIM, subtitle timing) are in
[`measurements.json`](../measurements.json); the reopened-project facts are in
[`reopen.json`](../reopen.json); the full acceptance report is
[`acceptance-report.md`](../acceptance-report.md).

The published media are selected raw provider outputs for the headline claims;
the remaining scenarios keep their receipt and subtitles to avoid storing every
large file. No media was edited or re-encoded for this directory.
