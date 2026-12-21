const task = await useTaskSpace("crypto-desk-check");
const page = task.page("p1");
await page.click('@21');
await page.waitForFunction(() => document.body.innerText.includes('BTC-USDT'), undefined, {timeout:10000});
console.log(await page.snapshot({scope:"full_page"}));
