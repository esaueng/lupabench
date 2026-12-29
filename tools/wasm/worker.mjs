// One program in a thread of its own, in Node or in a browser. It ends with the program, so none
// finds anything that an earlier one left behind.
import { run, store } from "./host.mjs";
import { Channel, unpacked } from "./session.mjs";

const node = typeof process !== "undefined" && process.versions?.node;
const port = node ? (await import("node:worker_threads")).parentPort : self;

const work = ({ module, shared }) => {
  const channel = new Channel(shared);
  const files = new Map();
  const began = performance.now();
  let taken = began;
  const take = () => {
    const bytes = channel.take();
    if (!bytes) return undefined;
    taken = performance.now();
    const { about, rest } = unpacked(bytes);
    let at = 0;
    for (const [path, size] of about.files ?? []) store(files, path, rest.slice(at, (at += size)));
    return rest.slice(at);
  };
  const answered = (what) => port.postMessage({ ...what, ms: performance.now() - taken });
  let result;
  try {
    result = run(module, { take, answered, files });
  } catch (error) {
    // The program did not even start, for example because there is no memory left for it.
    const nothing = new Uint8Array();
    result = { answer: nothing, said: nothing, files: [], code: 134, trap: String(error), bytes: 0 };
  }
  // The time of the whole program.
  port.postMessage({ ...result, ms: performance.now() - began });
};
if (node) port.once("message", work);
else self.onmessage = ({ data }) => work(data);
port.postMessage("ready");
