const { chromium } = require("playwright");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const base = process.env.DEMO2_URL || "http://127.0.0.1:8788";
const evidence = path.resolve(".local/browser");
fs.mkdirSync(evidence, {recursive:true});
(async()=>{
 const options = {headless:true};
 if (!fs.existsSync(chromium.executablePath()) && fs.existsSync("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
   options.executablePath = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
 const browser = await chromium.launch(options);
 const page = await browser.newPage({viewport:{width:1440,height:1000}});
 const errors=[];
 page.on("pageerror", error=>errors.push(error.message));
 try {
  await page.goto(base + "/#sources");
  const initialCatalog=await (await page.request.get(base+"/api/catalog")).json();
  const initialSource=initialCatalog.sync_tables[0].source_id;
  await page.locator(".source-name-link[data-id='"+initialSource+"']").click();
  const editor=page.locator("textarea").first();
  await editor.waitFor();
  assert.match(await editor.inputValue(), /class ProjectsReader\(HttpReader\)/);
  assert.match(await page.title(), /Demo2/);
  await editor.fill((await editor.inputValue()) + "\n# Demo2 browser acceptance\n");
  await page.getByRole("button",{name:"保存草稿",exact:true}).click();
  await page.waitForFunction(()=>document.querySelector("#save-indicator")?.textContent === "草稿已保存");
  await page.getByRole("button",{name:"SDK 编写指南",exact:true}).click();
  await page.locator(".sdk-guide-dialog").waitFor();
  assert.match(await page.locator(".sdk-guide-dialog").innerText(), /HttpReader/);
  await page.screenshot({path:path.join(evidence,"sdk-guide.png"),fullPage:true});
  await page.locator(".sdk-guide-dialog [data-action='close-modal']").last().click();
  await page.locator("[data-action='debug-source']").click();
  await page.locator("#debug-parameter-0").waitFor();
  await page.locator("#debug-parameter-0").fill("demo-token");
  await page.locator("[data-action='submit-debug-parameters']").click();
  await page.locator(".source-debug-panel .status.success").waitFor({timeout:20000});
  assert.match(await page.locator(".source-debug-heading").innerText(), /12 条/);
  await page.screenshot({path:path.join(evidence,"demo2-http-reader.png"),fullPage:true});
  await page.getByRole("button",{name:"发布",exact:true}).click();
  await page.waitForFunction(()=>document.querySelector(".source-publication-badge")?.textContent === "已发布");
  await page.goto(base+"/#preparation");
  await page.locator("[data-action='run-table']").first().waitFor();
  const catalog=await (await page.request.get(base+"/api/catalog")).json();
  const task=catalog.sync_tables.find(t=>t.source_table==="tasks");
  assert.ok(task);
  await page.locator("[data-action='run-table']").first().click();
  let data, detail;
  for(let i=0;i<100;i++){
   detail=await (await page.request.get(base+"/api/sync-tables/"+task.id)).json();
   if(detail.latest_run?.status==="succeeded") break;
   if(detail.latest_run?.status==="failed") throw new Error(detail.latest_run.error);
   await new Promise(resolve=>setTimeout(resolve,150));
  }
  data=await (await page.request.get(base+"/api/sync-tables/"+task.id+"/data")).json();
  assert.equal(data.count,9);
  assert.ok(detail.state);
  await page.reload();
  await page.locator("[data-action='run-table']").first().waitFor();
  await page.screenshot({path:path.join(evidence,"demo2-sqlite-sync.png"),fullPage:true});
  assert.deepEqual(errors,[]);
  const report={status:"passed",title:await page.title(),debug_records:12,sqlite_tasks:data.count,page_errors:errors,evidence};
  fs.writeFileSync(path.join(evidence,"report.json"),JSON.stringify(report,null,2));
  console.log(JSON.stringify(report));
 } catch(error) {
  await page.screenshot({path:path.join(evidence,"failure.png"),fullPage:true});
  console.error(error.stack);
  process.exitCode=1;
 } finally { await browser.close(); }
})();
