import assert from "node:assert/strict";
import { launchBrowser } from "/home/ubuntu/projects/OpenDirector/.claude/worktrees/pr-561/tests/browser/engine.mjs";
const base = "http://127.0.0.1:5184";
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
const projectId = crypto.randomUUID();
const r = await fetch(`${base}/api/creation/projects/${projectId}/commands`, {
  method: "POST", headers,
  body: JSON.stringify({ projectId, commandId: crypto.randomUUID(), type: "project.create", payload: { name: "wizard probe" } }),
});
assert.ok(r.ok, await r.text());
const models = Array.from({ length: 40 }, (_, i) => `wizard-model-${String(i + 1).padStart(2, "0")}`);
const browser = await launchBrowser();
try {
  const page = await browser.newPage({ locale: "zh-CN", viewport: { width: 1440, height: 1000 } });
  page.setDefaultTimeout(15000);
  await page.addInitScript(() => localStorage.setItem("opendirector.locale.v1", "zh-CN"));
  await page.route("**/api/model-configs/discover", (route) => route.fulfill({ json: { models } }));
  await page.goto(`${base}/ai-tool/ai-canvas/${projectId}`);
  const dialog = page.locator("dialog.cw-welcome");
  const button = (name) => dialog.getByRole("button", { name, exact: true });
  await button("开始设置").click();
  await button("配置语言模型").click();
  await button("添加语言模型").click();
  await page.getByRole("combobox", { name: "提供商", exact: true }).click();
  await page.getByRole("option", { name: "智谱 BigModel", exact: true }).click();
  await page.getByLabel("API Key", { exact: true }).fill("fixture-key");
  await button("获取模型").click();
  await dialog.getByText("40 个模型", { exact: true }).waitFor();
  const picker = dialog.locator(".cw-model-picker");
  const metrics = await picker.locator(".cw-model-options").evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      overflowY: style.overflowY,
      maxHeight: style.maxHeight,
      clientHeight: element.clientHeight,
      scrollHeight: element.scrollHeight,
    };
  });
  console.log(JSON.stringify({ wizardWindow: metrics }));
  assert.match(metrics.overflowY, /auto|scroll/, "the wizard model list has its own vertical scroll");
} finally {
  await browser.close();
}
