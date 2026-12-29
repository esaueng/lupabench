// Runs a WebAssembly build of an adapter in Node or in a browser, for as many requests as come.
//
//   node tools/wasm/serve.mjs adapter.wasm 120                  # in Node
//   node tools/wasm/serve.mjs adapter.wasm 120 google-chrome …  # in a browser: the command that opens a page
//
// The number is how many seconds it may take until the program can be asked.
// It prints the address for ask.py, which is the adapter that LupaBench starts. The program is
// compiled once, as in an application. It runs anew, with a thread and a memory of its own, for
// everyone who connects, and stops when the connection ends.
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import { createServer } from "node:http";
import { Worker } from "node:worker_threads";
import { Session } from "./session.mjs";

const [path, seconds, ...browser] = process.argv.slice(2);
const program = readFileSync(path);
const here = (name) => new URL(name, import.meta.url);
// Other pages on this machine can reach the port, but do not know the address.
const secret = `/${randomBytes(16).toString("hex")}/`;
const files = {
  "": ["text/html", "<!doctype html><title>Loading</title><script type=module src=page.mjs></script>"],
  "adapter.wasm": ["application/wasm", program],
  ...Object.fromEntries(
    ["host.mjs", "page.mjs", "session.mjs", "worker.mjs"].map((n) => [n, ["text/javascript", readFileSync(here(n))]]),
  ),
};
// Requests that a page has not answered yet, and the connections with a program.
const asked = new Map();
const sessions = new Map();
let next = 0;
let page;
let about;

const bytes = async (stream) => {
  const parts = [];
  for await (const part of stream) parts.push(part);
  return Buffer.concat(parts);
};

const start = (hear, fail) => {
  const worker = new Worker(here("worker.mjs"));
  return worker.on("message", hear).on("error", (error) => fail(String(error)));
};

/** Someone has connected and asks for the first time. */
function connected(socket) {
  const name = String(next++);
  const session = browser.length ? undefined : new Session(module, start);
  sessions.set(socket, { name, session });
  socket.on("close", () => {
    sessions.delete(socket);
    session?.stop();
    page?.write(`event: stop\ndata: ${name}\n\n`);
  });
  return sessions.get(socket);
}

async function say(socket, request, response) {
  const { name, session } = sessions.get(socket) ?? connected(socket);
  if (session) return response.end(await session.say(request));
  const id = String(next++);
  asked.set(id, { request, response });
  response.on("close", () => asked.delete(id));
  page.write(`event: say\ndata: ${name} ${id}\n\n`);
}

const server = createServer(async (request, response) => {
  if (!request.url.startsWith(secret)) return response.writeHead(404).end();
  const url = new URL(request.url.slice(secret.length - 1), "http://localhost");
  const name = url.pathname.slice(1);
  const id = url.searchParams.get("id");
  if (name === "say") {
    await say(request.socket, await bytes(request), response);
  } else if (name === "about") {
    response.end(JSON.stringify(about));
  } else if (name === "work") {
    page = response;
    response.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-store" });
    response.write(":\n\n");
    // Without the page nobody answers any more.
    request.on("close", () => end("the browser closed the page"));
  } else if (name === "request" && asked.has(id)) {
    response.end(asked.get(id).request);
  } else if (name === "done") {
    const answer = await bytes(request);
    asked.get(id)?.response.end(answer);
    response.end();
  } else if (name === "failed") {
    end(await bytes(request));
  } else if (name === "ready") {
    response.end();
    ready(JSON.parse(url.searchParams.get("about")));
  } else if (name in files) {
    // A page that nothing else can look into gets a clock that is finer than a millisecond.
    response.writeHead(200, {
      "content-type": files[name][0],
      "cache-control": "no-store",
      "cross-origin-opener-policy": "same-origin",
      "cross-origin-embedder-policy": "require-corp",
    });
    response.end(files[name][1]);
  } else {
    response.writeHead(404).end();
  }
});
// A request may take longer than Node's usual limits, and so may the time until the next one.
server.requestTimeout = 0;
server.timeout = 0;
server.keepAliveTimeout = 0;

// A browser that does not get to the page says nothing at all.
const patience = setTimeout(() => end(`the program was not ready within ${seconds} seconds`), seconds * 1000);
function ready(what) {
  clearTimeout(patience);
  about = what;
  console.log(address());
}
const address = () => `http://127.0.0.1:${server.address().port}${secret}`;

let child;
let ending = false;
function end(why) {
  if (ending) return;
  ending = true;
  if (why) console.error(String(why));
  // The browser may take a while to end, and until then nobody gets an answer that sounds healthy.
  server.close();
  server.closeAllConnections();
  const leave = () => process.exit(why ? 1 : 0);
  if (!child || child.exitCode !== null || child.signalCode) leave();
  // It still writes to the folder of its profile, which is removed next.
  child.removeAllListeners("exit").on("exit", leave);
  child.kill();
  setTimeout(() => child.kill("SIGKILL"), 10_000);
}
process.on("SIGTERM", () => end());
process.on("SIGINT", () => end());
// Whoever started this has gone.
process.stdin.on("end", () => end()).resume();

let module;
server.listen(0, "127.0.0.1", async () => {
  if (browser.length) {
    child = spawn(browser[0], [...browser.slice(1), address()], { stdio: "ignore" });
    child.on("error", (error) => end(String(error)));
    child.on("exit", () => end("the browser ended"));
    return;
  }
  const started = performance.now();
  module = await WebAssembly.compile(program);
  ready({ compile: performance.now() - started, agent: `Node.js ${process.versions.node}` });
});
