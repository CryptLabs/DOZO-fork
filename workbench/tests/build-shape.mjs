// Count the static dependency graph a signed-in Home visit loads before idle prefetch.
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { parseSync } from "vite";

const dist = fileURLToPath(new URL("../dist/", import.meta.url));
const assets = resolve(dist, "assets");
const files = readdirSync(assets);
for (const file of files) assert.match(file, /^[\w.-]+$/, "The gateway must be able to serve " + file);
const scripts = files.filter(file => file.endsWith(".js"));
const seen = new Set();
function visit(path) {
  if (seen.has(path)) return;
  seen.add(path);
  const { staticImports, staticExports } = parseSync(path, readFileSync(path, "utf8")).module;
  for (const { moduleRequest } of [...staticImports, ...staticExports.flatMap(item => item.entries)])
    if (moduleRequest) visit(resolve(assets, moduleRequest.value));
}
for (const [, file] of readFileSync(resolve(dist, "index.html"), "utf8").matchAll(/(?:src|href)="[^"]*assets\/([\w.-]+\.js)"/g))
  visit(resolve(assets, file));
assert.ok(seen.size > 0, "The entry script must be present");
for (const file of scripts)
  if (/^(?:auth|session|login|AuthEntry|public|main|shell|AssistantWindow|HomePage)-/.test(file)) visit(resolve(assets, file));
console.log(`Home loads ${seen.size} of ${scripts.length} scripts before prefetch`);
for (const group of ["shell", "public", "AssistantWindow", "HomePage"])
  assert.ok(scripts.some(file => file.startsWith(group + "-")), "Missing " + group);
assert.ok(seen.size <= 12, "Cold Home exceeds its request budget");
for (const entry of seen) assert.doesNotMatch(entry.slice(assets.length), /uPlot|WindowGrid|Camera/i, entry);
const main = readFileSync(resolve(dist, "../src/main.tsx"), "utf8");
assert.ok(main.split("\n").length <= 300, "Keep domain pages outside main.tsx");
