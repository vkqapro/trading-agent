const task = await createTaskSpace("crypto-desk-check");
const page = task.page("p1");
await page.goto("http://127.0.0.1:18550/");
console.log(await page.snapshot({scope:"full_page"}));
