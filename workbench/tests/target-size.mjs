// Each standalone action needs a 24 by 24 CSS pixel hit area even at compact density.
import assert from "node:assert/strict";
import {fileURLToPath} from "node:url";
import {createServer} from "vite";
import {chromium} from "playwright-core";
import {signInFixture} from "./gateway-login.mjs";

const {research} = JSON.parse(process.argv[2]);
const server = await createServer({root:fileURLToPath(new URL("../", import.meta.url)), configFile:false, appType:"custom",
  server:{middlewareMode:true, hmr:false}, optimizeDeps:{noDiscovery:true}});
const {routes} = await server.ssrLoadModule("/src/routes.ts");
await server.close();
const browser = await chromium.launch({channel:"chrome", args:["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]});
try {
  const context = await browser.newContext({viewport:{width:1440,height:900}});
  await signInFixture(context, research);
  const page = await context.newPage();
  const counts = {};
  for (const {id, hash, query, view, label} of routes) {
    const search = query ?? (view ? "view=" + view : "");
    await page.goto("about:blank");
    await page.setViewportSize({width:1440, height:900});
    await page.goto(research + "/workbench/" + (search ? "?" + search : "") + "#" + hash, {waitUntil:"domcontentloaded"});
    // The shell and the lazy fallback both appear before the page is ready.
    // Settings opens over Home. The fixture omits the optional RSI component.
    const main = page.locator("main.app-main");
    const content = id === "settings" ? page.getByRole("dialog", {name:label, exact:true})
      : id === "rsi" ? main.getByText("RSI is not installed on this site.", {exact:true})
      : main.getByRole("heading", {name:label, level:1, exact:true});
    await content.waitFor();
    await page.locator("main .pending-page, main .loading-state:visible, dialog .loading-state:visible").first().waitFor({state:"hidden"});
    await content.waitFor();
    await page.evaluate(() => document.fonts.ready);
    for (const width of [1440, 1280, 960, 720, 390]) {
      await page.setViewportSize({width, height:900});
      await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
      const small = await page.evaluate(() => {
        const controls = document.querySelectorAll('button:not(:disabled), a[href], input:not(:disabled), textarea, select, summary, [role="button"]:not([aria-disabled=true])');
        return Array.from(controls).flatMap(element => {
          if (!element.checkVisibility({checkVisibilityCSS:true}) || element.closest("[inert], [hidden]")) return [];
          const target = element.closest("label") ?? element;
          const box = target.getBoundingClientRect();
          if (!box.width || !box.height || (box.width >= 23.99 && box.height >= 23.99)) return [];
          const style = getComputedStyle(target);
          // Sentence links flow with the text. An enclosing control or an expanded pseudo-element owns the hit area.
          if (element.matches("a") && style.display === "inline" && element.closest("p, li, .label, .banner, .empty")) return [];
          const after = getComputedStyle(target, "::after");
          if (after.position === "absolute" && parseFloat(after.width) >= 24 && parseFloat(after.height) >= 24) return [];
          return [[element.tagName, element.className, (element.getAttribute("aria-label") || element.innerText || "").slice(0,35), Math.round(box.width), Math.round(box.height)]];
        });
      });
      counts[id + "@" + width] = small.length;
      if (small.length) console.log(id, width, JSON.stringify(small.slice(0,8)));
    }
  }
  assert.deepEqual(Object.entries(counts).filter(([,count]) => count), []);
  console.log("Verified minimum target size across", Object.keys(counts).length, "route and width combinations.");
} finally {
  await browser.close();
}
