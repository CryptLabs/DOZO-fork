// Page links, view switches and full keyboard tabs have different accessibility contracts.
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../src/", import.meta.url));
const tabs = new Set(["research/TrainingOverview.tsx", "research/recordings/RunInsights.tsx"]);
for (const file of readdirSync(root, { recursive: true })) {
  if (!/\.(css|tsx?)$/.test(file)) continue;
  const name = file.replaceAll("\\", "/");
  const text = readFileSync(join(root, file), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  assert.doesNotMatch(text, /\b(?:settings-switch|ra-switch|ds-switch|check-box)\b/, name);
  if (file.endsWith(".tsx")) {
    if (/\srole=["']tab["']/.test(text)) {
      assert.ok(tabs.has(name), name + " needs keyboard tabs or PageTabs");
      assert.match(text, /aria-controls=/, name);
      assert.match(text, /Arrow(Right|Left)/, name);
    }
    for (const button of text.matchAll(/<button\b(?:[^>]|=>)*?\srole="switch"(?:[^>]|=>)*?>/g)) {
      assert.match(button[0], /className="switch"/, name);
      assert.match(button[0], /aria-checked=/, name);
    }
  }
  if (!file.endsWith(".css")) continue;
  for (const [, selector, declarations] of text.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (name !== "ui/ui.css" && /\.input(?![\w-])/.test(selector)) {
      assert.doesNotMatch(declarations, /(?:^|;)\s*height\s*:/, name + " should use .input.compact");
    }
    if (name !== "theme.css" && !selector.includes(":has(") && /\[type=["']?(checkbox|radio)/.test(selector)) {
      assert.doesNotMatch(declarations, /(?:^|;)\s*(width|height|accent-color)\s*:/, name);
    }
    // A seal confirmation uses the warning color. Native meters are independent of checkboxes.
    if (/accent-color:/.test(declarations) && name !== "theme.css" && !selector.includes("meter")) {
      assert.equal(name, "studio/studio.css");
      assert.equal(selector.trim(), ".sr-seal input");
      assert.match(declarations, /accent-color: var\(--warn\)/);
    }
  }
}
