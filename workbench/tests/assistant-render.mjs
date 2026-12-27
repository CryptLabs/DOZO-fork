// What the assistant shows must be what was recorded or written: identifiers, counts, names and step numbers keep
// their characters. Renders the production components to static HTML, without a browser.
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

// The shared UI reads a few browser globals while it loads. Nothing here draws or measures.
globalThis.window = globalThis;
globalThis.location = new URL("http://127.0.0.1:8765/workbench/");
globalThis.addEventListener ??= () => {};
globalThis.dispatchEvent ??= () => true;
globalThis.matchMedia ??= () => ({ matches: false, addEventListener() {} });
globalThis.document = { documentElement: { dataset: {}, style: {}, classList: { add() {}, toggle() {}, contains: () => false } },
  addEventListener() {}, querySelector: () => null, querySelectorAll: () => [], hidden: false, cookie: "" };
globalThis.dozoSite = { ui: { request_timeout_ms: 5000, action_timeout_ms: 12000 }, network: {}, labels: {}, research: {}, workcell: {} };

const server = await createServer({
  root: fileURLToPath(new URL("../", import.meta.url)),
  configFile: false, appType: "custom", server: { middlewareMode: true, hmr: false },
});
try {
  const { Markdown, PartView, Transcript } = await server.ssrLoadModule("/src/assistant/render.tsx");
  const html = element => renderToStaticMarkup(element).replaceAll("&quot;", '"').replaceAll("&#x27;", "'").replaceAll("&amp;", "&");
  const md = text => html(createElement(Markdown, { text }));
  const plain = markup => markup.replace(/<[^>]*>/g, "");
  const cells = markup => [...markup.matchAll(/<tr>(.*?)<\/tr>/gs)].slice(1).map(row =>
    [...row[1].matchAll(/<td[^>]*>(.*?)<\/td>/gs)].map(cell => plain(cell[1])));
  const part = (kind, data) => html(createElement(PartView, { part: { kind, title: "Runs", data }, seq: 1 }));

  // Identifiers and counts are shown as recorded. A fraction in a result keeps a short form.
  const numbers = md("| seed | id | bytes | rate |\n|---|---|---|---|\n| 20261217 | 000123 | 9007199254740993 | 0.80 |\n| 20261218 | 000124 | 1500000 | 0.0312345678 |");
  assert.deepEqual(cells(numbers), [["20261217", "000123", "9007199254740993", "0.80"], ["20261218", "000124", "1500000", "0.0312345678"]]);
  assert.equal(numbers.match(/<td class="num">/g).length, 8, "number columns still align right");
  assert.deepEqual(cells(part("table", { columns: ["seed", "at", "loss"], rows: [[104729001, 1797984000, 0.123456789], [104729002, 1797984300, null]] })),
    [["104729001", "1797984000", "0.123457"], ["104729002", "1797984300", "—"]]);
  assert.match(plain(part("metrics", { items: [{ label: "Parameters", value: 11173962 }, { label: "Loss", value: 0.123456789 }] })),
    /Parameters11173962Loss0\.123457/);

  // Marks inside a cell are drawn, and the column is still one of numbers.
  const marked = md("| model | success |\n|---|---|\n| **pi0.5** | **0.95** |\n| `octo_small` | 0.61 |\n| [src](https://a.b/c_d_e) | 0.2 |");
  assert.deepEqual(cells(marked), [["pi0.5", "0.95"], ["octo_small", "0.61"], ["src", "0.2"]]);
  assert.match(marked, /<strong>0\.95<\/strong>/);
  assert.equal(marked.match(/<td class="num">/g).length, 3);

  // Names, products and amounts keep their characters. Chinese text has no spaces around emphasis.
  const cjk = String.fromCodePoint(0x8bad, 0x7ec3);
  for (const text of ["Compare train_loss_curve.py with eval_run_01.json and eval_run_02.json.", "Costs $5 and $7.", "From $5-$7, or $20 to $30.",
    "3*4*5 is 60, and x**2 + y**2 too.", "Files *.py and *.md, module __init__.py", cjk + "_" + cjk + "_" + cjk]) {
    assert.equal(plain(md(text)), text, text);
    assert.doesNotMatch(md(text), /<(em|strong)>|ra-math/, text);
  }
  assert.match(md("An *open* and _public_ **result**, $\\pm 19$ and **4**x."),
    /<em>open<\/em> and <em>public<\/em> <strong>result<\/strong>, <span class="ra-math">± 19<\/span> and <strong>4<\/strong>x/);
  assert.ok(md(cjk + "**bold**" + cjk).includes(cjk + "<strong>bold</strong>" + cjk));
  assert.match(md("***Both***"), /<strong><em>Both<\/em><\/strong>/);

  // Steps keep the numbers they were written with.
  assert.equal(md("1. Collect\n\n2. Train\n\n3. Evaluate"), '<div class="ra-md"><ol><li>Collect</li><li>Train</li><li>Evaluate</li></ol></div>');
  assert.match(md("1. Run this:\n```\nmake\n```\n2. Then this"), /<ol start="2"><li>Then this<\/li><\/ol>/);
  assert.match(md("4. Fourth\n5. Fifth"), /<ol start="4"><li>Fourth<\/li><li>Fifth<\/li><\/ol>/);
  assert.match(md("1. Data\n   - camera\n   - joints\n2. Policy"), /<ol><li>Data<\/li><\/ol><ul><li>camera<\/li><li>joints<\/li><\/ul><ol start="2"><li>Policy<\/li><\/ol>/);
  assert.match(md("1. Data\n   1. camera\n   2. joints\n2. Policy"), /<ol><li>Data<\/li><\/ol><ol><li>camera<\/li><li>joints<\/li><\/ol><ol start="2"><li>Policy<\/li><\/ol>/);
  assert.match(md("1. Data\n2. Policy\n\n1. Station\n3. Report"), /<ol><li>Data<\/li><li>Policy<\/li><\/ol><ol><li>Station<\/li><\/ol><ol start="3"><li>Report<\/li><\/ol>/);
  assert.match(md("1. Data\n1. Policy"), /<ol><li>Data<\/li><li>Policy<\/li><\/ol>/);
  assert.match(md("- one\n\nText\n\n- two"), /<ul><li>one<\/li><\/ul><p>Text<\/p><ul><li>two<\/li><\/ul>/);

  // The text of a stopped turn stays, and says that it is not the whole reply.
  const turn = [{ seq: 1, type: "user", text: "Summarize" }, { seq: 2, type: "turn", state: "running" },
    { seq: 3, type: "assistant", text: "The first half", thinking: "", stop: "aborted", error: null }, { seq: 4, type: "turn", state: "stopped", error: "Stopped by you." }];
  const show = events => plain(html(createElement(Transcript, { events, liveFrom: events.length, partial: null, running: false })));
  assert.match(show(turn), /The first halfThis reply stopped before its end\.Stopped by you\./);
  assert.doesNotMatch(show(turn.map(e => ({ ...e, stop: "stop" }))), /before its end/);

  // A preview that leaves something out says how much there is.
  const list = part("json", { value: Array.from({ length: 1250 }, (_, i) => i) });
  assert.match(plain(list), /First 200 of 1,250 shown/);
  assert.doesNotMatch(plain(part("json", { value: [1, 2, 3] })), /shown/);
  assert.match(plain(part("no-such-kind", { note: "z".repeat(9000) })), /Showing the first 4,000 of 9,0\d\d characters of the recorded data/);
  assert.match(plain(part("no-such-kind", { note: "z" })), /Showing the recorded data for/);
  const { describe } = await server.ssrLoadModule("/src/assistant/pageContext.ts");
  const table = { caption: "Runs", columns: ["Run"], rows: [["one"], ["two"]] };
  assert.deepEqual(describe({ label: "Runs", items: [], tables: [table, { ...table, rows_total: 312 }] }),
    ["Runs · 2 rows × 1 column", "Runs · 2 of 312 rows × 1 column"]);
  console.log("Assistant rendering keeps identifiers, names, amounts and step numbers.");
} finally {
  await server.close();
}
