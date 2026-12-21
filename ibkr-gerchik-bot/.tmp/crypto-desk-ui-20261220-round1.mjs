const name = "crypto-desk-check";
const entry = (await listTaskSpaces()).find(s => s.name === name);
const task = !entry ? await createTaskSpace(name) : entry.ownership === "user" ? await claimTaskSpace(name) : await useTaskSpace(name);
console.log(await task.tabs());
const tabs = await task.tabs();
const page = tabs.length ? task.page(tabs[0].label) : await task.newPage();
await page.goto("http://127.0.0.1:18550/");
console.log(await page.snapshot({scope:"full_page"}));
