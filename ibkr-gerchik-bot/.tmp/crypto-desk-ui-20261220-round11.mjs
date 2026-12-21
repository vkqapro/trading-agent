const task = await useTaskSpace("crypto-desk-check");
const page = task.page("p1");
console.log(await page.snapshot({scope:"full_page"}));
