const task = await useTaskSpace("crypto-desk-check");
const page = task.page("p1");
await page.click('@20');
await page.waitForFunction(() => document.body.innerText.includes('cards created or matched'), undefined, {timeout:10000});
await page.click('text="AI Crypto Trade Desk"');
await page.waitForFunction(() => document.body.innerText.includes('BTC-USDT'), undefined, {timeout:10000});
console.log(await page.snapshot({scope:"full_page"}));
