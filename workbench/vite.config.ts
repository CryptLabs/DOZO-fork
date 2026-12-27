import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";

// DOZO_DEV_API forwards /api to a running host, for example https://research.example.org:8765 with
// DOZO_DEV_ROLE=research. The forward is read-only unless DOZO_DEV_WRITE=1, so working on the
// UI cannot start a run or change records on the lab machines by accident.
const api = process.env.DOZO_DEV_API;

// The workbench's own CSS is written in px at the base scale and served in rem, so the whole interface follows
// the root font size (theme.css). Hairlines of 1px or less stay in px so they remain crisp.
const rem = (value: string) =>
  value.replace(/(-?\d*\.?\d+)px\b/g, (px, n: string) => (Math.abs(+n) <= 1 ? px : +(+n / 16).toFixed(4) + "rem"));
const own = (node: { source?: { input: { file?: string } } }) => !!node.source?.input.file?.includes("/workbench/src/");
const scaled = {
  postcssPlugin: "dozo-scaled-px",
  Declaration(decl: { prop: string; value: string; source?: { input: { file?: string } } }) {
    // The minimum hit area has a fixed CSS pixel floor even at compact density.
    if (own(decl) && decl.prop !== "--target-min") decl.value = rem(decl.value);
  },
  // A container query's rem follows the root font size; a media query's does not, so viewport breakpoints stay in px.
  AtRule: {
    container(rule: { params: string; source?: { input: { file?: string } } }) {
      if (own(rule)) rule.params = rem(rule.params);
    },
  },
};

// Keep the public error page free of profile and session reads. Group static imports
// only, leaving every dynamic import (including charts and renderers) demand-loaded.
function startupGroups() {
  const src = fileURLToPath(new URL("./src/", import.meta.url));
  const groups = new Map<string, string>();
  // Preserve dynamic entry points, without generating extra redirect chunks for them.
  const entries = new Set(["entry.ts", "AuthEntry.tsx", "main.tsx", "start/HomePage.tsx",
    "assistant/AssistantWindow.tsx", "errors/HttpError.tsx"].map(path => src + path));
  return (id: string, graph: { getModuleInfo(path: string): { importedIds: readonly string[] } | null }) => {
    if (!groups.size) {
      function include(path: string, group: string) {
        if (groups.has(path)) return;
        groups.set(path, group);
        graph.getModuleInfo(path)?.importedIds.forEach(child => include(child, group));
      }
      include(src + "entry.ts", "public");
      include(src + "errors/HttpError.tsx", "public");
      include(src + "AuthEntry.tsx", "login");
      include(src + "main.tsx", "shell");
      include(src + "start/HomePage.tsx", "home");
      include(src + "assistant/AssistantWindow.tsx", "assistant");
    }
    return entries.has(id) ? null : groups.get(id) ?? null;
  };
}

// The development server presents the same public projection as the installed workbench.
export default defineConfig({
  build: {
    license: { fileName: "assets/third-party-licenses.md" },
    // Avoid successive network round trips for small shared modules at startup.
    // Each page loads when it opens and the rest download while the browser is idle (main.tsx).
    // Chart, video, search and 3D engines load inside their panels.
    rolldownOptions: {
      output: {
        codeSplitting: {
          includeDependenciesRecursively: false,
          groups: [
            { name: "react", test: /\/node_modules\/(?:react|react-dom|scheduler)\// },
            { name: startupGroups(), debugName: "startup" },
          ],
        },
      },
    },
  },
  css: { postcss: { plugins: [scaled] } },
  server: api ? { proxy: { "/api": { target: api, changeOrigin: true } } } : undefined,
  plugins: [{
    name: "dozo-site-settings",
    configureServer(server) {
      const script = fileURLToPath(new URL("../web/site_config.py", import.meta.url));
      server.middlewares.use("/workbench/site.js", (_req, res) => {
        const role = process.env.DOZO_DEV_ROLE || "workcell";
        const settings = execFileSync("python3", [script, "--public", role], { encoding: "utf8" });
        res.setHeader("Content-Type", "text/javascript");
        res.setHeader("Cache-Control", "no-store");
        res.end("window.dozoSite=" + settings + ";");
      });
      if (api && process.env.DOZO_DEV_WRITE !== "1")
        server.middlewares.use("/api", (req, res, next) => {
          if (req.method === "GET" || req.method === "HEAD") return next();
          res.statusCode = 403;
          res.setHeader("Content-Type", "application/json");
          res.end(JSON.stringify({ error: "The development proxy is read-only. Set DOZO_DEV_WRITE=1 to send changes." }));
        });
    },
  }],
});
