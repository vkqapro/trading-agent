const task = await useTaskSpace("crypto-desk-check");
const page = task.page("p1");
const receipt = await page.click('@104');
if (receipt.dialog) await page.acceptDialog();
console.log(await page.snapshot({scope:"full_page"}));
