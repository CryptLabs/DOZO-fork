// Shared controls are available to sign-in and error pages before any workspace is known.
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { parseSync } from "vite";

const ui = fileURLToPath(new URL("../src/ui/", import.meta.url));
for (const name of readdirSync(ui, { recursive: true })) {
  if (!/\.tsx?$/.test(name)) continue;
  const file = join(ui, name);
  const source = readFileSync(file, "utf8");
  const {staticImports, staticExports, dynamicImports} = parseSync(file, source).module;
  const imports = [...staticImports, ...staticExports.flatMap(item => item.entries)]
    .flatMap(({moduleRequest}) => moduleRequest ? [moduleRequest.value] : []);
  for (const {moduleRequest: {start, end}} of dynamicImports) {
    const request = source.slice(start, end);
    assert.match(request, /^["'][^"']+["']$/, name);
    imports.push(request.slice(1, -1));
  }
  for (const spec of imports.filter(entry => entry.startsWith("."))) {
    const path = relative(ui, resolve(dirname(file), spec)).replaceAll("\\", "/");
    assert.ok(!path.startsWith("../") || ["../site", "../navigationDecision"].includes(path), name + " imports " + path);
  }
}
