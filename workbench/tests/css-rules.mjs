// Keep the counts at or below the last reviewed migration. Tighten a limit
// when a page moves another set of declarations into theme.css.
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { join } from "node:path";

const root = fileURLToPath(new URL("../src/", import.meta.url));
const files = readdirSync(root, {recursive:true}).filter(name => name.endsWith(".css"));
const sheets = files.map(name => readFileSync(join(root, name), "utf8").replace(/\/\*[\s\S]*?\*\//g, ""));
const css = sheets.join("\n");
const unique = pattern => new Set([...css.matchAll(pattern)].map(match => match[1].trim().replace(/\s+/g, " ")));
const layers = unique(/\bz-index\s*:\s*([^;}]+)/g);
for (const layer of layers) {
  assert.match(layer, /^(?:[123]|var\(--z-(?:raised|sticky|floating|popover|toast|skip)\))$/, "Unknown layer " + layer);
}
// Widths here refer to the viewport. A table, drawer or resizable dialog can
// still use its own @container threshold measured against the space it gets.
const media = unique(/@media\s*([^{]+)/gi);
const widths = new Set();
for (const query of media) {
  const otherConditions = query.replace(/\(width (?:<|>=) (720|960|1280|1680)px\)/g, (_, width) => {
    widths.add(Number(width));
    return "";
  });
  assert.doesNotMatch(otherConditions, /\bwidth\b/i, "Use a standard viewport range in @media " + query);
}
// Define control variants once. Features own the layout of their named elements.
for (const [i, sheet] of sheets.entries()) {
  if (files[i].replaceAll("\\", "/") !== "ui/ui.css") {
    assert.doesNotMatch(sheet, /\.(?:btn|icon-btn|input|label)(?![\w-])[^{}]*\{/, files[i] + " redefines a shared control");
  }
}
const gaps = unique(/\bgap\s*:\s*([^;}]+)/g);
for (const gap of gaps) {
  const terms = gap.replace(/var\(--space-(?:05|[1-68])\)/g, "s");
  assert.match(terms, /^(?:0|s|calc\(s \+ s\))(?: (?:0|s|calc\(s \+ s\)))?$/, "Use spacing tokens for " + gap);
}
const measured = {
  gaps: gaps.size,
  layers: layers.size,
  media: media.size,
  viewportWidths: widths.size,
  fontSizes: (css.match(/\bfont(?:-size)?\s*:[^/;{}]*\b\d+(?:\.\d+)?px\b/g) ?? []).length,
  radii: (css.match(/\bborder(?:-(?:top|bottom)-(?:left|right))?-radius\s*:[^;}]*?\b(?:4|8|12|16)px\b/g) ?? []).length,
  colors: sheets.filter((sheet, i) => files[i] !== "theme.css" &&
    /#[\da-f]{3,8}\b|\b(?:hsla?|rgba?|oklch)\(/i.test(sheet)).length,
  important: (css.match(/!\s*important\b/g) ?? []).length,
  empty: unique(/\.([\w-]+-empty)(?![\w-])/g).size,
  ...Object.fromEntries(["btn", "label", "input", "icon-btn"].map(name => {
    const selector = new RegExp("\\." + name + "(?![\\w-])[^{}]*\\{");
    return [name, sheets.filter(sheet => selector.test(sheet)).length];
  })),
};
const limits = {
  gaps: 36, layers: 9, media: 19, viewportWidths: 4, fontSizes: 0,
  radii: 0, colors: 0, important: 3, empty: 0,
  btn: 1, label: 1, input: 1, "icon-btn": 1,
};
console.log("Workbench CSS", measured);
for (const [key, value] of Object.entries(measured)) {
  assert.ok(value <= limits[key], key + " rose to " + value + " (limit " + limits[key] + ")");
}
