# Roadmap

LupaBench is a benchmark for solid modelling kernels. It answers one question: **can this kernel do real
CAD work, and can its answers be trusted?** It has two uses:

- **While a kernel is being developed:** did this change make it better or worse, and where?
- **Beside other kernels:** how does it do on the same parts, under the same rules?

It belongs to no kernel. Any kernel can be tested through a small [adapter](protocol.md), and none gets
special treatment. This page says what makes the benchmark good, what its rules are, and what comes next.

- [Test parts](test-parts.md) lists the features, difficult spots, edits and file problems to cover.
- [Right answers](answers.md) says where the answer for a part comes from.
- [Campaigns](campaigns.md) and [suites](suites.md) describe what runs today. [Kernels](kernels.md) says how to add a kernel and run it.

## What makes it good

Ten things have to be true. Each has a test, and a release of the benchmark publishes the results.
**No comparison of kernels on a set is published until 1 to 5 pass on that set.** None has been published yet.

| # | The benchmark | Test |
|---|---|---|
| 1 | Catches wrong work | Every [planted mistake](#planted-mistakes) of the size that must be caught gets the expected grade, on 200 different parts and placements |
| 2 | Accepts right work | The same part in [another valid form](right-work.md) is graded Right. Work just inside a limit gets the better grade, and just outside it the worse one |
| 3 | Gives the same result twice | Two runs of one build on one machine give [the same verdict](same-result.md) for every case |
| 4 | Lets no kernel mark its own work | Every scored answer names its evidence. Take any one kernel away and settle again: an answer may become unsettled, and [no grade changes](answers.md#where-the-right-answers-come-from) |
| 5 | Treats every kernel alike | A new kernel needs an adapter and one entry in a list. No code, limit or workflow changes for it |
| 6 | Tells kernels apart | When the best kernel passes over 95% of a group, the group becomes a guard and harder cases are added |
| 7 | Covers what it claims | Every item that a set claims from [test parts](test-parts.md) is counted. Items that are not covered are listed beside the score |
| 8 | Is like real work | Kernels do about as well on generated files as on found ones. If they do far better, the set is too easy |
| 9 | Is quick enough to use | The [quick check](quick-check.md) takes under five minutes |
| 10 | Shows when a kernel is tuned to it | The gap between the open score and one on [hidden parts](answers.md#hidden-parts), with its 95% interval |

**Not every set can catch every mistake.** It depends on what the right answer consists of. For test 1, a set has to
catch what this table says. Where that is less than everything, the limits stand beside each published comparison:

| Answer | Sets | Can catch |
|---|---|---|
| A formula and test points | Precision, boundary, version 2, version 3 | Every planted mistake |
| A reference part and test points | Synthetic, and every design | Every planted mistake |
| A reference part alone | ABC and other found files | Mistakes large enough to change the whole part. The [smallest ones it catches](planted-mistakes.md#results) belong beside every score on it |
| A box alone | DeepCAD | Nothing inside the box. It is a guard for one kernel and never compares kernels |

## The headline number

**Jobs completed:** the share of jobs that a kernel gets right from start to finish. A [job](jobs.md)
imports a part, edits it several times, exports it and reads it back. Every step is judged. One wrong
step fails the job.

These always stand beside it:

- **Wrong answers.** The share of cases where the kernel returned a bad part and called it good.
- **Capability scores**, one per group in [test parts](test-parts.md), to show where jobs fail.
- **Speed, memory and file size.**

Outcomes rank in this order, best first: right, refused, timeout, crash or wrong. An honest
refusal costs a point. A wrong answer costs trust, so it is never averaged into another score.

### What counts as right

| Grade | Meaning |
|---|---|
| **Right** | Volume, area, box, surface and material checks pass the strict limits, every [test point](answers.md#test-points) is right, and the kernel calls the part valid |
| **Close** | Every test point is right and the loose limits hold, but not the strict ones. It does not complete a job. It is counted apart and is not a wrong answer |
| **Wrong** | The kernel calls the part valid, and a test point is wrong or a loose limit fails |

A body that its own kernel calls invalid is not right, and is counted apart from wrong answers. A different
number of faces is reported and does not change the grade, because kernels may split a face differently. (The
[verdicts](design.md#verdicts) are stricter: there, it turns a match into a loose one.)

Loose limits are not enough on their own. The judge was once given a 100 × 100 × 1 mm plate
whose 1 mm hole should have moved and had not. It passed all 200 trials, 112 of them strictly. With two test
points, at the old and the new centre, it failed all 200, and the right part passed all 200.

## Everyday use

- **On every change to a kernel**, run the [quick check](quick-check.md) against the build before it. The
  [change report](change-report.md) says what got worse and what the failures have in common, and [cuts the smallest one down](cut-down.md).
- **Compare a kernel with itself.** Hold it to a [baseline](kernels.md#refresh-a-baseline) that changes only in a reviewed change. A
  case that gets worse needs a reason there. Refresh the baseline when cases improve, or they can fall back unnoticed.
- **Keep the grades beside the baseline.** A part that its kernel calls invalid and a wrong part that it calls valid
  are both a `mismatch`. When the first turns into the second, that is a new wrong answer, and the check fails.
- **Every bug found anywhere becomes an original case first**, [cut down](cut-down.md) to the steps that it takes. It then stays as a
  guard. Never copy a third-party file.
- **An adapter never treats a benchmark case differently** from any other part.
- **A score names three versions:** the set, the judge and the kernel build. Compare scores only when the first
  two are the same.
- **Rates on found files are only reported.** They never fail a run.

## Rules

1. **Same terms for every kernel.** One set of parts, limits, time budgets and checks. For each
   comparison, choose one day before any of its cases run, and use each kernel's newest release on that
   day. A kernel without releases uses its main branch on that day. Record the exact version. To update
   one kernel, update them all and run everything again. An operation that a kernel lacks counts as
   `unsupported-feature` in that group.
2. **No kernel marks its own work.** See [where answers come from](answers.md#where-the-right-answers-come-from).
   An adapter may combine a kernel's own public operations, such as deleting a hole and cutting a new
   one. An adapter may not repair a result or see the answer.
3. **No AI judges.** A model may write parts. It cannot set a verdict, change a tolerance, drop a
   failure or approve a baseline.
4. **Keep difficult parts.** A part that no kernel can build stays in the set as unsettled.
5. **Frozen versions.** A published set never changes. Corrections make a new version.
6. **Hidden parts stay hidden.** They are never used to choose or check a fix.
7. **Third-party data is never passed on.** Whoever runs ABC or DeepCAD downloads it from its publisher. A model, a history or a
   mesh is never shared.

## Planted mistakes

A small wrapper sits between LupaBench and any adapter, and spoils the work on purpose. It either changes the
request before the kernel sees it, or changes the answer afterwards. LupaBench then has to notice. The wrapper
needs no kernel code, and the judge does not know that it is there.

| Kind | Examples | Must be caught |
|---|---|---|
| Work not done | A step left out. The part from before the edit. The answer to the case before | Always |
| Work in the wrong place | Moved by its own width, by a quarter of it, and to another feature | From a quarter of the feature's width |
| Wrong size | A hole, pocket or fillet off by 50%, 10% and 1% | From 10% of the feature's size |
| Wrong side | Mirrored, turned over, a cut in place of a join | Always |
| Lost or extra material | A missing hole, a filled void, a small loose piece | Always for a feature, and from 0.1% of the volume for a loose piece |
| Wrong numbers | The right shape with a wrong volume. A wrong shape with the right volume | From 0.1% |
| Bad mesh | A gap, turned triangles, a missing face | Always |
| False confidence | A broken part that is called valid | Always, when the mesh shows it |

[Planted mistakes](planted-mistakes.md) has the results, what the first run found and how to run it.

- **The sizes are fixed before the test is run.** Otherwise a poor judge could publish a large size and pass.
- Then make each mistake smaller until the judge misses it, and publish that size too. A later judge may lower
  it and never raise it.
- Use different parts, places and turns, not one case many times. The judge picks its random points from the
  case's name, so a repeated case repeats them.

## One reference for every kernel

Imported files need a reader to say what is in them. If each kernel were scored with a different reader, each
would be scored on different files, because a file that the reader cannot use is left out. So:

- Fix the list of usable files and their reference parts before any kernel runs. Every kernel is
  scored on that list.
- The reader is not ranked on imported files until a reader unrelated to every kernel in the comparison has
  settled the same list. Today the reader is Open CASCADE.
- Files with no usable reference keep their own row.

This applies to found files only. [Jobs](jobs.md) on designs take their answers from the design, so every
kernel can be ranked on them.

## What comes next

- **More original designs**, from more kinds of real parts, with answers settled like those of the [first 20](designs.md).
- **Longer jobs on imported parts**, with files that have the problems of real ones.
- **Long sessions:** undo, references that survive a rebuild, tiny changes, and growth of time and memory.
- **A first release** with results for every connected kernel, once the ten tests above have been run.

## Left out on purpose

Rendering, drawings, tolerancing notes, simulation, assembly constraints, meshes as solid
models and lattice structures. They belong to an application or to a later project. Placed
copies of parts inside a STEP file are included, because import needs them.
