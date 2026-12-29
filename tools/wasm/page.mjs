// The page: gets requests from serve.mjs, has a program in a worker answer them, and sends the answers back.
import { Session } from "./session.mjs";

const compile = async () => {
  const started = performance.now();
  const module = await WebAssembly.compileStreaming(fetch("adapter.wasm"));
  return { module, ms: performance.now() - started };
};

const { module, ms } = await compile().catch(async (error) => {
  await fetch("failed", { method: "POST", body: String(error) });
  throw error;
});
const sessions = new Map();
const events = new EventSource("work");

const start = (hear, fail) => {
  const worker = new Worker("worker.mjs", { type: "module" });
  worker.onmessage = ({ data }) => hear(data);
  worker.onerror = (event) => fail(event.message ?? "the worker failed");
  return worker;
};

events.addEventListener("say", async ({ data }) => {
  const [name, id] = data.split(" ");
  // The program gets ready while the request is on its way.
  if (!sessions.has(name)) sessions.set(name, new Session(module, start));
  const session = sessions.get(name);
  const request = await (await fetch(`request?id=${id}`)).arrayBuffer();
  const answer = await session.say(new Uint8Array(request));
  await fetch(`done?id=${id}`, { method: "POST", body: answer });
});
// Nobody waits for it any more, or its time is up.
events.addEventListener("stop", ({ data: name }) => {
  sessions.get(name)?.stop();
  sessions.delete(name);
});
events.addEventListener("open", () => {
  const about = { compile: ms, agent: navigator.userAgent };
  fetch(`ready?about=${encodeURIComponent(JSON.stringify(about))}`, { method: "POST" });
  document.title = "Ready";
});
