const task = await taskSpace("strategy-lab-v164-browser-uat");
const page = task.page("p1");
await page.goto("http://127.0.0.1:8560/");
await page.waitForLoadState();
const health = await page.fetch("/api/health");
const status = await page.fetch("/api/strategy-lab/data/status");
const title = await page.title();
const snapshot = await page.snapshot({ scope: "full_page" });
console.log(JSON.stringify({
  url: await page.url(),
  title,
  health: { ok: health.ok, status: health.status, body: health.body },
  data_status: { ok: status.ok, status: status.status, body: status.body },
  snapshot,
}, null, 2));
await task.finish({ keep: [] });
