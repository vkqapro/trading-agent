const task = await useTaskSpace("crypto-desk-check");
const page = task.page("p1");
const receipt = await page.click('@41');
if (receipt.dialog) await page.acceptDialog();
await page.waitForFunction(() => document.body.innerText.includes('HUMAN REVIEW REQUIRED'), undefined, {timeout:15000});
console.log(await page.snapshot({scope:"full_page"}));
