# WebAssembly builds

A kernel that runs in a browser is compiled for WebAssembly. Does it still give the same answers there, and what does it cost? One
command builds each kernel both ways and compares them:

```sh
python3 -B tools/kernel.py wasm                                      # every kernel, on every generated set, in Node, Chrome and Firefox
python3 -B tools/kernel.py wasm springrep --hosts node --pools boundary
```

## How it works

- **The same adapter, compiled again.** It is the program that also runs on the desktop, so nothing but the build differs. It reads a
  request from its standard input and writes the answer to its standard output, through [WASI](https://wasi.dev), a small set of system
  calls that [one script](../tools/wasm/host.mjs) provides in Node and in the browser. It gets a clock and random numbers besides, and no files but those that a request names.
- **A real browser.** [`serve.mjs`](../tools/wasm/serve.mjs) opens a page in it, without a window. LupaBench asks for one case after another as it
  always does, and the page answers.
- **Compiled once, as in an application.** Every case then gets a thread and a memory of its own, so none finds anything that an earlier one left. A
  case whose time is up is stopped, and a crash ends only that case.
- **A program can stay for a whole [job](jobs.md).** It then waits in its thread for the next request, and keeps its part. The files that a request names go with it into memory, and the
  file that it asks for comes back. When the job ends or gives up, so does the program.
- **All generated sets**: [Precision](suites.md), [boundary cases](campaigns.md), versions 2 and 3, [requests that must be refused](must-refuse.md), also of live parts, 1,000 Synthetic
  cases and the [larger parts](larger-parts.md). No found files yet. Whole jobs with STEP files run in the [trial](trial.md).

A case is listed when its verdict or its grade is another one than on the desktop. For the others the report says how far apart the volumes and the areas are.

## The builds

`wasm` in `kernels.toml` says how a kernel is built for WebAssembly:

| Key | Meaning |
|---|---|
| `build` | Like the other `build`: a script that runs in the checkout of the kernel |
| `adapter` | The program that is tested. It has no file translators, so that the sizes of different kernels compare |
| `translators` | The same program with a reader and a writer of STEP files. Here only its size is used. The [trial](trial.md) runs it |

| Kernel | Built with |
|---|---|
| Remus | The settings of the package that Remus ships for browsers. Remus leaves one operation out there, fillets whose runs meet in a mitre, and its adapter does not compile without it unless it has the feature `step`. So the build gives a copy of an adapter without that feature a [small patch](../tools/remus/wasm.patch), which refuses that operation |
| springrep | Rust's usual release build, and `wasm-opt -O3` |
| Open CASCADE | Emscripten, which Open CASCADE supports. Two of its files are [compiled a little differently](../tools/occt/wasm-compiler.sh), because the compiler makes an invalid program of them. Only the reader of STEP files uses these two |

## Times, memory and size

- **Time** is that of one request, without compiling the program. On the desktop it includes starting the adapter, a millisecond or two.
- **Start** is the time to compile the program in Node or the browser, and on the desktop the time of a request that does nothing.
- **Memory** is all that the program had at the end. The memory of a WebAssembly program never shrinks, so that is its peak. The browser itself is not counted. On
  the desktop it is the peak of the whole process.
- The parts, the turns and the interval are those of the [speed check](speed-and-memory.md#how-it-measures).

## What it needs

- [What the kernels need](kernels.md#run-one), and Node, Google Chrome and Firefox. `--hosts` chooses some of them.
- About 11 GB of free memory for all sets. A few requests take 2 GB each and several run at once: some of the larger parts, for example.
- Emscripten, which the build scripts install in `.lupabench` and nowhere else. It takes 1.6 GB.
- For Rust kernels the target `wasm32-wasip1`, which the scripts add to the toolchain of the kernel.

The results are in `results/wasm`. All parts are generated here, so they may be shared.

## What it does not show

- **Threads.** Each program runs on one thread, as on the desktop.
- **Phones, and Safari.**
- **The package that a kernel ships.** Its interface for JavaScript is not tested, only the kernel behind it. Remus's package has a faster way
  to multiply and add in one step, which this build cannot use. It gives the same numbers, later.
- **Edits, files and cancelling.** The [trial](trial.md) shows them.
