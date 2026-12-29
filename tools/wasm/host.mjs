// Runs an adapter that was built for WebAssembly, in Node and in a browser alike. The adapter is
// the same program as on the desktop: it reads requests from its standard input, one in each line,
// and writes as many responses to its standard output, through WASI. It gets a clock and random
// numbers besides, and the files that a request names, which are kept in memory.

// Numbers of WASI, and one of Linux: "bad file descriptor", "invalid", "no such file", "function not
// supported" and "cannot seek".
const [NOTHING_LEFT, INVALID, NO_FILE, NOT_HERE, NO_SEEK] = [8, 28, 44, 52, 70];
// The folder of all files, and how they are opened.
const ROOT = 3;
const [CREATE, TRUNCATE] = [1, 8];

class Exit extends Error {
  constructor(code) {
    super(`exit ${code}`);
    this.code = code;
  }
}

/** A file in memory. It has room for more than its size, so that it can grow. */
class File {
  constructor(bytes = new Uint8Array()) {
    this.bytes = bytes;
    this.size = bytes.length;
  }

  read(at, piece) {
    const part = this.bytes.subarray(Math.min(at, this.size), Math.min(at + piece.length, this.size));
    piece.set(part);
    return part.length;
  }

  write(at, piece) {
    const end = at + piece.length;
    if (end > this.bytes.length) {
      const more = new Uint8Array(Math.max(end, 2 * this.bytes.length));
      more.set(this.bytes);
      this.bytes = more;
    }
    this.bytes.set(piece, at);
    this.size = Math.max(this.size, end);
    return piece.length;
  }
}

/** Run a program until its input ends. `take` waits for more input, and gives nothing at the end.
 * It also puts the files that come along into `files`. `answered` gets every whole line of output,
 * the files that were written since the last one, and the memory by then. */
