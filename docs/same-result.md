# The same result twice

Does a second run give the same result? And what changes when another machine does the work? `tools/repeat.py` answers
both. This is [test 3](roadmap.md#what-makes-it-good) of the benchmark. `tools/repeat.sh` runs the generated pools and the
DeepCAD sample twice on one machine, and once on another.

Without this, nobody could tell a kernel that got worse from a benchmark that changed its mind.

## How it works

- **On one machine** the same build runs every case twice. No verdict and no grade may change. The tool also compares
  every other value in the ledger, apart from the times, and counts the cases in which one differs.
- **On another machine** a build from the same commit runs every case once. Here changes are allowed. Each one is
  listed with its cause.
- **To find the cause** the tool keeps every answer of the kernel and of the reference reader. Afterwards it hands the
  answers of the first machine to the judge on the second. The judge has to come to the same row, to the last digit. If it
  does not, the benchmark itself depends on the machine, and the run fails.
- Then it swaps the answers of one side: this kernel's answer with the other reader's answer, and the other way round.
  Whichever is enough to make the change is the cause. A kernel is not asked about a part without a usable reference, so
  sometimes an answer is missing. Then the report names the side that was needed and says that the other may have been
  needed too.
- A case that ran out of time is reported as that. It left no answer to judge, and neither does a crash.

DeepCAD and the STEP imports are third-party data, so their answers never leave the machine. There only the
verdicts are compared between machines, and the cause is not traced.

## Results

With one commit of one kernel, and one release of the reference reader.

### Twice on one machine

A PC with an x86-64 processor and Ubuntu 24.04's math library:

| Pool | Cases | Verdict or grade changed | Any other value changed |
|---|---:|---:|---:|
| Precision | 1,779 | 0 | 0 |
| Boundary | 2,520 | 0 | 0 |
| Version 2 | 2,288 | 0 | 0 |
| Synthetic, all of it | 90,114 | 0 | 0 |
| ABC | 1,000 | 0 | 0 |
| ARCADE | 1,000 | 0 | 0 |
| Zero-to-CAD | 1,000 | 0 | 0 |

**99,701 cases, and not one digit differs.** The kernel uses threads and randomly ordered tables, so that was not a given.

The full tests of the judge, [planted mistakes](planted-mistakes.md) and [right work](right-work.md), were also run twice, with
200 parts each. Every count was the same.

### Between machines

The same commit was built and run on hosted machines. The first one is compared with the PC, the other two with an x86 server like
it:

| Machine | Generated cases | Grade changed | Any other value changed |
|---|---:|---:|---:|
| x86, AMD EPYC, Ubuntu 24.04 | 7,587 | 0 | 0 |
| ARM, Ubuntu 24.04 | 7,587 | 0 | 645 |
| Mac, Apple silicon, macOS 15 | 6,587 | 0 | 312 |

- **No grade of a generated case depends on the machine.** The judge also came to the same row for each of the 15,174 answers
  that it got again on the ARM machine, and for the 13,174 on the Mac.
- **On ARM every answer of the kernel was the same, to the last digit.** The 645 changes are in the Synthetic pool. The reader meshes
  its reference parts a little differently there. That moves a few test points in or out, and the distance between the surfaces by
  up to 0.00004 mm.
- **On the Mac the math library rounds differently.** Volumes and areas moved by up to 2 × 10⁻¹³ of their value.
- The ARM machine also read 2,000 STEP files, and no verdict changed.
- The x86 servers ran everything twice, and nothing differed. The ARM machine also passed the tests of the judge,
  [planted mistakes](planted-mistakes.md) and [right work](right-work.md), on 20 parts each.
- The reader is not built on the Mac. So the Synthetic pool, the imports and the tests of the judge did not run there.

### With another math library

The same commit of the kernel was built with musl, a C library whose math functions round differently, and run on the same PC:

| Pool | Cases | Verdict or grade changed | Any other value changed | Largest change of volume or area |
|---|---:|---:|---:|---:|
| Precision | 1,779 | 0 | 46 | 4 × 10⁻¹⁶ |
| Boundary | 2,520 | 0 | 226 | 4 × 10⁻¹³ |
| Version 2 | 2,288 | 0 | 187 | 2 × 10⁻¹³ |
| Synthetic, a sample | 2,000 | 0 | 198 | 3 × 10⁻¹⁶ |
| ABC | 1,000 | 0 | 103 | 2 × 10⁻¹³ |
| ARCADE | 1,000 | 0 | 216 | 4 × 10⁻¹¹ |
| Zero-to-CAD | 1,000 | 0 | 220 | 1.3 × 10⁻⁶ |

Even so, a part on the edge of what a kernel can do may change sides with the last digit. That says something about the
kernel, and it is why a [baseline](kernels.md#refresh-a-baseline) should only be compared with runs on the same kind of machine.

The math library of Ubuntu 26.04 gave the same digits as the one of 24.04 in the first four of these pools.

## What it found

**A time limit can decide a verdict**, when a case takes about as long as its limit allows. So the limit for imports is 30 minutes, and the
report counts the results that took over half of their time.

**Meshes finer than they had to be.** STEP imports were measured with a mesh accurate to a thousandth of a *millimetre*, whatever
the size of the part. Every other case gets a mesh accurate to a thousandth of the part's [scale](design.md#the-oracle). For a
part of 150 mm that is about 40 times as fine. Now imports have [the same rule](kernel-numbers.md#step-imports) as every other case. The runs on this page used the old one.

## Run it

```sh
python3 -B tools/kernel.py build remus --ref "$COMMIT"
kernel=$(python3 -B tools/kernel.py adapter remus)
for run in first second; do
  python3 -B tools/repeat.py run --cli target/release/lupabench --adapter "$kernel" \
    --source "remus@$COMMIT" --output "results/$run" -- --suite cache/features
done
python3 -B tools/repeat.py compare results/first results/second --same-machine --output results/twice
```

The options after `--` select the cases, as for `lupabench run`. `--reference-adapter` adds the reader for a pool that
needs one. For another machine, copy the folder of the first run there and let the judge of that machine look for causes:

```sh
python3 -B tools/repeat.py compare results/first results/other --cli target/release/lupabench \
  --output results/machines -- --suite cache/features
```

`tools/repeat.sh KERNEL here` does this for every pool of a [listed kernel](kernels.md), and `tools/repeat.sh KERNEL elsewhere FOLDER` on the other machine. `IMPORTS=true` adds the STEP files.

`compare` also takes two ledgers, or a baseline in place of either. Of a baseline it reads only the verdicts. To compare two
builds, use the [change report](change-report.md).

## What it does not show

- **Another build.** Two compilers, or two sets of compiler options, may give two results. Only the operating system, its math
  library and the processor were varied.
- **A busy machine.** Apart from the time limit nothing depends on speed, but a machine that runs out of memory makes a
  kernel crash.
- **Speed.** Times differ between any two runs. [Speed and memory](speed-and-memory.md) measures them.
