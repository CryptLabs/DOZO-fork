// Check operator language without treating source comments, identifiers or search keywords as visible copy.
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../src/", import.meta.url));
const read = name => readFileSync(join(root, name), "utf8");
const noMatch = "No results match these filters.";
assert.ok(read("ui/copy.ts").includes(noMatch));
for (const name of readdirSync(root, {recursive:true}).filter(name => /\.tsx?$/.test(name))) {
  if (name !== "ui/copy.ts") assert.ok(!read(name).includes(noMatch), name + " should use NO_MATCH");
}
const routes = read("routes.ts");
const groups = [...new Set([...routes.matchAll(/label: "[^"]+".*?group: "([^"]+)"/g)].map(m => m[1]))];
const groupNames = groups.map(group => "**" + group + "**");
for (const language of ["en", "zh-CN"]) {
  const manual = read("../../docs/workbench." + language + ".md");
  const line = manual.split("\n").find(line => line.includes("**Menu**") && line.includes("**Simulation**"));
  assert.ok(line, "Missing sidebar directions in " + language);
  for (const name of groupNames) assert.ok(line.includes(name), language + " is missing " + name);
}
const labels = new Set([...routes.matchAll(/label: "([^"]+)"/g)].map(m => m[1]));
for (const name of ["Manage runs", "Training metrics", "Jobs", "Scene editor", "World transfer"]) assert.ok(labels.has(name), name);
let dates = 0;
for (const name of readdirSync(root, {recursive:true}).filter(name => name.endsWith(".tsx"))) {
  const text = read(name).replace(/\/\*[\s\S]*?\*\/|^\s*\/\/.*$|keywords: "[^"]*"/gm, "");
  assert.doesNotMatch(text, /\b(?:Find a job|Compare in Metrics|Scene Studio|Import from Hub|Hub imports|My devices|Device connections|training job)\b/, name);
  dates += (text.match(/\.toLocale(?:Time|Date)String\(/g) ?? []).length;
}
// Release months in the arena are calendar dates, independent of the operator's time zone.
assert.ok(dates <= 1, "Use the shared timestamp formatter");
