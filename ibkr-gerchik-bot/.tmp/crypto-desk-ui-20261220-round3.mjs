const task = await useTaskSpace("crypto-desk-check");
const page = task.page("p1");
await page.click('loc=role:button[name="Scan ALL UNIVERSE"]');
await page.waitForFunction(() => document.body.innerText.includes('BTC-USDT'), undefined, {timeout:10000});
console.log(await page.snapshot({scope:"full_page"}));
