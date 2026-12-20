import assert from "node:assert/strict";
import { copyFile, mkdir, writeFile } from "node:fs/promises";
import { chromium } from "/home/ubuntu/projects/OpenDirector/node_modules/playwright-core/index.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5185";
const output = "/tmp/pr561-evidence/c6e10ece";
const videoDir = "/tmp/pr561-video-c6e10ece";
await mkdir(output, { recursive: true });
await mkdir(videoDir, { recursive: true });
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
const health = await fetch(`${base}/api/creation-test-health`, { headers });
assert.ok(health.ok && (await health.json()).isolated, "Requires an isolated creation API");

async function createProject(name) {
  const projectId = crypto.randomUUID();
  const response = await fetch(`${base}/api/creation/projects/${projectId}/commands`, {
    method: "POST",
    headers,
    body: JSON.stringify({
      projectId, commandId: crypto.randomUUID(), type: "project.create", payload: { name },
    }),
  });
  assert.ok(response.ok, await response.text());
  return projectId;
}

const receipt = {
  candidate: "c6e10ece438890e643c63a6f8ddbab96d1bad786",
  tree: "e466254074cee9b7c89b4e6529d3e43324c8f6cd",
  base: "ce7bfc8cca58189d00a5dd32dcaa8418832e0c9d",
  originMain: "ce7bfc8cca58189d00a5dd32dcaa8418832e0c9d",
  mergeTree: "e466254074cee9b7c89b4e6529d3e43324c8f6cd",
  recordedAt: new Date().toISOString(),
  baseUrl: base,
  discovery: "route mock on /api/model-configs/discover with synthetic IDs; fixture stores no provider credentials",
  checks: {},
};
const browser = await chromium.launch({
  executablePath: process.env.BROWSER_PATH ?? "/usr/bin/google-chrome",
  args: ["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"],
});
const errors = [];
let videoTempPath = null;
try {
  const englishModels = ["wizard-en-01", "wizard-en-02"];
  const englishProject = await createProject(`Primary model evidence en ${crypto.randomUUID().slice(0, 8)}`);
  const english = await browser.newPage({ locale: "en-US", viewport: { width: 1440, height: 1000 } });
  try {
    await english.addInitScript(() => {
      try { localStorage.setItem("opendirector.locale.v1", "en-US"); } catch {}
    });
    english.setDefaultTimeout(20000);
    english.on("pageerror", (error) => errors.push(error.message));
    await english.route("**/api/model-configs/discover", (route) =>
      route.fulfill({ json: { models: englishModels } }));
    const button = (name, scope = english) => scope.getByRole("button", { name, exact: true });
    await english.goto(`${base}/ai-tool/ai-canvas/${englishProject}`);
    const dialog = english.locator("dialog.cw-welcome");
    await button("Get started", dialog).click();
    await button("Set up a language model", dialog).click();
    await button("Add a language model", dialog).click();
    await english.getByRole("combobox", { name: "Provider", exact: true }).click();
    await english.getByRole("option", { name: "Zhipu BigModel", exact: true }).click();
    await english.getByLabel("API Key", { exact: true }).fill("fixture-key");
    await button("Fetch models", dialog).click();
    const picker = dialog.locator(".cw-model-picker");
    await picker.getByRole("radio", { name: "Use wizard-en-02 as the current model", exact: true }).waitFor();
    await picker.getByRole("radio", { name: "Use wizard-en-02 as the current model", exact: true }).check();
    await dialog.locator(".cw-model-save-status").getByText(
      "Will enable 2 models; continue with wizard-en-02", { exact: true }).waitFor();
    await english.screenshot({ path: `${output}/en-US-wizard-current.png` });
    receipt.checks.english = {
      current: "wizard-en-02",
      footer: await dialog.locator(".cw-model-save-status").innerText(),
      radioCount: await picker.getByRole("radio").count(),
    };
  } finally {
    await english.close();
  }

  const models = Array.from({ length: 30 }, (_, index) => `qwen-model-${String(index + 1).padStart(2, "0")}`);
  const wizardProject = await createProject(`Primary model evidence ${crypto.randomUUID().slice(0, 8)}`);
  const page = await browser.newPage({
    locale: "zh-CN",
    viewport: { width: 1440, height: 1000 },
    recordVideo: { dir: videoDir, size: { width: 1440, height: 1000 } },
  });
  await page.addInitScript(() => {
    try { localStorage.setItem("opendirector.locale.v1", "zh-CN"); } catch {}
  });
  page.setDefaultTimeout(20000);
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/api/model-configs/discover", (route) => route.fulfill({ json: { models } }));
  const pause = (ms = 900) => page.waitForTimeout(ms);
  const button = (name, scope = page) => scope.getByRole("button", { name, exact: true });

  await page.goto(`${base}/ai-tool/ai-canvas/${wizardProject}`);
  const dialog = page.locator("dialog.cw-welcome");
  await button("开始设置", dialog).click();
  await button("配置语言模型", dialog).click();
  await button("添加语言模型", dialog).click();
  await page.getByRole("combobox", { name: "提供商", exact: true }).click();
  await page.getByRole("option", { name: "智谱 BigModel", exact: true }).click();
  await page.getByLabel("API Key", { exact: true }).fill("fixture-key");
  await button("获取模型", dialog).click();
  await dialog.getByText("30 个模型", { exact: true }).waitFor();
  const picker = dialog.locator(".cw-model-picker");
  const list = picker.locator(".cw-model-options");
  await pause(1200);
  const listWindow = await list.evaluate((element) => ({
    overflowY: getComputedStyle(element).overflowY,
    maxHeight: getComputedStyle(element).maxHeight,
    clientHeight: element.clientHeight,
    scrollHeight: element.scrollHeight,
  }));
  await list.hover();
  await page.mouse.wheel(0, 260);
  await pause(700);
  const selectedModel = "qwen-model-12";
  const radio = picker.getByRole("radio", { name: `将 ${selectedModel} 设为当前模型`, exact: true });
  await radio.scrollIntoViewIfNeeded();
  await pause(400);
  await radio.check();
  await pause(700);
  const footerText = await dialog.locator(".cw-model-save-status").innerText();
  assert.equal(footerText, `将启用 30 个模型，保存后使用 ${selectedModel} 继续`);
  const zhRadioCount = await picker.getByRole("radio").count();
  await dialog.locator(".cw-model-editor-scroll").evaluate((element) => {
    const target = element.querySelector(".cw-model-options");
    target?.scrollIntoView({ block: "nearest" });
  });
  await pause(600);
  await page.screenshot({ path: `${output}/zh-CN-wizard-current.png` });
  await dialog.evaluate((element) => { element.scrollTop = element.scrollHeight; });
  await pause(500);
  const footerVisible = await dialog.locator(".cw-model-save-status").isVisible();
  assert.equal(footerVisible, true, "the save footer is visible after scrolling the wizard dialog");
  await page.screenshot({ path: `${output}/zh-CN-wizard-footer.png` });
  await dialog.evaluate((element) => { element.scrollTop = 0; });
  await pause(300);
  const saveResponse = page.waitForResponse((response) =>
    response.url().endsWith("/api/model-configs/batch") && response.request().method() === "POST");
  await button("保存并继续", dialog).click();
  const receiptResponse = await saveResponse;
  assert.ok(receiptResponse.ok(), await receiptResponse.text());
  const saved = await receiptResponse.json();
  const chosen = saved.find((item) => item.modelId === selectedModel);
  assert.ok(chosen, "the chosen current model is saved");
  const harnessHeading = dialog.getByRole("heading", { name: "选择已有 Harness", exact: true });
  await harnessHeading.waitFor();
  await pause(1800);
  await page.screenshot({ path: `${output}/zh-CN-wizard-harness.png` });
  const harnessHeadingText = await harnessHeading.innerText();
  const continueStep = dialog.getByRole("button", { name: "继续", exact: true });
  await continueStep.waitFor();
  await pause(700);
  await continueStep.click();
  const modeSelected = dialog.locator(".cw-welcome-mode-connected");
  await modeSelected.getByText(`已选助手：${selectedModel}`, { exact: true }).waitFor();
  await pause(1500);
  await page.screenshot({ path: `${output}/zh-CN-wizard-mode-selected.png` });
  const modeSelectedText = await modeSelected.innerText();
  await page.reload();
  const reloadedDialog = page.locator("dialog.cw-welcome");
  await reloadedDialog.waitFor();
  await button("开始设置", reloadedDialog).click();
  await button("配置语言模型", reloadedDialog).click();
  const reloadedOption = reloadedDialog.locator(".cw-welcome-option")
    .filter({ hasText: selectedModel });
  await reloadedOption.first().waitFor();
  const reloadedOptionCount = await reloadedOption.count();
  assert.equal(reloadedOptionCount, 1, "the chosen model is listed once after reload");
  const reloadedOptionText = await reloadedOption.first().innerText();
  await reloadedOption.first().scrollIntoViewIfNeeded();
  await pause(1000);
  await page.screenshot({ path: `${output}/zh-CN-wizard-reloaded-models.png` });
  const assistant = await (await fetch(`${base}/api/creation/projects/${wizardProject}/assistant`, { headers })).json();
  const assistantSelected = assistant.modelSelections?.agent === chosen.id;
  assert.equal(assistantSelected, true, "the chosen current model is connected before harness setup");
  assert.deepEqual(errors, []);
  receipt.checks.zh = {
    selectedModel,
    savedCount: saved.length,
    radioCount: zhRadioCount,
    listWindow,
    footerText,
    harnessHeading: harnessHeadingText,
    modeSelectedText,
    reloadedOptionCount,
    reloadedOptionText,
    assistantSelected,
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
    const target = `${output}/primary-c6e10ece.webm`;
    await copyFile(videoTempPath, target);
    receipt.video = target;
    await writeFile(`${output}/primary-receipt.json`, JSON.stringify(receipt, null, 2));
  }
}
console.log(JSON.stringify(receipt, null, 2));
