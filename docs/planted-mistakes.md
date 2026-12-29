# Planted mistakes

Does the judge notice wrong work? `tools/mistakes.py` spoils a kernel's work on purpose and counts how often the
part is graded `wrong`. This is [test 1](roadmap.md#what-makes-it-good) of the benchmark. Every change to LupaBench runs
it on 20 parts for each mistake. The results below come from 200.

[Right work](right-work.md) is its counterpart: does the judge accept a right part, whatever it looks like?

It tests the judge and the test cases, not the kernel. The kernel in the middle only has to be right when nothing is
planted. Open CASCADE does that here.

## How it works

A small wrapper sits between LupaBench and the adapter. It either gives the kernel another history to build, or changes
the part that comes back. The judge and the kernel are not told.

- Every mistake is planted in 200 different parts and places. No part is used twice for the same mistake and size.
- A mistake counts as caught only when the part is graded [`wrong`](design.md#grades). `close` is a miss.
- For a wrong number the report also has to name what is wrong: the [shape or only the number](kernel-numbers.md#what-the-report-says).
- Every part that is used is also judged without a mistake, and has to be graded `right`. Otherwise a catch proves
  nothing. A part that the kernel itself refuses, or on which it is only `close`, is left out, and one that is graded `wrong` fails the run.
- When one direction would leave no part at all, the opposite one is planted. A void without room, or a spoiled part that the
  kernel cannot build or not within a minute, that crashes it or that it calls invalid itself, is replaced by the next one. A mistake that finds too few parts stops the run.

| Set | Parts | Answer |
|---|---|---|
| `precision`, `boundary`, `features`, `richer` | The four Precision pools | A formula and test points |
| `edits` | The [edited parts](campaigns.md#version-3-cases) of the version 3 pool. The kernel gets the steps that make such a part at once, so that a miss does not rest on how it edits. Only the edit done wrongly is a real edit | A formula and test points |
| `shapes` | The [drafts, sweeps, lofts, steps that end at a face and unequal chamfers](campaigns.md#version-3-cases) of the version 3 pool | A formula and test points |
| `corners` | The [fillets that meet, run into something or use up a face](campaigns.md#version-3-cases) of the version 3 pool | A formula and test points |
| `synthetic` | The Synthetic pool | A reference part and test points |
| `synthetic-formula` | The Synthetic pool, as a [comparison of kernels](compare-kernels.md) judges it | A formula and test points |
| `larger` | [Larger parts](larger-parts.md): plates with 10 holes and every shaft. More holes show nothing new here, and take minutes for each part | A formula and test points |
| `pairs` | The hand-written edits in `fixtures/pairs.json`, in many sizes, turns and places | A reference part and test points |
| `reference-only` | The Synthetic pool with its test points taken away, all but one | A reference part. This is how found files are scored |

## Results

200 parts for each mistake and size, with Open CASCADE 7.6.3, in December 2026:

| Mistake | Must be caught | precision | boundary | features | synthetic | pairs | reference-only | synthetic-formula | larger | richer | edits | shapes | corners |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A step left out | Always | all | all | all | all | all | all | all | all | all | all | all | all |
| The answer to another case | Always | all | all | all | all | all | all | all | all | all | all | all | all |
| The part from before the edit | Always | – | – | – | – | all | – | – | – | – | all | – | – |
| The edit done wrongly | Always | – | – | – | – | all | – | – | – | – | all | – | – |
| Done to another feature | Always | all | all | all | all | all | all | all | all | all | all | – | – |
| A join for a cut, or a cut for a join | Always | all | all | all | all | all | all | all | all | all | all | all | – |
| Mirrored | Always | all | all | all | all | – | all | all | – | all | all | all | all |
| Turned over | Always | all | all | all | all | – | all | all | – | all | all | all | all |
| A mesh with a triangle missing | Always | all | all | all | all | all | all | all | all | all | all | all | all |
| A mesh with a triangle turned | Always | all | all | all | all | all | all | all | all | all | all | all | all |
| A mesh with a face missing | Always | all | all | all | all | all | all | all | all | all | all | all | all |
| A copy left out | Always | – | – | – | – | – | – | – | – | all | – | all | – |
| Copied to the other side | Always | – | – | – | – | – | – | – | – | all | – | all | – |
| An open face left closed | Always | – | – | – | – | – | – | – | – | all | – | – | – |
| A wall rounded behind an inside corner | Always | – | – | – | – | – | – | – | – | all | – | – | – |
| A section left out, or its corners paired one place round | Always | – | – | – | – | – | – | – | – | – | – | all | – |
| A bend left sharp, a corner rounded, or a route that ends too early | Always | – | – | – | – | – | – | – | – | – | – | all | – |
| A draft the other way, about another plane, or with a wall left out | Always | – | – | – | – | – | – | – | – | – | – | all | – |
| Up to a face, with a flat end | Always | – | – | – | – | – | – | – | – | – | – | all | – |
| The two sides of an unequal chamfer swapped | Always | – | – | – | – | – | – | – | – | – | – | all | – |
| A corner rounded in another order, or with one of its edges left sharp | Always | – | – | – | – | – | – | – | – | – | – | – | all |
| Moved, by a share of its width | 25% | 5% | 5% | 5% | 5% | 5% | 25% | 5% | 5% | 5% | 5% | 5% | 5% |
| Too large or too small, by a share of its size | 10% | 5% | 5% | 5% | 5% | 10% | 50% | 5% | 5% | 5% | 5% | 5% | 5% |
| Too deep or too shallow, by a share of its depth | 10% | 1% | – | – | 1% | – | 1% | 1% | – | – | – | – | – |
| A loose piece, by a share of the volume | 0.1% | 0.001% | 0.001% | 0.001% | 0.001% | 0.001% | 0.1% | 0.001% | 0.001% | 0.001% | 0.001% | 0.001% | 0.001% |
| A closed void, by a share of the volume | 0.1% | 0.001% | 0.001% | 0.001% | 0.001% | 0.001% | 0.1% | 0.001% | 0.001% | 0.001% | 0.001% | 0.001% | 0.001% |
| The right part with a wrong volume | 0.1% | 0.1% | 0.1% | 0.1% | 0.1% | 0.001% | 0.1% | 0.1% | 0.1% | 0.1% | 0.1% | 0.1% | 0.1% |
| The right part with a wrong area | 0.1% | 0.1% | 0.1% | 0.1% | 0.1% | 0.001% | 0.1% | 0.1% | 0.1% | 0.1% | 0.1% | 0.1% | 0.1% |
| A wrong volume, with the numbers of the right part | 0.1% | 0.1% | 0.1% | 0.1% | 0.1% | 0.05% | 0.1% | 0.1% | 0.1% | 0.1% | 0.1% | 0.1% | 0.1% |
| Moved, with the numbers of the right part | 25% | 5% | 5% | 5% | 5% | 5% | 25% | 5% | 5% | 5% | 5% | 5% | 5% |
| Resized, with the numbers of the right part | 10% | 5% | 5% | 5% | 5% | 10% | 50% | 5% | 5% | 5% | 5% | 5% | 5% |

*all*: caught in all 200 parts. A size is the smallest one that was caught in all 200 parts, as were all larger ones.
–: the mistake cannot be made in these parts.

- **Every required mistake is caught, in every set that has test points.**
- **Nothing right was called wrong.** Every part that counts was graded `right` without a mistake.
- **Some parts of `richer` are not used.** Plates with more than 100 studs take minutes to mesh as finely as this test asks, and the kernel in the middle has to make a part right before a mistake in it proves anything.
  Most of `corners` was tested with another kernel than the rest. In 100 parts for each kind, every wrong corner, step left out, mirrored part, loose piece and broken mesh was caught, and moved and resized features from 5% on.
- **A feature of `corners` is moved by at most half its width.** Moved by all of it, nearly every part loses the edge that is rounded.
- **Without test points the judge sees much less.** A feature can move by a tenth of its width, or be a tenth too large,
  and still pass. That is the most a score on found files can promise. These parts are simple, and a small feature in a
  large part hides even better.
- **A wrong number is told from a wrong shape.** A volume or an area that is 0.1% off counts as a wrong number, and a part
  of the wrong size as a wrong shape, even when it reports the numbers of the right one. The judge learns that from
  [the meshes](kernel-numbers.md).

## What it found

The first run used the pools as they were, and failed. The checks worked, but there were too few test points, too far
from the walls, and nothing counted the pieces.

- In Precision, 33 of 40 features that were moved by a quarter of their width were graded right.
- In the `islands` family the slot could move by its whole width and still pass, every time.
- Small fillets and chamfers, and features 10% too large or too small, slipped through as well.
- A loose piece of 0.1% of the volume was only `close` in parts with a very thin wall.

What changed:

- **Points beside the walls.** Each feature now has points on both sides of its walls, all around it. They are half as
  far from the wall as it moves when the feature is 10% off. A typical Precision case went from 3 points to 13.
- **A count of closed surfaces.** The design says how many the part has: one for a solid, and one more for each further
  body or closed void. A wrong count is wrong work, however small the piece.

New parts are tested the same way before they are used. Among the first edited parts a wall that leans only a little could be mirrored, so that it leaned
the other way, and 7 of 200 such parts passed. Its test points now stand close enough to notice. In another
family a raised half of the top could stand off by half its width, and 4 of 200 passed. It now has points on both sides of that half. And of the parts
in which holes cross the way of an edit, 5 of 200 passed when a step, a pocket or a leaning hole was off by a tenth of its width, or one of them even by half. They now have points at every wall. A test that needs
no kernel holds every step of these parts to that: moved by a tenth of its width, or a tenth too large or too small, it must have a point on its wrong side.

Among the parts with drafts, sweeps, lofts and steps up to a face, a block or a lid could stand off by a quarter of its width in 1 to 4 of 200. They now have
points at every wall as well, and the same test holds them to it. There it also moves and resizes each section of a loft by itself.

The parts and their formulas are the same as before.

## Run it

```sh
sh tools/occt/build.sh /usr target/occt-reference --probes
# What CI runs: the sizes that must be caught and the published ones.
python3 -B tools/mistakes.py run --cli target/release/lupabench --adapter target/occt-probes \
  --parts 20 --output results/mistakes
```

It fails when a mistake that must be caught is missed, and names the families of parts that hid it. `--sets` and
`--mistakes` choose some of them. Any adapter works that builds all history versions correctly. It also builds the
reference parts. The 20 parts are the first of the 200, so a change can still break a later one. Run all 200 after a change to the judge.

`baselines/planted-mistakes.json` holds the published limits, and every run holds the judge to them. To publish smaller
ones, run every size on 200 parts. Together with the test of right work that took 52 minutes on 32 cores, in 27 groups of
which six ran at a time. `synthetic-formula` and `larger` add an hour and a half, nearly all of it for `larger`, `richer` adds about 40 minutes, `edits` a good hour, `shapes` a quarter of an hour, and `corners` another. A process can need three gigabytes of memory for a very fine mesh, so do not start more jobs than fit.

```sh
python3 -B tools/mistakes.py run --cli target/release/lupabench --adapter target/occt-probes \
  --parts 200 --every-size --output results/mistakes
python3 -B tools/mistakes.py publish results/mistakes/counts.json
```

With `--sets` and `--mistakes` the run can be split. `publish` takes the counts of all parts of it.

`publish` refuses a limit that is larger than the old one, a required mistake that was missed, and a run on fewer parts.

## What it does not show

- **Only these kinds of parts.** They are simple: a base with one feature or a pattern of holes, at times a second feature. New steps and designs plant their
  mistakes again before they are used ([test points](answers.md#test-points)).
- **Edits of a part that the kernel keeps.** The pairs are written by hand, and an edited part is made in one go. Mistakes in live edits, refusals, cancelled steps and saved files
  are planted in [jobs](jobs.md#does-the-judge-notice-wrong-work).
- **DeepCAD.** Its answer is a box, which catches nothing inside it.
