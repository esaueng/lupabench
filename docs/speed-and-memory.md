# Speed and memory

This check says whether a kernel got slower or needs more memory than an older build of it:

```sh
python3 -B tools/kernel.py speed remus                                                     # the newest main against the pinned build
python3 -B tools/kernel.py speed remus --source ../remus --ref my-work --against main      # a commit of your own against main
```

`speed` in [`kernels.toml`](kernels.md) names the older build. [Comparing two builds](change-report.md) with `run --against` ends with
the same check, on the pools of that run.

## How it measures

- **Both builds in turns, on the same machine.** Times from two separate runs say little: on a busy machine the same build took three
  to five times as long. So each part is built once by one build and once by the other, nine rounds long, and the build that goes first
  changes each time.
- **100 parts, the same ones every time.** They come from `precision`, `boundary` and `features` (the [quick part](quick-check.md) of
  each) and from the DeepCAD sample. They are spread evenly over four sizes: up to 6 faces, 7 to 20, 21 to 100, and more. Only parts
  that both builds get right count, so a kernel cannot win time with wrong work. If one of them fails now, the next one takes its place.
- **LupaBench measures the whole request**, from the start of the adapter to its end: the time, the CPU time and the highest memory
  use. That includes starting the program and writing the answer. If an adapter starts more programs, the memory is that of the largest
  one. The time that the kernel gives itself is shown beside it and decides nothing.

Requests that must be refused, found files and [larger parts](larger-parts.md) are not timed. The first take no time worth measuring,
and the others take too long. Larger parts have a table of their own.

## When it fails

For each size, and for all parts together, a round gives one number: how much more time or memory the later build needed. The nine
numbers give a middle and a 95% interval.

| The interval | Answer | Fails |
|---|---|---|
| Is above +10% as a whole | Slower, or more memory | Yes |
| Has +10% inside | Cannot tell | No |
| Is below +10% | The same, not slower, or faster | No |

- **The interval leaves out the lowest and the highest round.** Its ends are then the second lowest and the second highest of nine,
  which hold the true value 96 times in 100, however the noise is spread. One slow moment changes nothing.
- **CPU time fails nothing.** A kernel that uses more cores at once needs more of it in less time.
- **It also fails when it cannot measure**: when a build breaks or needs more than a minute for one part, or when fewer than 100 parts
  are right in both. `run --against` takes as many as its pools have, and fails when there is none.
- **"Cannot tell" is no all-clear.** Run it again on a quiet machine, or with more rounds (`tools/speed.py --rounds 20`).

The report also has the typical, the slow (95th percentile) and the slowest part of each size, the largest memory, the size of the
adapter's file with and without gzip, and up to five single parts that are slower in every round, by a quarter and by 5 ms at least.

## The older build

- **It is a fixed commit and no branch.** Against yesterday's build, a kernel could get 9% slower every day and never fail.
- **Move it like a baseline.** When a kernel gets faster, name the faster commit, or the gain can be lost unnoticed. When a slower
  build is accepted, name that one, with the reason in the pull request.
- **It is built once.** Its adapter stays in `.lupabench/.kept`. That is one file, so it has to run
  from another folder.
- **A kernel without `speed` is not compared**, and neither is a build with itself. A kernel that follows a release
  needs it only when it moves to the next one. Name the old release's commit then.

## How sure it is

Measured with 100 parts of three kernels, on two kinds of machine: a hosted one, and a desktop computer that was busy with
up to nine such comparisons at once.

**A build compared with itself never failed.** The changes are the largest false ones of any size.

| Machine | Runs | Failed | Time | Memory | Runs with a "Cannot tell" |
|---|---:|---:|---:|---:|---:|
| Hosted | 40 | 0 | 5.2% | 0.4% | 1 |
| A desktop computer, busy | 63 | 0 | 4.2% | 0.8% | 8 |

**Planted on purpose:** a small program ran the adapter and then waited for a part of its time, or used that much more memory.

| Planted | Hosted | Busy |
|---|---|---|
| 12% slower | Caught | Caught or cannot tell |
| 15%, 20% and 30% slower | Caught | Caught |
| 12%, 15% and 20% more memory | Caught | Caught |

So a change of 15% is caught, and one between 10% and 15% may be. A single slower part shows up only when it moves its whole
group by that much, or in the list of single parts.

## What it leaves out

- **Slow growth inside a large part.** The largest parts here have a few hundred faces. [Larger parts](larger-parts.md) shows how time and
  memory grow with up to 1,000 holes.
- **Memory that is never given back.** Each request is a program of its own, so nothing can pile up.
- **Whether one kernel is faster than another.** [Compare kernels](compare-kernels.md#speed) measures that in the same way.
- **How large a kernel is without its file translators.** The [WebAssembly builds](webassembly.md) show that.
