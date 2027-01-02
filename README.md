# lupabench

A real-part qualification suite for B-rep solid modelling kernels. It
replays real CAD modelling histories in the kernel under test and judges the
result against the B-rep that a reference kernel built from the same history,
so a kernel's score says how many real parts it reproduces, not how many
two-primitive cases it passes. It belongs to no kernel: any kernel can be
tested through an adapter, during its development and beside others.

**Status:** experimental. No results of any kernel are published yet ([why](docs/roadmap.md#what-makes-it-good)). [Qualification suites](docs/suites.md) describes
Precision, Synthetic and External import runs, sharding and optional offline
diagnostics. [Campaigns and trials](docs/campaigns.md) covers resumable runs,
round trips, dataset replay and advanced-operation probes. The [roadmap](docs/roadmap.md) has the rules and says what
comes next, with the [parts to cover](docs/test-parts.md) and [where the right answers come from](docs/answers.md).
See also the [original DeepCAD design](docs/design.md).

**Licence:** Apache-2.0 (see `LICENSE` and `NOTICE`).

**Data:** no third-party data is committed. Corpora are fetched into a local
cache outside version control, and test fixtures are synthetic.

## Use

```sh
cargo build --release
# Fetch DeepCAD's histories into a cache outside the repository (~4 GB unpacked).
target/release/lupabench fetch deepcad --cache ~/.cache/lupabench
# Replay 1,000 dev-split parts in a kernel through its adapter.
target/release/lupabench run \
  --corpus ~/.cache/lupabench/deepcad/data/cad_json \
  --adapter /path/to/kernel-adapter \
  --count 1000 --seed 1 --jobs 4 --output ~/lupabench-results/run1
# Gate a later run against a baseline.
target/release/lupabench baseline --ledger ~/lupabench-results/run1/ledger.json --output ~/lupabench-results/baseline.json
target/release/lupabench run … --baseline ~/lupabench-results/baseline.json
```

DeepCAD's histories come with only the bounding box of each part, so this run proves less than the
[suites](docs/suites.md) that compare the whole shape.

A kernel plugs in through an adapter: a program that answers one JSON
request on stdin with one JSON response on stdout
([`docs/protocol.md`](docs/protocol.md)). lupabench depends on no kernel.
`src/bin/lupabench-toy-adapter.rs` is a complete example with no kernel;
the Remus adapter lives in the Remus repository.

The held-out split (a fixed 10% of every corpus) is never run unless asked
for (`--split holdout`), and its cases never get repro bundles. That is a habit and no secret:
the [rule](docs/design.md#held-out-split) that picks them is public. Results
and repro bundles hold dataset content:
keep them out of version control.

## Kernels

`kernels.toml` lists kernels that can be tested: where the source is, how to build
the adapter, and which pools it can run. One command runs any of them, on Linux. The Synthetic pool also needs an
independent reader, which the first line builds from the packages that [suites](docs/suites.md) names:

```sh
sh tools/occt/build.sh /usr target/occt-reference
python3 -B tools/kernel.py run remus
```

[Kernels](docs/kernels.md) says how to add one. To see what a change to a kernel
does, compare two of its builds ([change report](docs/change-report.md)):

```sh
python3 -B tools/kernel.py run remus --ref my-branch --against main
```

Add `--quick` to this line to run a fixed part of the generated cases in minutes, without the reader
([quick check](docs/quick-check.md)). To put all kernels side by side on the same
cases ([compare kernels](docs/compare-kernels.md)):

```sh
python3 -B tools/kernel.py compare
```

Kernels also run in browsers. This compares the WebAssembly build of each with its
desktop build ([WebAssembly builds](docs/webassembly.md)):

```sh
python3 -B tools/kernel.py wasm
```

This takes [20 real parts](docs/designs.md) from the first save to the last in each kernel, on the desktop
and in browsers ([trial](docs/trial.md)):

```sh
python3 -B tools/kernel.py trial
```

## Results

This repository holds no results of a kernel, no baseline of one and no scheduled run of one. Its checks test the benchmark itself.
Keep your own results and [baselines](docs/kernels.md#refresh-a-baseline) in your own copy, and [never where third-party data
could be read](docs/campaigns.md#all-pools-of-a-kernel).

`tools/public_only.py` checks that on every push: no result beside the name of a kernel, no case of DeepCAD, and every file listed in
`tools/files.txt`. After adding or removing a file, run `git add` and `python3 tools/public_only.py --list`. `tools/pre-push` runs the
same check before a push leaves your machine, and says how to switch that on.

## Layout

| Path | What |
|---|---|
| `src/deepcad.rs` | DeepCAD JSON → neutral history |
| `src/history.rs` | The neutral history format, region merging, kernel-free bounds |
| `src/protocol.rs` | The adapter protocol and the subprocess runner |
| `src/judge.rs` | Verdicts, tolerances, the oracle |
| `src/measure.rs` | Volume and area from the meshes alone, with their accuracy |
| `src/mesh.rs` | Mesh distance, ray-parity classification, sampling |
| `src/ledger.rs` | Ledger, scoring, Markdown, baselines, and what counts as worse |
| `src/corpus.rs` | Listing, held-out split, selection, fetchers |
| `src/case.rs` | One case end to end |
| `src/job.rs` | One job end to end, `lupabench.job/1` |
| `fixtures/deepcad/synthetic/` | Synthetic cases in DeepCAD's format, written for this repository |
| `docs/roadmap.md` | What makes the benchmark good, everyday use, the rules, and what comes next |
| `docs/test-parts.md` | Every feature, difficult spot, edit and file problem to cover |
| `docs/planted-mistakes.md` | What wrong work the judge catches, and how that is tested |
| `docs/right-work.md` | What right work the judge accepts, and where its limits sit |
| `docs/kernel-numbers.md` | Whether a kernel's own volume, area and box are true, and how accurately that is known |
| `docs/must-refuse.md` | Requests that no part can answer, and who refuses them |
| `docs/jobs.md` | Whole jobs: a part is opened, edited step by step and saved, and has to be right after every step |
| `docs/design-edits.md` | Jobs on the real parts: one edit, or ten in a row, with a settled answer after each |
| `docs/start-files.md` | STEP files for jobs to start from: every kernel saves each part, and every other kernel reads it |
| `docs/trial.md` | 20 real parts from the first save to the last, in every kernel that takes jobs, on the desktop and in a browser |
| `docs/same-result.md` | Whether a second run agrees, and what changes on another machine |
| `docs/answers.md` | Where the right answer for a part comes from |
| `docs/design-format.md` | How a part is written with named dimensions and edits, `lupabench.design/1` |
| `docs/designs.md` | The real parts in `designs/`, what they are, and how their answers are settled |
| `docs/evidence.md` | What these answers rest on, without each kernel in turn, and the cause of each result that is not right |
| `docs/recipe-checker.md` | Is a compiled part the one its design describes? Worked out with no kernel |
| `docs/design.md` | Design, licences, oracle, risks |
| `docs/protocol.md` | The adapter protocol and history format |
| `docs/kernels.md` | The kernel list: adding a kernel, running one, keeping a baseline |
| `docs/compare-kernels.md` | Several kernels on the same cases: results, speed, and where they differ |
| `docs/webassembly.md` | A kernel in Node, Chrome and Firefox: other verdicts than on the desktop, times, memory and file size |
| `docs/change-report.md` | What changed between two builds: cases, causes, the command to run a failure again, and speed |
| `docs/cut-down.md` | How a failing part is cut down to the few steps that its failure takes |
| `docs/larger-parts.md` | Plates with up to 1,000 holes and shafts with up to 30: how a kernel's time and memory grow |
| `docs/speed-and-memory.md` | When a build counts as slower or as needing more memory, and how sure that is |
| `docs/quick-check.md` | The quick check: what is in it, what it misses and how long it takes |
| `docs/campaigns.md` | Campaigns, boundary cases, exchange trials and diagnostics |
| `kernels.toml` | The kernels that can be tested |
| `tools/` | Generators, campaign runner and offline diagnostics (Python) |
| `tools/occt/` | Open CASCADE: the optional reference and probe programs, and the adapter of the kernel under test |
| `tools/springrep/` | The adapter of the springrep kernel |
| `tools/remus/` | Examples to build inside a separate Remus checkout |
| `baselines/` | The digests of generated and imported pools, and the sizes of planted mistakes that must be caught |
| `.github/workflows/` | The tests of the benchmark itself, and a check of what each commit gives away |

DeepCAD fetches require `curl`, `tar`, and `shasum` (SHA-256). The first fetch
uses authenticated HTTPS with HTTPS-only redirects; curl configuration files
are disabled. Completed archives and a local SHA-256 receipt live under
`deepcad/https-v1`. Legacy HTTP archives and extracted trees are never reused.
Each fetch verifies the archived bytes and re-extracts them, including offline
fetches, before replacing `deepcad/data`. Interrupted downloads do not become
cache entries. If a process is killed, confirm no fetch is running before
removing its leftover `deepcad/.fetch-in-progress` staging directory.

The cache and receipt must be writable only by trusted users: a receipt detects
corruption, but cannot authenticate a cache whose archive and receipt were both
maliciously replaced. TLS authenticates the origin; it does not protect against
a compromised origin. To pin an independently verified archive, set
`LUPABENCH_DEEPCAD_SHA256` to its 64-digit hexadecimal SHA-256. No authoritative
upstream digest is bundled; an ETag or a digest computed from an untrusted
legacy archive is not a substitute.
