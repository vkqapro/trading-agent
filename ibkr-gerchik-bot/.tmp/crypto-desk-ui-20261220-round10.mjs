const task = await useTaskSpace("crypto-desk-check");
const page = task.page("p1");
await page.goto("http://127.0.0.1:8550/");
await page.click('text="AI Crypto Trade Desk"');
console.log(await page.snapshot({scope:"full_page"}));
