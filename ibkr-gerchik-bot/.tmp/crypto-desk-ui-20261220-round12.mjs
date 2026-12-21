const task = await useTaskSpace("crypto-desk-check");
const page = task.page("p1");
await page.click('@56');
await page.click('text="AI Crypto Trade Desk"');
console.log(await page.snapshot({scope:"full_page"}));
