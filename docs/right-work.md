# Right work

Does the judge accept right work, whatever it looks like? And does each limit sit where it should?
`tools/right_work.py` answers both. This is [test 2](roadmap.md#what-makes-it-good) of the benchmark, and the
counterpart of the [planted mistakes](planted-mistakes.md). Every change to LupaBench runs it on 20 parts for each
form. The results below come from 200.

A judge that is too strict is as useless as one that is too kind: a kernel would be marked down for the way it writes
a part, and its developers would chase mistakes that are none.

## How it works

The same wrapper as for the planted mistakes sits between LupaBench and the adapter. It asks the kernel for the part in
another form, or changes the part that comes back. The judge and the kernel are not told.

- **Other forms.** Each is the right part, written in another way that the [protocol](protocol.md#the-body) allows.
  Each has to be graded `right`. A form that changes nothing in a part does not count there.
- **Limits.** The part is made wrong by 1% less than a limit allows, and then by 1% more. The first has to get the
  better grade and the second the worse one, and the check in question has to be the reason. All else stays right.
- Each part is also judged as the kernel returns it, and has to be `right`. Otherwise its other forms prove nothing.
- In the sets with a formula, a changed part comes with the volume, area and box of the design. A kernel may measure its own
  splines badly, and that is not what is tested here.
- A part is left out when the kernel refuses it, when it has no room for the change, when the kernel measures even the plain
  part wrongly, or when its own volume says that it makes another part once a seam is somewhere else. `counts.json` says how many and why. Everything else counts against the judge.
- The tool tries more parts than it needs, because some have no room for a change. Every one that is judged counts.
- A form is tried on every part, because it can go wrong in one and not in the next. A limit is the same number
  everywhere, so it is tried on a quarter as many.

The twelve sets are the ones of the [planted mistakes](planted-mistakes.md#how-it-works).

## Results

At least 200 parts for each form and 50 for each side of a limit, with Open CASCADE 7.6.3, in December 2026. The full test of the first six sets took half an hour on 32 cores, and `larger` alone as long again. Most of that goes into the finer meshes that the judge
[asks for](kernel-numbers.md#how-it-works).

**Every part got the grade it had to get:** 24,927 in another form, 13,146 beside a limit and 5,362 as the kernel returned them.

| The right part, as | Graded `right` |
|---|---|
| Every face that a plane goes through in pieces | All |
| The seams of round faces somewhere else | All |
| Every face and edge written as a spline | All |
| A mesh four times as fine | All |
| The same mesh cut into other triangles, that share no vertex and of which some have no area | All |
| A mesh as far from the part as the protocol allows | All |
| A mesh in single precision | All |
| Every number, and every corner of every triangle, off by up to a billionth | All |

| Limit | 1% inside | 1% outside | Sets |
|---|---|---|---|
| Volume: a millionth | Right | Close | All |
| Volume: a thousandth | Close | Wrong | All |
| Area: a millionth | Right | Close | All |
| Area: a thousandth | Close | Wrong | All |
| Box: a millionth of the diagonal | Right | Close | All |
| Box: a thousandth of the diagonal | Close | Wrong | All but `pairs` |
| Surface: 2.5 deflections of the mesh, and a millionth of the diagonal | Right | Close | With a reference part |
| Stray void: a millionth of the volume | Right | Wrong | With a formula |
| Test point: at least one deflection of the mesh from a wall | Right | Wrong | With a formula |

- Of the larger parts only those with up to five holes are written as splines. Each further hole takes longer, and shows the same.
- The edits in `pairs` are made to blocks. They have no seams, and a finer mesh of a flat face is the same mesh.
- Some tries were left out: where there was no room for the void or the raised wall, where a finer mesh was the same one, and where the kernel itself refused the other form or called it invalid.

**The test notices when a limit moves.** Each limit in the table was made 3% wider in the judge and then 3% narrower, together
with those that share its number. (Of the first surface limit only the 2.5 deflections were changed.) Every time the tool failed, only at those limits and only on the side that had moved, in every
set that tries them. It also failed without the joining of corners, without the rule for triangles without area (both below),
and when another number of faces lowered the grade.

## What it found

The first run failed. The judge called right parts wrong for the way their mesh was written:

- **Minus zero.** A kernel that computes a coordinate from the other side writes `-0.0` in place of `0.0`. The judge took the
  two for different places and the mesh for an open one. That hit 28 of the first 30 parts.
- **The last digit.** Two faces can work out their shared corner separately and get numbers that differ in the last digit. That
  happens by itself in a part 12 metres from the origin, by 2 trillionths of a millimetre. The mesh counted as open.
- **A gap for a ray.** Between two such faces a ray can slip through, so a test point well inside the material counted as
  outside. That happened in 1 part of 200.
- **Triangles without area**, as at the pole of a sphere, counted as gaps.

What changed: a triangle without area is ignored, and corners in one place are joined. "One place" is a billionth of the mesh's
diagonal along each axis, a thousandth of the smallest clearance that a case may ask for. Only corners on open edges are joined,
so a closed mesh is judged as it came. And a group of corners is joined only when all of it is in one place, so a row of close
corners around a hole does not close the hole. The [planted mistakes](planted-mistakes.md) with a missing triangle or face are
all caught.

## Run it

```sh
sh tools/occt/build.sh /usr target/occt-reference --probes
python3 -B tools/right_work.py run --cli target/release/lupabench --adapter target/occt-probes \
  --parts 20 --output results/right-work
```

It fails when any part gets another grade than it has to, and names the family, the grade and the cause. `--sets` and
`--kinds` choose some of the tests. With `--parts 200` it is the whole test.

Any adapter works for the limits and for the forms that only change the mesh or the numbers. Split faces and splines
have to come from the kernel. The Open CASCADE adapter makes them when `options.form` asks for it. That is a hook for
this test and no part of the protocol.

The limits are written in the tool a second time on purpose. If the judge's limits move, the tool fails until somebody
changes both.

## Limits that only a unit test can isolate

Another check decides first when these are tried on a whole part. Tests in `src/judge.rs` and `tests/pairs.rs` try them
on either side:

| Limit | Value |
|---|---|
| The surface against that of a reference part, for the worse grade | A hundredth of the diagonal |
| Material samples that may disagree | None for a strict match, 1% for a loose one |
| Material samples that have to be decided | 256, and 64 of them in the material |
| The mesh against the reported volume | Two deflections times the area and a thousandth of the volume, at most a tenth |
| The mesh against the reported area | A tenth |
| The mesh against the reported box | Two deflections and a millionth of the diagonal |
| A point near a wall, beside a reference part | Undecided up to three deflections from the reference, missed beyond |

## What it does not show

- **Real files.** The parts are the simple ones of the generated pools. Files from other programs bring forms that
  nobody planned, such as gaps between faces and doubled edges. Those are [file problems](test-parts.md#h-files).
- **Wrong numbers from a kernel.** A kernel that measures a right part badly is still marked down. The report then says that
  [only the number is wrong](kernel-numbers.md).
- **Other machines.** Rounding differs between math libraries. [The same result twice](same-result.md) tests that.