export function run(module, { take, answered = () => {}, files = new Map() }) {
  let memory;
  let input = new Uint8Array();
  const written = { 1: [], 2: [] };
  const open = new Map();
  let changed = new Set();
  const view = () => new DataView(memory.buffer);
  const pieces = (list, count) =>
    Array.from({ length: count }, (_, i) => {
      const at = view().getUint32(list + 8 * i, true);
      return new Uint8Array(memory.buffer, at, view().getUint32(list + 8 * i + 4, true));
    });
  const none = (count, size) => {
    view().setUint32(count, 0, true);
    view().setUint32(size, 0, true);
    return 0;
  };
  /** Do this with each piece of memory, until one is not filled or used up. */
  const each = (list, count, at, go) => {
    let size = 0;
    for (const piece of pieces(list, count)) {
      const done = go(piece);
      size += done;
      if (done < piece.length) break;
    }
    view().setUint32(at, size, true);
    return 0;
  };
  const wasi = {
    args_sizes_get: none,
    args_get: () => 0,
    environ_sizes_get: none,
    environ_get: () => 0,
    clock_time_get(clock, _, at) {
      const now = clock === 0 ? Date.now() : performance.now();
      view().setBigUint64(at, BigInt(Math.round(now * 1e6)), true);
      return 0;
    },
    random_get(at, length) {
      for (let done = 0; done < length; done += 65536) {
        const size = Math.min(65536, length - done);
        crypto.getRandomValues(new Uint8Array(memory.buffer, at + done, size));
      }
      return 0;
    },
    fd_read(fd, list, count, at) {
      const file = open.get(fd);
      if (file) {
        return each(list, count, at, (piece) => {
          const size = file.on.read(file.at, piece);
          file.at += size;
          return size;
        });
      }
      if (fd !== 0) return NOTHING_LEFT;
      // Only when there is nothing left it waits for the next line.
      if (!input.length) input = take() ?? input;
      return each(list, count, at, (piece) => {
        const part = input.subarray(0, piece.length);
        piece.set(part);
        input = input.subarray(part.length);
        return part.length;
      });
    },
    fd_write(fd, list, count, at) {
      const file = open.get(fd);
      if (!file && !written[fd]) return NOTHING_LEFT;
      each(list, count, at, (piece) => {
        if (file) file.at += file.on.write(file.at, piece);
        else written[fd].push(piece.slice());
        return piece.length;
      });
      if (file) changed.add(file.path);
      else if (fd === 1 && written[1].at(-1)?.at(-1) === 10) {
        const out = [...changed].map((path) => [path, contents(files.get(path))]);
        answered({ answer: joined(written[1]), said: joined(written[2]), files: out, bytes: memory.buffer.byteLength });
        [written[1], written[2], changed] = [[], [], new Set()];
      }
      return 0;
    },
    fd_seek(fd, offset, from, at) {
      const file = open.get(fd);
      if (!file) return fd <= ROOT ? NO_SEEK : NOTHING_LEFT;
      const to = [0, file.at, file.on.size][from] + Number(offset);
      if (!(to >= 0)) return INVALID;
      file.at = to;
      view().setBigUint64(at, BigInt(to), true);
      return 0;
    },
    fd_fdstat_get(fd, at) {
      if (fd > ROOT && !open.has(fd)) return NOTHING_LEFT;
      new Uint8Array(memory.buffer, at, 24).fill(0);
      // A file, a folder, or a character device, which cannot seek.
      view().setUint8(at, open.has(fd) ? 4 : fd === ROOT ? 3 : 2);
      const all = 0x1fffffffn;
      view().setBigUint64(at + 8, fd < ROOT ? 0x4an : all, true); // It may be read and written.
      view().setBigUint64(at + 16, fd < ROOT ? 0n : all, true);
      return 0;
    },
    fd_filestat_get(fd, at) {
      if (!open.has(fd)) return NOTHING_LEFT;
      new Uint8Array(memory.buffer, at, 64).fill(0);
      view().setUint8(at + 16, 4);
      view().setBigUint64(at + 32, BigInt(open.get(fd).on.size), true);
      return 0;
    },
    fd_close: (fd) => (open.delete(fd) || fd <= ROOT ? 0 : NOTHING_LEFT),
    fd_prestat_get(fd, at) {
      if (fd !== ROOT) return NOTHING_LEFT;
      view().setUint32(at, 0, true);
      view().setUint32(at + 4, 1, true); // The length of its name.
      return 0;
    },
    fd_prestat_dir_name(fd, at) {
      if (fd !== ROOT) return NOTHING_LEFT;
      view().setUint8(at, 47); // A slash.
      return 0;
    },
    path_open(folder, _, name, length, how, rights, more, flags, at) {
      if (folder !== ROOT) return NOTHING_LEFT;
      const path = "/" + new TextDecoder().decode(new Uint8Array(memory.buffer, name, length).slice()).replace(/^\/+/, "");
      if (how & CREATE ? !files.has(path) || how & TRUNCATE : false) {
        files.set(path, new File());
        changed.add(path);
      }
      if (!files.has(path)) return NO_FILE;
      let fd = ROOT + 1;
      while (open.has(fd)) fd++;
      open.set(fd, { on: files.get(path), path, at: 0 });
      view().setUint32(at, fd, true);
      return 0;
    },
    proc_exit(code) {
      throw new Exit(code);
    },
  };
  // What else a program asks for is there and does nothing. An Emscripten build has a few of these.
  const imports = {};
  for (const { module: from, name, kind } of WebAssembly.Module.imports(module)) {
    if (kind !== "function") throw new Error(`the adapter needs the ${kind} ${from}.${name}`);
    imports[from] ??= {};
    const known = from.startsWith("wasi_") && wasi[name];
    const refused = name.startsWith("__syscall") ? -NOT_HERE : from.startsWith("wasi_") ? NOT_HERE : 0;
    imports[from][name] = known || (() => refused);
  }
  const { exports } = new WebAssembly.Instance(module, imports);
  memory = exports.memory;
  let code = 0;
  let trap;
  try {
    exports._start();
  } catch (error) {
    if (error instanceof Exit) code = error.code;
    else [code, trap] = [134, String(error)];
  }
  // The memory of a WebAssembly program never shrinks, so this is the most that it had.
  return { answer: joined(written[1]), said: joined(written[2]), files: [], code, trap, bytes: memory.buffer.byteLength };
}

/** Put a file that came with a request where the program looks for it. */
export const store = (files, path, bytes) => files.set(path, new File(bytes));

const contents = (file) => file.bytes.slice(0, file.size);

export function joined(parts) {
  const all = new Uint8Array(parts.reduce((n, part) => n + part.length, 0));
  let at = 0;
  for (const part of parts) {
    all.set(part, at);
    at += part.length;
  }
  return all;
}
