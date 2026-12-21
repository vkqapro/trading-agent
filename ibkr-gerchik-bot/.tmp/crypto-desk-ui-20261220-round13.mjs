const task = await useTaskSpace("crypto-desk-check");
const page = task.page("p1");
await page.click('text="Screener Crypto"');
console.log(await page.snapshot({scope:"full_page"}));
