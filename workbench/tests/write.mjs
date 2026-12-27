// Run the workbench transport, including the session wrapper, against controlled gateway responses.
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

globalThis.location = new URL("http://localhost:8765/workbench/");
globalThis.window = new EventTarget();
globalThis.BroadcastChannel = undefined;
globalThis.document = new EventTarget();
window.dozoSite = {ui: {action_timeout_ms: 1000, request_timeout_ms: 1000}};
const server = await createServer({
  root: fileURLToPath(new URL("../", import.meta.url)),
  configFile: false, appType: "custom", server: {middlewareMode: true, hmr: false},
});
let response, request;
const writes = [];
window.addEventListener("dozo:catalog-write", event => writes.push(event.detail));
window.fetch = async (path, init) => {
  if (path === "/api/auth/session") return Response.json({
    user:"alice", admin:false, workspaces:[{id:"lab", name:"Lab", role:"editor"}],
    workspace:"lab", expires:Date.now()/1000 + 120,
  });
  request = init;
  if (response) return response;
  return new Promise((_, reject) => init.signal.addEventListener("abort", () => reject(init.signal.reason)));
};
try {
  const {writeJson, needsReload, mergeDraft, copyText} = await server.ssrLoadModule("/src/write.ts");
  assert.deepEqual(mergeDraft({title:"mine", tags:["old"]}, {title:"initial", tags:["old"]}, {title:"peer", tags:["new"]}),
    {title:"mine", tags:["new"]});
  const messages = [];
  Object.defineProperty(globalThis, "navigator", {value:{}, configurable:true});
  await copyText("sample", "Value", m => messages.push(m));
  assert.deepEqual(messages.pop(), {tone:"warn", title:"Copy unavailable", body:"sample"});
  navigator.clipboard = {writeText: async () => { throw new Error("denied"); }};
  await copyText("sensitive", "Command", m => messages.push(m), "Select this command.");
  assert.equal(messages.pop().body, "Select this command.");
  navigator.clipboard = {writeText: async value => assert.equal(value, "sample")};
  await copyText("sample", "Value", m => messages.push(m));
  assert.deepEqual(messages.pop(), {tone:"success", title:"Value copied"});
  const {refreshAuth} = await server.ssrLoadModule("/src/auth.ts");
  globalThis.fetch = window.fetch;
  await refreshAuth();
  const path = "/api/scenes";
  await assert.rejects(writeJson(path, {timeout: 20}), error =>
    error.httpStatus === undefined && error.message === "The server did not answer. Check whether the change was saved before trying again.");
  // The server can commit a status before the body stalls.
  response = new Response(new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode('{"error":'));
      setTimeout(() => controller.error(new Error("Incomplete body")), 60);
    },
  }), {status:409});
  await assert.rejects(writeJson(path, {timeout:20, timeoutMessage:"Check the saved revision."}), error =>
    needsReload(error) && error.httpStatus === 409 && error.message === "Check the saved revision.");
  response = new Response("<html>Bad gateway</html>", {status:502});
  await assert.rejects(writeJson(path), {httpStatus:502, message:"Request failed (502)."});
  response = new Response("");
  await assert.rejects(writeJson(path), /unreadable response/);
  response = new Response(null, {status:204});
  assert.equal(await writeJson(path), undefined);
  response = new Response(null, {status:202});
  assert.equal(await writeJson("/api/table/refit", {acknowledge:202}), undefined);
  response = new Response(null, {status:202});
  await assert.rejects(writeJson(path), /unreadable response/);
  const file = new Blob(["fixture"]);
  response = Response.json({ok:true});
  await writeJson(path, {body:file, headers:{"Content-Type":"application/zip"}});
  assert.equal(request.body, file);
  assert.equal(request.headers.get("Content-Type"), "application/zip");
  for (const status of [400, 409, 428, 503]) {
    response = Response.json({error:"Invalid name", field:"name"}, {status});
    await assert.rejects(writeJson(path), error => {
      assert.equal(needsReload(error), [409, 428].includes(status));
      return error.message === "Invalid name" && error.field === "name" && error.httpStatus === status;
    });
  }
  writes.length = 0;
  response = Response.json({ok:true});
  const result = await writeJson(path, {action:"scene", body:{name:"A"}, headers:{"X-Dozo-Config":"revision"}});
  assert.deepEqual(result, {ok:true});
  assert.equal(request.headers.get("X-Dozo-Config"), "revision");
  assert.equal(request.headers.get("X-Workcell-Action"), "scene");
  assert.equal(request.headers.get("X-Dozo-Workspace"), "lab");
  assert.equal(request.body, '{"name":"A"}');
  assert.deepEqual(writes, [path]);
  response = new Response(null, {status:401});
  await assert.rejects(writeJson(path), {httpStatus:401}); // end the fixture session and clear its expiry timer
} finally {
  await server.close();
}
