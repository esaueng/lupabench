# Kernels

`kernels.toml` lists every kernel that LupaBench tests. One command fetches a kernel, builds its adapter, runs its pools
and compares each result with what the entry asks for. The `synthetic` pool also needs an independent reader, which the first line
builds from the packages that [suites](suites.md#local-setup) names:

```sh
sh tools/occt/build.sh /usr target/occt-reference
python3 -B tools/kernel.py run remus
```

No limit and no script that runs or judges a pool names a kernel, so none of them changes for a new one. Only the tests on
every change name the adapters that are kept here.

## Add a kernel

1. **Write an adapter.** It is a program that answers one JSON request with one JSON response ([protocol](protocol.md)).
   Keep it in the repository of the kernel. If that is not yours, keep it here in `tools/`.
   `src/bin/lupabench-toy-adapter.rs` is a complete example without a kernel, and `tests/adapters.py` tests an adapter.
2. **Add an entry.** Hold every pool to `"report"` at first, because there is no baseline yet:

   ```toml
   [mykernel]
   source = "https://github.com/me/mykernel"
   ref = "main"
   build = "cargo build --release --locked -p mykernel-adapter"
   adapter = "target/release/mykernel-adapter"

   [mykernel.pools]
   precision = "report"
   features = "report"
   ```

3. **Run it**, and keep its verdicts as the first baseline, in your own copy of this repository. Then name that file in the entry. See
   [Refresh a baseline](#refresh-a-baseline).

| Key | Meaning |
|---|---|
| `source` | The git repository, as an address that needs no password |
| `ref` | The branch or tag to test. An adapter that is kept here follows one release, so name that release |
| `build` | Bash commands that build the adapter, run in the root of the source. They bring whatever a plain Linux machine with Rust and a C++ compiler lacks, and end at the first one that fails. The source is in `.lupabench/KERNEL`, so `../../tools` is the folder of this repository. Use the source in which they run and never that path, because a comparison has a second one in `.lupabench/KERNEL.before` |
| `adapter` | Where the build leaves the adapter, inside the source. One program, without spaces in its path |
| `speed` | Optional: the whole commit of an older build. `kernel.py speed` holds the kernel's [speed and memory](speed-and-memory.md) to it |
| `wasm` | Optional: how to build the adapter for WebAssembly, and where it ends up. See [WebAssembly builds](webassembly.md#the-builds) |
| `pools` | The pools to run, and how each is held. A pool that is left out never runs for this kernel |

## The kernels in the list

| Kernel | Tested | Adapter | Pools |
|---|---|---|---|
| Remus | The newest `main` | In the [Remus repository](https://github.com/esaueng/remus), `tools/lupabench-adapter` | All |
| springrep | Release 2.6.1 | Here, `tools/springrep` | All |
| Open CASCADE | Release 8.0.2 | Here, `tools/occt` | Only those that need no reference files |

- **Every kernel answers for itself.** An adapter passes on the kernel's own volume, area, box, mesh and validity, and
  repairs nothing. Selecting edges as the [protocol](protocol.md#fillet-and-chamfer) asks is the adapter's work, because no
  kernel does it that way. So is the [order](protocol.md#where-edges-end-and-meet) of convex and hollow edges that meet.
- **springrep and Open CASCADE have releases, and Remus has none.** So the first two are tested at their newest release and
  Remus at its main branch ([rule 1](roadmap.md#rules)). For a newer release, change `ref`, the adapter if it no longer
  builds, and `speed` to the commit of the release before.
- **Open CASCADE has two parts to play.** Version 7.6.3, which Ubuntu brings, reads the reference files. The kernel under
  test is built from the source of its newest release. In `synthetic`, `arcade` and `zero` it would be compared with
  itself, so it does not run them. A [comparison of kernels](compare-kernels.md) judges
  `synthetic` without the reader, so it runs there. Building it needs CMake and
  takes up to an hour. Nearly half of that goes into reading and writing STEP files, which a [job](jobs.md) needs.
- **The two adapters that are kept here do [jobs](jobs.md).** They edit a part that they keep. `kernel.py trial` runs the jobs of the [trial](trial.md), and `kernel.py files` shows which kernel can read [the files of which other one](start-files.md).
- **Two adapters are tested on every change**: springrep's with its release, and Open CASCADE's with the version that Ubuntu
  brings, because the newest takes too long to build.

The list here only says how to build a kernel and what it can run. It holds no kernel to a result, and no baseline of a kernel is in this repository.

## How a pool is held

| Value | The run fails when | For |
|---|---|---|
| `"strict"` | A result is not a strict match, or its part is not graded right | The generated pools |
| `"baselines/….json"` | A case is [worse](change-report.md#what-counts-as-worse) than in this file, or is missing | The generated pools and `deepcad` |
| `"report"` | Never. The rates are shown. Only the [quick check](quick-check.md) fails, because nothing says what broke | Every pool |

For the first two, the [change report](change-report.md) lists what is worse or better, with causes and with the command that
runs a failure again.

For all three, the run also fails when a pool cannot be prepared, no longer matches its pinned digest or does not finish. One failing pool
does not stop the others, and one wrong entry does not stop the other kernels.

| Pool | Cases | Group | Needs |
|---|---|---|---|
| `precision`, `boundary`, `features`, [`refusals`, `live`](must-refuse.md), [`richer`](campaigns.md#version-3-cases), [`larger`](larger-parts.md) | All | `generated` | Nothing |
| `synthetic` | 1,000, or all with `FULL=true` | `generated` | The independent reader |
| `deepcad` | 1,000, or `COUNT` | | 5 GB of disk, and a download the first time |
| `arcade`, `zero` | 1,000 each | `imports` | The independent reader, PyArrow, and a download the first time |

`arcade` and `zero` can only be a `"report"`: rates on found files never fail a run ([roadmap](roadmap.md#everyday-use)).
[Campaigns](campaigns.md) and [suites](suites.md) describe the pools.

A baseline of `deepcad` or `synthetic` is for their usual 1,000 cases. With another `COUNT`, and on `synthetic` with `FULL=true`, the comparison is
skipped and the run says so.

## Run one

```sh
python3 -B tools/kernel.py run remus                          # the generated pools, with the reader built as above
python3 -B tools/kernel.py run remus --quick --ref some-branch --against main # a fixed part of them, in minutes
python3 -B tools/kernel.py run remus --pools features deepcad # a choice of pools or groups
python3 -B tools/kernel.py run remus --ref some-branch        # another branch, tag or whole commit
python3 -B tools/kernel.py run remus --source ../remus --ref my-work
python3 -B tools/kernel.py run remus --source ../remus --ref my-work --against main
python3 -B tools/kernel.py speed remus                        # its speed and memory against an older build
```

The [quick check](quick-check.md) says what its part contains. The lines with `--against` compare two builds, and hold the first to the
second instead of to the baselines ([change report](change-report.md)).
The two lines with `--source` test a commit from your own checkout, before it is pushed. Work that is not committed is not tested, because
a result belongs to a commit.

- It needs Linux, Python 3.11, GNU `time` and what the kernel needs to build. If a chosen pool needs more, the command says
  what to install before it builds anything.
- The kernel is checked out in `.lupabench/KERNEL`, and the build that it is compared with in `.lupabench/KERNEL.before`. If something
  is changed there the command stops, and changes nothing.
- Results are in `results/KERNEL/BUILD/POOL`. `BUILD` starts with the commit. After an interruption the same command
  goes on where it stopped, except for DeepCAD, which starts again. Another build of the kernel or of LupaBench starts anew.
- Pools stay in `cache` and are used again as long as they match their pinned digest.

## Refresh a baseline

A baseline holds case ids and verdicts, and the grade of each part that is not right. The gate passes when a case improves, and
prints how many are better than the baseline. Refresh it then, or those cases can fall back unnoticed. Take it always from the same kind of machine,
because another [math library](same-result.md) can move a borderline case. Every whole run leaves a candidate for each pool that is not `"strict"`, except for the imports:

```sh
cp results/mykernel/BUILD/features/baseline-candidate.json baselines/mykernel-features-dev.json
```

Review the change like code. A case that gets worse needs a reason.
