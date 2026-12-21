const task = await useTaskSpace("crypto-desk-check");
const page = task.page("p1");
await page.reload();
await page.click('text="AI Crypto Trade Desk"');
await page.waitForFunction(() => document.body.innerText.includes('AI REJECTED'), undefined, {timeout:10000});
console.log(await page.snapshot({scope:"full_page"}));
