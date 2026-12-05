# Optional object-storage section

Tested head: `52db2ffd61ee9366638861ceed9ed935c1f28b5d`
Environment: local dev server (`vite`), `zh-CN` and `en-US`, Add service dialog.

## Method

- Opened **Settings → Model connections → Audio → Add service** and chose
  **火山方舟 / 内容生成** (`Volcano Ark / Content Generation`).
- Entered a **fake API key** (`FAKE-DEMO-KEY-not-a-real-credential`). Nothing was
  saved and no provider request was made.
- Object storage starts collapsed. The summary states it is optional and names
  the operations that need it; only the API key is visible in the default view.
- Expanding the summary reveals the same four TOS fields as before.

## Receipt assertions

`storage-optional-receipt.json`:

- `collapsed.detailsOpen: false` — the section is closed by default in both locales.
- `collapsed.storageInputsVisible: false` — the four storage inputs are hidden.
- `collapsed.summaryText` — "可选 · 仅视频参考/重配音需要" /
  "Optional · video references and dubbing only".
- `collapsed.apiKeyFilled: true` and `collapsed.saveEnabled: true` — a service
  using text-to-audio only can be saved with the API key alone.
- `expanded.fieldCount: 4` and every input visible after the summary is opened.
- `expanded.note` — the shorter note says all four are filled together or left
  empty, and text-to-audio needs none of them.

## Scope

The screenshots show the form only. They do not save a service or call Ark/TOS.
The delayed storage-read transition is recorded separately in
`storage-read-after.gif`; that capture predates this collapse, but the fieldset
disabled state and the blank-only merge are unchanged.
