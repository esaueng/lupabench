# Larger parts

Most parts in the other pools have fewer than ten steps. This pool shows what a kernel does as a part grows: plates with up to 1,000
holes, and shafts with up to 30 holes across them.

```sh
python3 -B tools/kernel.py run remus --pools larger
```

It is one of the generated pools, so a run of those includes it.

## What is in it

A **series** is one design with more and more holes, and nothing else changed.

| Family | Pattern | Holes | Cut |
|---|---|---|---|
| `drilled`, a plate | `square`: a quarter of the distance between two holes in radius | 10, 100, 400, 1,000 | One at a time, and all in one step |
| | `staggered`: every second row shifted, and little material between the holes | 10, 100, 400, 1,000 | One at a time, and all in one step |
| `crossed`, a shaft | `row`: all in one direction | 1, 3, 5, 10, 20, 30 | One at a time |
| | `seam`: all through the line where most kernels close the shaft's side | 1, 3, 5, 10, 20, 30 | One at a time |
| | `cross`: wide holes, in turns from two sides | 1, 3, 5, 10, 20, 30 | One at a time |
| | `spiral`: each turned a little further | 1, 3, 5, 10, 20, 30 | One at a time |

- **Each series comes in four settings**, as in the [boundary pool](campaigns.md#boundary-cases): tiny, in round sizes, large, and far
  from the origin. Only those in round sizes go all the way. The others stop at 100 holes and at 10 cross-holes, because a size does
  not change the work.
- **112 cases, of which 100 are development cases.** A series stays on one side of the split, and those in round sizes are all
  development cases.
- **The shaft in round sizes is 10 mm in radius with holes of 2 mm**, or 5 mm in `cross`.

## Where the right answers come from

- **Plates:** elementary geometry.
- **Shafts:** a hole through a cylinder has no elementary formula, but one with elliptic integrals. The arithmetic-geometric mean gives
  those to the last digits, from square roots alone, so every machine makes the same pool. A test integrates the same volumes and areas
  numerically: they agree to 12 digits.
- **Each hole has test points of its own**: 10 in a plate and 19 in a shaft. In a `square` plate with 1,000 holes one missing hole changes the volume by
  0.02%, and the loose limit would let that pass. Its points do not. A test leaves out, moves, resizes and shortens the holes one by one.
- **A single hole that is off by 5% of its width is caught**, whichever way it moved, and so is one that is 10% too large or too small. The
  [other pools](planted-mistakes.md#results) see about as much. A smaller shift can pass, because the points stand 2.5% of the width from
  the wall. It leaves the volume of a plate as it is, and hardly changes that of a shaft.

`baselines/generated-v1.sha256` pins the pool.

## What the report says

After the verdicts, `tools/growth.py` builds each part in round sizes again: alone, without the judge, up to three times. The table has the time
and the highest memory use of the whole request, for each number of holes and each pattern.

- **`close`** stands beside a part with a small error, such as a volume that is 0.1% low. **`wrong`** stands beside a wrong one. Its time counts for little.
- **The last step** says what more holes cost: "2.5× holes: 6.0× time" is a kernel that looks at all holes again for each new one.
- **Both ways of cutting a plate have one right answer.** The report compares what the kernel made of the two, in volume and number of faces,
  and names the plates that differ.
- **"In the run"** stands beside a time without a memory. All parts of the table together may take half an hour. What is not done by then
  has the time that it took in the run, where other parts were built beside it.
- Memory is that of the largest process, if an adapter starts more than one.
- The table fails nothing. A verdict fails the run, as in every pool. Times are of that machine.

A case may take 30 minutes here, so a slow kernel still gets a verdict. The pool runs last, so that it keeps no other from running. The
[speed check](speed-and-memory.md) leaves it out, because that builds each part 18 times. The [quick check](quick-check.md) leaves it out too.
