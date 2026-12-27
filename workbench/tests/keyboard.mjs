// The four Spatial checks use an empty workbench. The other interaction checks run in
// the fixtures that supply the model, camera, telemetry, queue or notification records.
import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
import {chromium} from "playwright-core";
import {modelPixels} from "./model-pixels.mjs";
import {signInFixture} from "./gateway-login.mjs";

async function openAndClose(trigger, panel, tabCount = 0) {
  const page = trigger.page();
  await trigger.focus();
  await trigger.press("Enter");
  await panel.waitFor();
  const inside = () => panel.evaluate(node => node.contains(document.activeElement));
  await page.waitForFunction(el => el.contains(document.activeElement), await panel.elementHandle());
  for (let i = 0; i < tabCount; i++) {
    await page.keyboard.press("Tab");
    assert.ok(await inside(), "Focus stays inside the dialog on Tab " + (i + 1));
  }
  if (tabCount) {
    // A connection notice can be portaled into the dialog by another React tree.
    // Reproduce its last Tab stop without depending on a transient network outage.
    const notice = await panel.evaluateHandle(dialog => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = "Dismiss connection notice";
      dialog.append(button);
      // The notification belongs to a separate tree, so the native modal must
      // wrap focus before React processes the bubbling event at its root.
      dialog.addEventListener("keydown", event => {
        button.dataset.wrapped = String(event.defaultPrevented);
      }, {once:true});
      button.focus();
      return button;
    });
    try {
      assert.ok(await notice.evaluate(node => node === document.activeElement));
      await page.keyboard.press("Tab");
      assert.equal(await notice.evaluate(node => node.dataset.wrapped), "true");
      assert.ok(await inside(), "Tab from a portaled notice stays within the dialog");
    } finally {
      await notice.evaluate(node => node.remove());
      await notice.dispose();
    }
  }
  await page.keyboard.press("Escape");
  await panel.waitFor({state:"hidden"});
  assert.ok(await trigger.evaluate(node => node === document.activeElement), "Escape returns focus to the trigger");
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const {research} = JSON.parse(process.argv[2]);
  const browser = await chromium.launch({channel:"chrome", args:["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]});
  try {
    const context = await browser.newContext({viewport:{width:1440,height:900}});
    await signInFixture(context, research);
    const page = await context.newPage();
    await page.goto(research + "/workbench/#spatial");
    await page.locator(".flight-deck").waitFor();
    await page.keyboard.press("Shift+?");
    const help = page.getByRole("dialog", {name:"Keyboard shortcuts"});
    await help.waitFor();
    await page.waitForFunction(dialog => document.activeElement === dialog, await help.elementHandle());
    await page.keyboard.press("Tab");
    assert.ok(await help.getByRole("button", {name:"Close"}).evaluate(el => document.activeElement === el));
    await page.keyboard.press("Escape");
    await help.waitFor({state:"hidden"});
    await openAndClose(page.getByRole("button", {name:/^Hardware status/}), page.getByRole("region", {name:"Hardware status"}));
    await openAndClose(page.getByRole("button", {name:"Panels", exact:true}), page.locator("#panels"));
    const expand = page.getByRole("button", {name:"Expand Camera feed"});
    await openAndClose(expand, page.getByRole("dialog", {name:"Camera feed"}), 10);
    const title = page.locator(".panel-title").filter({has:expand});
    const window = page.locator(".panel").filter({has:title});
    await title.focus();
    const original = await window.boundingBox();
    await title.press("ArrowDown");
    await page.waitForFunction(([el, y]) => Math.abs(el.getBoundingClientRect().y - y) < 0.5, [await window.elementHandle(), original.y + 16]);
    await title.press("Shift+ArrowDown");
    await page.waitForFunction(([el, h]) => el.getBoundingClientRect().height > h, [await window.elementHandle(), original.height]);
  } finally {
    await browser.close();
  }
}

export async function modifiedNotification(link) {
  const page = link.page();
  const before = page.url();
  const existing = new Set(page.context().pages());
  // Check the browser still receives the modified activation. Chromium may open a
  // background tab without reporting a popup to the originating page.
  await link.evaluate(link => window.addEventListener("click", event => {
    link.dataset.activation = event.defaultPrevented ? "blocked" : "native";
  }, {once:true}));
  await link.click({modifiers:["ControlOrMeta"]});
  assert.equal(await link.getAttribute("data-activation"), "native");
  for (const tab of page.context().pages()) if (!existing.has(tab)) await tab.close();
  assert.equal(page.url(), before, "Modified clicks leave the current tab unchanged");
}

export async function previewKeys(canvas) {
  await canvas.focus();
  const startView = await modelPixels(canvas);
  await canvas.press("ArrowRight");
  assert.ok(!startView.equals(await modelPixels(canvas)), "Rotate by keyboard");
  await canvas.press("Home");
  await canvas.press("-");
  assert.ok(!startView.equals(await modelPixels(canvas)), "Zoom by keyboard");
  await canvas.press("Home");
  assert.ok(startView.equals(await modelPixels(canvas)), "Restore the fit");
}

export async function chartKeys(page, region) {
  const tableButton = region.getByRole("button", {name:"Show data table"});
  await tableButton.press("Enter");
  const chartData = page.getByRole("dialog", {name:"Chart data"});
  assert.equal(await chartData.locator("tbody tr").count(), 2);
  await chartData.getByRole("columnheader", {name:"GPU (%)"}).waitFor();
  await page.keyboard.press("Escape");
  await chartData.waitFor({state:"hidden"});
  assert.ok(await tableButton.evaluate(node => node === document.activeElement));
}

export async function queueKeys(jobRows, selectedJob) {
  const waitingButton = jobRows.filter({hasText:"Waiting fixture"}).getByRole("cell").first().getByRole("button",{name:"Waiting fixture",exact:true});
  await waitingButton.focus();
  await waitingButton.press("Enter");
  assert.equal(await waitingButton.getAttribute("aria-pressed"), "true");
  assert.equal(await selectedJob.innerText(), "Waiting fixture");
}

export async function depthKeys(page) {
  await page.getByLabel("Pixel X", {exact:true}).fill("0");
  await page.getByLabel("Pixel Y", {exact:true}).fill("0");
  await page.locator(".inspection output").filter({hasText:"Pixel (0, 0) · 0.001 m"}).waitFor();
}
