// Launched by gateway_performance.py with a temporary account and a loopback-only certificate.
import assert from "node:assert/strict";
import { chromium } from "playwright-core";
import { setTimeout as delay } from "node:timers/promises";

let input = "";
for await (const chunk of process.stdin) input += chunk;
const {origin, token, trust, concurrent} = JSON.parse(input);
assert.equal(new URL(origin).hostname, "127.0.0.1");
const options = {channel: "chrome", args: [
  "--ignore-certificate-errors-spki-list=" + trust, "--disable-background-timer-throttling",
  "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows",
]};
const viewport = {width:1440, height:900};
const url = origin + "/workbench/";
async function visit(context) {
  await context.addCookies([{url: origin, name: "dozo_session", value: token}]);
  const page = context.pages()[0] ?? await context.newPage();
  const requests = [], errors = [];
  page.on("request", request => requests.push(new URL(request.url()).pathname));
  page.on("pageerror", error => errors.push(error.name));
  page.on("response", response => {
    if (response.status() >= 400) errors.push([new URL(response.url()).pathname, response.status()]);
  });
  return {context, page, requests, errors};
}

async function measure(browser) {
  console.log("Chrome", browser.version());
  for (let trial = 1; trial <= 3; trial++) {
    const {context, page, requests, errors} = await visit(await browser.newContext({viewport}));
    for (const action of ["cold", "reload"]) {
      requests.length = 0;
      const start = performance.now();
      if (action === "cold") await page.goto(url, {waitUntil:"commit"});
      else await page.reload({waitUntil:"commit"});
      await page.getByRole("heading", {name:"Home", exact:true}).waitFor();
      console.log(JSON.stringify({trial, action, ms: Math.round(performance.now() - start), requests:requests.length}));
      assert.deepEqual(errors, []);
      if (action === "cold") await delay(5500);
    }
    await context.close();
  }
  await Promise.all(["", "benchmarks", "studies", "simulation"].map(async hash => {
    const {context, page, requests, errors} = await visit(await browser.newContext({viewport}));
    await page.goto(url + "#" + hash, {waitUntil:"commit"});
    const heading = page.locator("main h1").first();
    await heading.waitFor();
    const title = await heading.innerText();
    await delay(8000);
    requests.length = 0;
    await delay(30000);
    const firstHalf = requests.length;
    await delay(30000);
    const counts = {};
    for (const path of requests) counts[path] = (counts[path] ?? 0) + 1;
    console.log(JSON.stringify({title, firstHalf, idleMinute: requests.length, counts}));
    if (hash === "benchmarks") assert.ok(firstHalf <= 15, "Benchmarks exceeded 15 requests in 30 seconds");
    assert.deepEqual(errors, []);
    await context.close();
  }));
}

// Start the processes before the timed navigation so all 16 browsers reach
// the same gateway together, with no shared browser cache or connection pool.
const browsers = [];
try {
  if (concurrent) {
    const visitors = [];
    for (let i = 0; i < 16; i++) {
      // Each empty profile path creates a fresh temporary directory removed on close.
      const context = await chromium.launchPersistentContext("", {...options, viewport, timeout:20000});
      browsers.push(context);
      visitors.push(await visit(context));
    }
    console.log("Starting 16 cold Home visits");
    const start = performance.now();
    const times = await Promise.all(visitors.map(async ({page, errors}) => {
      await page.goto(url, {waitUntil:"commit"});
      await page.getByRole("heading", {name:"Home", exact:true}).waitFor();
      assert.deepEqual(errors, []);
      return Math.round(performance.now() - start);
    }));
    console.log(JSON.stringify({browsers:times.length, coldMs:times}));
  } else {
    browsers.push(await chromium.launch(options));
    await measure(browsers[0]);
  }
} finally {
  await Promise.all(browsers.map(browser => browser.close()));
}
