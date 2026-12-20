import assert from "node:assert/strict";
import { copyFile, mkdir, writeFile } from "node:fs/promises";
import { chromium } from "/home/ubuntu/projects/OpenDirector/node_modules/playwright-core/index.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5188";
const output = "/tmp/pr561-evidence/c6e10ece";
const videoDir = "/tmp/pr561-video-f13-c6e10ece";
await mkdir(output, { recursive: true });
await mkdir(videoDir, { recursive: true });
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
const health = await fetch(`${base}/api/creation-test-health`, { headers });
assert.ok(health.ok && (await health.json()).isolated, "Requires an isolated creation API");

const projectId = crypto.randomUUID();
const create = await fetch(`${base}/api/creation/projects/${projectId}/commands`, {
  method: "POST",
  headers,
  body: JSON.stringify({
    projectId,
    commandId: crypto.randomUUID(),
    type: "project.create",
    payload: { name: `F13 evidence ${projectId.slice(0, 8)}` },
  }),
});
assert.ok(create.ok, await create.text());

const suffix = projectId.slice(0, 8);
const parentUrl = `http://127.0.0.1:12345/f13-parent/${suffix}`;
const modalUrl = `http://127.0.0.1:12346/f13-modal/${suffix}`;
const parentModel = `f13-parent-chat-${suffix}`;
const modalModel = `f13-modal-chat-${suffix}`;
const rejectedVideoModel = `f13-invalid-video-${suffix}`;
const retriedVideoModel = "MiniMax-H3";
const before = await (await fetch(`${base}/api/model-configs`, { headers })).json();
const beforeIds = new Set(before.map((item) => item.id));
const createdIds = [];
const receipt = {
  candidate: "c6e10ece438890e643c63a6f8ddbab96d1bad786",
  tree: "e466254074cee9b7c89b4e6529d3e43324c8f6cd",
  base: "ce7bfc8cca58189d00a5dd32dcaa8418832e0c9d",
  originMain: "ce7bfc8cca58189d00a5dd32dcaa8418832e0c9d",
  mergeTree: "e466254074cee9b7c89b4e6529d3e43324c8f6cd",
  recordedAt: new Date().toISOString(),
  baseUrl: base,
  discovery: "route mocks on /api/model-configs/discover and discover-many with synthetic model IDs; fixture stores no provider credentials",
  checks: {},
};
const browser = await chromium.launch({
  executablePath: process.env.BROWSER_PATH ?? "/usr/bin/google-chrome",
  args: ["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"],
});
const errors = [];
let videoTempPath = null;
let page;
try {
  page = await browser.newPage({
    locale: "en-US",
    viewport: { width: 1440, height: 1000 },
    recordVideo: { dir: videoDir, size: { width: 1440, height: 1000 } },
  });
  await page.addInitScript(() => {
    try {
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
      localStorage.setItem("opendirector.locale.v1", "en-US");
    } catch {}
  });
  page.setDefaultTimeout(20000);
  page.on("pageerror", (error) => errors.push(error.message));
  const pause = (ms = 900) => page.waitForTimeout(ms);
  const button = (name, scope = page) => scope.getByRole("button", { name, exact: true });

  await page.route("**/api/model-configs/discover", (route) => {
    const { url } = route.request().postDataJSON();
    if (url !== parentUrl) return route.fallback();
    return route.fulfill({ json: { models: [parentModel] } });
  });
  await page.route("**/api/model-configs/discover-many", (route) => {
    const { kinds, url } = route.request().postDataJSON();
    if (url !== modalUrl) return route.fallback();
    return route.fulfill({
      json: {
        results: kinds.map(({ kind, protocol }) => ({
          kind,
          protocol,
          error: null,
          models: kind === "agent"
            ? [modalModel]
            : kind === "video"
              ? (protocol === "bigmodel_video" ? [rejectedVideoModel] : [retriedVideoModel])
              : [],
        })),
      },
    });
  });

  await page.goto(`${base}/ai-tool/ai-canvas/${projectId}?setup=models`);
  const dialog = page.locator("dialog");
  const add = dialog.getByRole("button", { name: "Add service", exact: true });
  const row = dialog.locator(".cw-model-setup-row").filter({ hasText: "Text model" });
  const service = dialog.getByRole("form", { name: "Add service" });
  if (!(await service.count())) {
    await row.or(add).first().waitFor({ state: "visible" });
    if (await row.count()) await row.getByRole("button").first().click();
    await service.or(add).first().waitFor({ state: "visible" });
    if (!(await service.count())) await add.click();
  }
  await service.waitFor();
  await service.getByLabel("Service URL (Base URL)").fill(parentUrl);
  await service.getByRole("checkbox", { name: "No key required" }).check();
  await service.getByRole("button", { name: "Fetch models", exact: true }).click();
  const parentCheckbox = service.getByRole("checkbox", { name: parentModel, exact: true });
  await parentCheckbox.waitFor();
  assert.equal(await parentCheckbox.isChecked(), true);
  await pause(1200);
  await page.screenshot({ path: `${output}/f13-01-parent-address-model.png` });
  await service.getByRole("button", { name: "Configure other modalities too", exact: true }).click();
  const modal = dialog.getByRole("form", { name: "Add a connection" });
  await modal.waitFor();
  await modal.getByLabel("Service URL (Base URL)").fill(modalUrl);
  await modal.getByRole("button", { name: "Fetch models", exact: true }).click();
  const modalAgent = modal.getByRole("checkbox", { name: modalModel, exact: true });
  await modalAgent.waitFor();
  assert.equal(await modalAgent.isChecked(), true);
  await modal.getByRole("checkbox", { name: "Video generation", exact: true }).check();
  const videoRegion = modal.getByRole("region", { name: "Video generation" });
  await videoRegion.getByRole("combobox", { name: "Protocol" })
    .selectOption({ label: "Zhipu BigModel video API (CogVideoX-3)" });
  const rejectedVideo = modal.getByRole("checkbox", { name: rejectedVideoModel, exact: true });
  await rejectedVideo.waitFor();
  if (!(await rejectedVideo.isChecked())) await rejectedVideo.check();
  await pause(1000);
  await page.screenshot({ path: `${output}/f13-02-modal-address-selection.png` });
  await modal.getByRole("button", { name: "Save connection", exact: true }).click();
  await modal.getByText("Saved 1 modality", { exact: true }).waitFor();
  const rejectedText = modal.getByText("Video generation was not saved", { exact: false });
  await rejectedText.waitFor();
  await rejectedText.scrollIntoViewIfNeeded();
  await pause(1200);
  await page.screenshot({ path: `${output}/f13-03-modal-partial-receipt.png` });
  const savedRows = (await (await fetch(`${base}/api/model-configs`, { headers })).json())
    .filter((item) => !beforeIds.has(item.id) && item.url === modalUrl);
  createdIds.push(...savedRows.map((item) => item.id));
  assert.deepEqual(savedRows.map((item) => [item.kind, item.modelId]),
    [["agent", modalModel]]);
  const providerId = savedRows[0].providerId;
  assert.ok(providerId, "the partial receipt saved the modal connection");
  await modal.getByRole("button", { name: "Back to the service form", exact: true }).click();
  const serviceAfter = dialog.getByRole("form", { name: "Add service" });
  await serviceAfter.waitFor();
  await serviceAfter.locator("details.cw-model-connection-details summary").click();
  const autoCheck = serviceAfter.getByRole("checkbox", {
    name: "Automatically check service capabilities",
  });
  const nextAutoCheck = !(await autoCheck.isChecked());
  if (nextAutoCheck) await autoCheck.check();
  else await autoCheck.uncheck();
  await serviceAfter.getByRole("combobox", { name: "Network connection mode" }).selectOption("system");
  await serviceAfter.getByRole("button", { name: "Fetch models", exact: true }).click();
  await serviceAfter.getByRole("checkbox", { name: parentModel, exact: true }).waitFor();
  const proxySelect = serviceAfter.getByRole("combobox", { name: "Network connection mode" });
  if (!(await proxySelect.isVisible())) {
    await serviceAfter.locator("details.cw-model-connection-details summary").click();
  }
  assert.equal(await proxySelect.inputValue(), "system");
  assert.equal(await autoCheck.isChecked(), nextAutoCheck);
  await pause(1200);
  await page.screenshot({ path: `${output}/f13-04-parent-non-identity-edits.png` });
  await serviceAfter.getByRole("button", { name: "Configure other modalities too", exact: true }).click();
  const reopened = dialog.getByRole("form", { name: "Add a connection" });
  await reopened.waitFor();
  await reopened.getByText("Saved 1 modality", { exact: true }).waitFor();
  await reopened.getByText("Video generation was not saved", { exact: false }).waitFor();
  assert.equal(await reopened.getByLabel("Service URL (Base URL)").inputValue(), modalUrl);
  assert.equal(
    await reopened.getByRole("combobox", { name: "Network connection mode" }).inputValue(),
    "system",
  );
  assert.equal(
    await reopened.getByRole("checkbox", { name: "Automatically check service capabilities" }).isChecked(),
    nextAutoCheck,
  );
  assert.equal(
    await reopened.getByRole("checkbox", { name: parentModel, exact: true }).count(),
    0,
  );
  assert.equal(
    await reopened.getByRole("checkbox", { name: modalModel, exact: true }).isChecked(),
    true,
  );
  await pause(1500);
  await page.screenshot({ path: `${output}/f13-05-modal-reopened-retained.png` });
  const reopenedVideo = reopened.getByRole("region", { name: "Video generation" });
  await reopenedVideo.getByRole("combobox", { name: "Protocol" })
    .selectOption({ label: "MiniMax official video V2" });
  const fixedVideo = reopened.getByRole("checkbox", { name: retriedVideoModel, exact: true });
  await fixedVideo.waitFor();
  if (!(await fixedVideo.isChecked())) await fixedVideo.check();
  await pause(900);
  await page.screenshot({ path: `${output}/f13-06-modal-fixed-selection.png` });
  const retryRequest = page.waitForRequest(
    (request) =>
      request.method() === "POST" &&
      request.url().endsWith("/api/model-configs/connections"),
  );
  await reopened.getByRole("button", { name: "Retry failed modalities", exact: true }).click();
  const retryBody = (await retryRequest).postDataJSON();
  assert.equal(retryBody.url, modalUrl);
  assert.equal(retryBody.providerId, providerId);
  assert.deepEqual(retryBody.entries.map((entry) => entry.kind), ["video"]);
  assert.deepEqual(retryBody.entries[0].modelIds, [retriedVideoModel]);
  assert.equal(retryBody.entries.some((entry) => entry.modelIds.includes(parentModel)), false);
  await reopened.waitFor({ state: "hidden" });
  await pause(1200);
  await page.screenshot({ path: `${output}/f13-07-retry-chat-saved.png` });
  await dialog.getByRole("button", { name: "Video", exact: true }).click();
  await dialog.getByRole("article").filter({ hasText: modalUrl })
    .getByText(retriedVideoModel, { exact: true }).first().waitFor();
  await pause(1000);
  await page.screenshot({ path: `${output}/f13-08-retry-video-saved.png` });
  const afterRows = (await (await fetch(`${base}/api/model-configs`, { headers })).json())
    .filter((item) => !beforeIds.has(item.id) && item.url === modalUrl);
  createdIds.push(...afterRows.map((item) => item.id));
  assert.deepEqual(afterRows.map((item) => [item.providerId, item.kind, item.modelId]).sort(),
    [
      [providerId, "agent", modalModel],
      [providerId, "video", retriedVideoModel],
    ]);
  assert.equal(afterRows.some((item) => item.modelId === parentModel), false);
  assert.deepEqual(errors, []);
  receipt.providerId = providerId;
  receipt.checks = {
    parentUrl,
    parentModel,
    modalUrl,
    modalModel,
    rejectedVideoModel,
    retriedVideoModel,
    partialSavedRows: savedRows.map((item) => ({ kind: item.kind, modelId: item.modelId, providerId: item.providerId })),
    reopened: {
      url: modalUrl,
      proxyMode: "system",
      autoCheck: nextAutoCheck,
      parentModelShown: 0,
      modalModelChecked: true,
    },
    retryBody: {
      url: retryBody.url,
      providerId: retryBody.providerId,
      entries: retryBody.entries.map((entry) => ({ kind: entry.kind, modelIds: entry.modelIds })),
      parentModelSubmitted: false,
    },
    finalRows: afterRows.map((item) => ({ providerId: item.providerId, kind: item.kind, modelId: item.modelId })),
  };
  receipt.errors = errors;
  const video = page.video();
  await page.close();
  await browser.close();
  if (video) videoTempPath = await video.path();
} catch (error) {
  try { await browser.close(); } catch {}
  throw error;
} finally {
  if (videoTempPath) {
    const target = `${output}/f13-c6e10ece.webm`;
    await copyFile(videoTempPath, target);
    receipt.video = target;
    await writeFile(`${output}/f13-receipt.json`, JSON.stringify(receipt, null, 2));
  }
}
console.log(JSON.stringify(receipt, null, 2));
