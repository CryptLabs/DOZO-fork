// Audit actual rows once the visible registry has loaded. Inject small lists at the HTTP boundary
// so the checks cover populated screens on a fresh, disposable installation.
import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
import {chromium} from "playwright-core";
import {signInFixture} from "./gateway-login.mjs";

// The model arena uses the dedicated fixture with the registered suites and published evidence.
export async function checkFirstRow(name, row) {
  await row.waitFor();
  await row.page().evaluate(() => document.fonts.ready);
  const top = (await row.boundingBox()).y;
  console.log(name, top);
  assert.ok(top >= 0 && top <= 300, name + " first record starts at " + top + " px");
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const {research} = JSON.parse(process.argv[2]);
  const browser = await chromium.launch({channel:"chrome"});
  try {
    const context = await browser.newContext({viewport:{width:1440,height:900}});
    await signInFixture(context, research);
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    const now = Math.floor(Date.now() / 1000);
    const run = {id:"trial-1", name:"Trial", task:"grasp", simulator:"mujoco", method:"controller", model:"",
      started_at:now, updated_at:now, state:"completed", trashed:false, can_trash:true, source:"web", preset:"mujoco"};
    const version = {id:"dataset-1", name:"Grasp", channel:"grasp-telemetry-v1", version:1, created_at:now, sample_count:32,
      run_count:1, splits:{train:24,validation:8}, run_ids:[run.id], digest:"d"};
    const job = {id:"fit-1", title:"Fixture training", state:"unreadable", created_at:now, updated_at:now,
      error:"The training record could not be read.", recipe:"Dynamics", version_id:version.id, kind:"Training", requests:{gpus:0}};
    const checkpoints = ["base","one","two","three","latest"].map((id,i,a) => ({
      id, label:id, kind:"dynamics", recipe:"Dynamics", state:"completed", bytes:null, files:[], metrics:{}, benchmarks:[],
      parent_id:a[i-1] ?? null, base_model:null, card:{revision:1,tags:[],starred:false,trashed:false},
      dataset:null, created_at:now+i, saved_at:now+i,
    }));
    checkpoints.push({...checkpoints[0], id:"broken", state:"unreadable", error:"Unreadable checkpoint fixture"});
    const entry = {id:"probe", name:"Pressure probe", manufacturer:"Fixture", category:"Sensor", revision:"r",
      kind:"sensor", tags:[], description:"Probe", license:"", version:"1", package:null, source:null, devices:[]};
    const patch = (url, add) => page.route(url, async route => {
      const response = await route.fetch();
      const data = await response.json();
      await route.fulfill({response, json:{...data, ...add}});
    });
    await patch("**/api/runs/library?view=history*", {records:[run], page:0, total:1, counts:{runs:1,trash:0}, states:["completed"]});
    await patch("**/api/data/versions", {versions:[version]});
    await patch("**/api/training/jobs*", {jobs:[job]});
    await patch("**/api/training/vla", {runs:[]});
    await patch("**/api/training/checkpoints", {checkpoints});
    await patch("**/api/compute/state?part=jobs", {jobs:[{...job,state:"queued"}]});
    await patch("**/api/hardware/library", {entries:[entry]});
    await patch("**/api/integrations/adapters", {entries:[{...entry, adapter:"cartesian", kind:"algorithm"}]});
    await patch("**/api/studies/catalog", {studies:[{id:"example", source:"release", title:"Fixture study", module:"fixture", phases:[]}]});
    for (const [url, selector] of [
      ["#jobs", ".jobs-table tbody tr:has(.jobs-title)"],
      ["#runs", ".history-table tbody tr:has(.history-run)"],
      ["#data", ".ds-dcard:has(.ds-stretch)"],
      ["?view=runs#training", ".tl-list button.tl-item"],
      ["#checkpoints", ".ev-ck-table tbody tr:has(.ck-name)"],
      ["?view=registry#studies", ".study-registry tr[data-study]"],
      ["?view=queue#compute", ".cp-table tbody tr:has(.cp-job)"],
      ["?view=library#hardware", ".hw-grid .hw-card"],
      ["#integrations", ".int-list .int-row"],
      ["#access", 'table[aria-label="Accounts"] tbody tr:has(td:nth-child(2))'],
    ]) {
      await page.goto("about:blank");
      await page.goto(research + "/workbench/" + url);
      const row = page.locator(selector).first();
      await checkFirstRow(url, row);
      if (url === "?view=runs#training") {
        assert.ok(await row.isDisabled());
        assert.match(await row.innerText(), /could not be read/);
        await page.getByText("Run unavailable", {exact:true}).waitFor();
        assert.equal(await page.getByText("Loading run", {exact:true}).count(), 0);
      }
      if (url === "#checkpoints") {
        assert.equal(await page.getByRole("columnheader", {name:"Stored size"}).count(), 0);
        await page.getByText("Select two or more checkpoints.", {exact:true}).waitFor();
        const broken = page.getByRole("row").filter({hasText:"Unreadable checkpoint fixture"});
        await broken.waitFor();
        assert.equal(await broken.locator("a,button,input").count(), 0);
        await page.getByText("Checkpoint lineage", {exact:true}).click();
        await page.locator(".ev-lineage").waitFor();
        assert.ok(await page.locator("html").evaluate(el => el.scrollWidth <= el.clientWidth));
      }
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}
