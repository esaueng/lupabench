# Compare kernels

One command runs several kernels on the same cases and puts the results side by side, one column for each:

```sh
python3 -B tools/kernel.py compare                                        # every kernel of kernels.toml, on every set
python3 -B tools/kernel.py compare remus springrep --pools boundary abc   # a choice of both
python3 -B tools/kernel.py compare remus@my-branch springrep              # another branch, tag or commit
```

It picks the version of each kernel first, all on one day, then builds them, and only then runs a case. The report names the
versions, the commits and the files that were left out.

## The sets

| Set | Judged by | Cases |
|---|---|---|
| `precision`, `boundary`, `features`, `richer` | Formulas and test points | All development cases |
| `synthetic` | Formulas and test points. A run of one kernel also uses a part by Open CASCADE, which would then mark its own work | 1,000 |
| [`larger`](larger-parts.md) | Formulas and test points | All development cases |
| `abc` | The STEP file of a part from ABC. The kernel builds the part from its history in DeepCAD | 1,000 |
| `abc-files` | The same kind of files. The kernel has to read them | 1,000 |
| `arcade`, `zero` | The STEP file, which the kernel has to read | 1,000 each |

- **DeepCAD is left out**, because its box says nothing about the inside of a part. So are the
  [requests that must be refused](must-refuse.md): they have no right part to compare.
- **Every kernel gets the same**: the same cases, the same time limit, the same tolerances. The run stops if the settings of two results differ.
- **What a kernel cannot do counts as `Not supported`**, and no case is taken out for it.

## Found files

Nobody knows the right answer to a found file, so a reader says what is in it. Today that is Open CASCADE 7.6.3.

- **The reader goes first.** Every answer it gives is recorded once, before any kernel runs, and all kernels are judged against that
  recording. So all of them are scored on the same list of files. The report has the digest of the recording, and the run stops if it changes.
- **Files without a usable reference have a row of their own.** Either the reader cannot read the file, or its part is not
  closed, or its numbers contradict [its own meshes](kernel-numbers.md). In `abc` there is a third reason: the history cannot make the part in the file.
- **Disputed files are scored for no kernel.** Two unrelated kernels made the same part, and the reference is another part. Then the
  reference may be the wrong one, or the history. Where volume, area and box agree to a millionth, the judge holds the part of one kernel to
  that of the other, as it does with a reference. Only parts that pass the strict limits are the same. A hole in another place is another part, and a
  part with an open mesh is wrong by itself.
- **The kernel of the reader is not ranked.** It is not run where reading the file is the whole task. In `abc` it builds
  the parts itself, so its results are shown and marked. They do not count for the best result.

### No kernel marks its own work

A kernel can only take a file out of the score, together with an unrelated one, and never decide a grade. Leave any kernel out, and no scored
grade changes. Some disputed files come back into the score, and the report says how many. A test does this for each kernel in turn.

## Reading the table

| Row | Meaning |
|---|---|
| Right, Close | Within the strict or only the loose [tolerances](design.md#the-oracle) |
| Wrong, and called valid | The dangerous one: nothing warns the user |
| Called invalid by the kernel | A part came back, and the kernel's own check says that it is broken, or cannot say that it is not. This is not a wrong answer. A second row says how many would be right otherwise, which changes no score |
| Refused, Not supported | No part, and the kernel says so |
| Crashed, Out of time | No part |

- **Each set says what its judge always notices**, from the [planted mistakes](planted-mistakes.md#results). A reference part alone sees much less than formulas and test points.
- **The cases in which the kernels differ** are grouped by what each kernel made of them, with the smallest case of each group. For found files there are counts only.
- **A set in which the best kernel has over 95% right is a guard.** It still shows what breaks, and no longer which kernel is best. The report names the
  families that are still open.
- **1,000 files are a sample.** A share can be off by up to 3 points, and small differences between kernels mean little.

## Speed

- 100 parts that all kernels get right, in turns, nine rounds long, as in the [speed check](speed-and-memory.md#how-it-measures) of two builds. They
  come from the sets in which a kernel builds the part itself.
- Every total is compared with that of the kernel that needs the least, with a 95% interval. If the interval includes 1, the two cannot be told apart.
- Larger parts are built alone, and the table shows the largest of each design.
- Times are of one machine, and of whole requests.

## What it needs

- What each kernel needs to build ([kernels](kernels.md#run-one)), and the independent reader: `sh tools/occt/build.sh /usr target/occt-reference`.
- `arcade` and `zero` need PyArrow, and `abc` needs `7z`. The command says what is missing before it builds anything.
- 3.9 GB for the archives of ABC, and 5 GB for DeepCAD, both only the first time. `baselines/abc-v1.sha256` pins what comes out of the first.
- **About two hours** for three kernels on a desktop computer with six jobs. Give it a memory limit on a machine that does other work. What has finished is used again, so a second run with the same programs goes on where
  the first one stopped. A changed case, setting, reference part, program or number of jobs makes a new run.

Everything is in `results/compare`: the ledger of each kernel and set, and for each comparison the text and `comparison.json` with every case.
**Keep that file private.** It names found files. The text does not, and may be shared.
If LupaBench fails, the command says only which file has its messages, because they may name a found file too.

## Results

None are published yet. The [roadmap](roadmap.md#what-makes-it-good) says what has to be true before that. The command writes them for you.

## What it does not say

- **Which kernel to choose.** Editing a part is not in here. The [trial](trial.md) has it.
- **How large a kernel is without its file translators.** The [WebAssembly builds](webassembly.md) are made both with and without a reader of STEP files.
- **Import by Open CASCADE.** That takes a reader that is related to no kernel here.
