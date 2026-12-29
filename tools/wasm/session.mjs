// Runs one program in a thread of its own, for as many requests as come. In Node serve.mjs uses
// this, and in a browser page.mjs does.
//
// What ask.py, serve.mjs, page.mjs and the thread send each other is one line about it, and then
// the bytes that the line lists: `files`, and a request or an answer.
import { joined } from "./host.mjs";

export const packed = (about, ...parts) => joined([new TextEncoder().encode(JSON.stringify(about) + "\n"), ...parts]);

export function unpacked(bytes) {
  const end = bytes.indexOf(10);
  return { about: JSON.parse(new TextDecoder().decode(bytes.slice(0, end))), rest: bytes.subarray(end + 1) };
}

/** The way into a program. While it is at work it gets no messages, so it waits here for the next
 * request, in memory that both sides see. */
export class Channel {
  static #NOTHING = 0;
  static #MORE = 1;
  static #LAST = 2;
  static #END = 3;

  constructor(shared = [new SharedArrayBuffer(8), new SharedArrayBuffer(0, { maxByteLength: 2 ** 30 })]) {
    this.shared = shared;
    this.state = new Int32Array(shared[0]);
  }

  #say(what) {
    Atomics.store(this.state, 0, what);
    Atomics.notify(this.state, 0);
  }

  /** The next request, when the one before is answered. */
  give(bytes, last) {
    const data = this.shared[1];
    if (bytes.length > data.byteLength) data.grow(bytes.length);
    new Uint8Array(data).set(bytes);
    this.state[1] = bytes.length;
    this.#say(last ? Channel.#LAST : Channel.#MORE);
  }

  end() {
    this.#say(Channel.#END);
  }

  /** Wait for the next request. At the end there is none. */
  take() {
    Atomics.wait(this.state, 0, Channel.#NOTHING);
    const what = Atomics.load(this.state, 0);
    if (what === Channel.#END) return undefined;
    const bytes = new Uint8Array(this.shared[1], 0, this.state[1]).slice();
    Atomics.store(this.state, 0, what === Channel.#LAST ? Channel.#END : Channel.#NOTHING);
    return bytes;
  }
}

/** A program that keeps its part from one request to the next. `start` starts worker.mjs, and tells
 * what it says and when it fails. */
export class Session {
  #channel = new Channel();
  #began = performance.now();
  #heard = [];
  #waiting;
  #ended;

  constructor(module, start) {
    this.worker = start(
      (what) => {
        if (what === "ready") this.worker.postMessage({ module, shared: this.#channel.shared });
        else this.#hear(what);
      },
      // The program did not even start, for example because there is no memory left for it.
      (why) => this.#hear({ code: 134, trap: why, answer: new Uint8Array(), said: new Uint8Array(), files: [], ms: 0, bytes: 0 }),
    );
  }

  #hear(what) {
    this.#heard.push(what);
    if ("code" in what) this.#ended = what;
    this.#waiting?.();
  }

  /** Pass on a request, and wait for its answer. That to the last one comes when the program has
   * ended, and so does the one to `end`. */
  async say(bytes) {
    const { last, end } = unpacked(bytes).about;
    if (!this.#ended) {
      if (end) this.#channel.end();
      else this.#channel.give(bytes, last);
    }
    while (!(this.#ended || (!last && !end && this.#heard.length))) await new Promise((go) => (this.#waiting = go));
    const heard = this.#heard.splice(0);
    const { code, trap, ms, bytes: memory } = this.#ended ?? heard.at(-1);
    const files = heard.flatMap((what) => what.files);
    const text = (name) => joined(heard.map((what) => what[name]));
    return packed(
      { code, trap, ms, bytes: memory, since: performance.now() - this.#began, said: new TextDecoder().decode(text("said")), files: files.map(([path, data]) => [path, data.length]) },
      ...files.map(([, data]) => data),
      text("answer"),
    );
  }

  stop() {
    this.worker.terminate();
  }
}
