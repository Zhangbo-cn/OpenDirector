# Storage-read transition: before/after

Tested head: `f3982c56ca8aec342881fdd7055a2cc1c40e7c78`
Tested base: `93bd25b08a53633c08a9d904b1043e8cf6c2de65` (current `origin/main`)
Environment: local dev server (`vite`), generic `en-US` UI, demo object-storage service.

## Method

- The demo service uses a **fake key** (`FAKE-DEMO-KEY-not-a-real-credential`) and a
  demonstration bucket. No real credential is shown or committed, and no provider
  request is made by opening the form. The real service configuration was restored
  after capture.
- Playwright held `GET /api/model-services/{id}/storage` for 4 s before forwarding it
  so the transition is visible. The browser then opened
  **Settings → Model connections → Audio → Manage** on the saved service.
- "Before" uses the parent revision `66070b57` of `src/canvas/ModelServiceForm.tsx`
  restored temporarily on the dev server; "after" uses the reviewed head `f3982c56`.

## Before: a late read discards typed input

| Step | Artifact |
| --- | --- |
| Type into Bucket while the read is still held (fieldset editable) | `storage-read-before-typed-during-load.png` |
| The late response replaces `typed-bucket` with the stored value | `storage-read-before-input-overwritten.png` |
| Full transition | `storage-read-before.gif` / `storage-read-before.mp4` |

Receipt assertions (`storage-read-before-receipt.json`):

- `editableWhileLoading: true` — Bucket accepted `typed-bucket` while the read was pending.
- `inputDiscardedWhenReadResolves: true` — after the response, Bucket is
  `opendirector-demo-bucket`; the typed value is gone.

## After: disabled while pending, prefilled and editable when resolved

| Step | Artifact |
| --- | --- |
| Fieldset `disabled` + `aria-busy=true` while the GET is held | `storage-read-after-loading-disabled.png` |
| 18 typed characters rejected; all four values remain empty | `storage-read-after-typing-rejected.png` |
| Read resolved: Bucket/Region prefilled, fieldset enabled | `storage-read-after-loaded-prefilled.png` |
| Editing the Bucket after load is accepted | `storage-read-after-edited.png` |
| Full transition | `storage-read-after.gif` / `storage-read-after.mp4` |

Receipt assertions (`storage-read-after-receipt.json`):

- `busyWhileLoading: true`
- `disabledWhileLoading: true` — the fieldset property is `true` and every input matches `:disabled`.
- `typingRejectedWhileLoading: true` — `Bucket` stays empty after typing 18 characters.
- `enabledAfterLoad: true`
- `prefilledAfterLoad: true` — `opendirector-demo-bucket` / `cn-beijing`.
- `editableAfterLoad: true` — `demo-bucket-edited` is accepted.

## Scope

This records the form interaction only. The merge behavior itself is pinned by
`tests/modelStorage.test.ts`; no provider call or real credential is involved in
either capture.
