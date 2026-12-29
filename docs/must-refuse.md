# Requests that must be refused

Some requests have no answer: a sketch that crosses itself, a hole of radius zero, a fillet larger than the wall beside it.
A kernel has to refuse them. One that builds something anyway hands its user a broken part. This pool asks for such things
and counts who refuses. It covers the requests of [group N](test-parts.md#n-must-be-refused) that a history can express.

## How it works

**Each impossible request has a possible twin.** The twin is a design whose answer follows from its dimensions, as in the
[other generated pools](campaigns.md#boundary-cases). One change to one feature makes it impossible. The kernel gets both.

- **A refusal counts only when the twin is built right,** by verdict and by its own mesh. Otherwise a kernel that refuses
  everything would do best here.
- LupaBench sends the impossible request as it is. In every other pool it still rejects a history without a definite meaning.
- It checks each pair first. The twin has to agree with its answer, and the two may differ in one feature only.
- LupaBench has no kernel, so it cannot tell whether a request is impossible. [A test](../tests/impossible.py) proves that
  for all 1,760, from their numbers and apart from the program that made them.

| Request | Changes |
|---|---|
| **N1** A sketch that crosses itself or does not close | Two corners in the wrong order. A side bent past the opposite one. A side left out, or one that stops at 50%, 90% or 99% of its length |
| **N2** A size of zero or below | Height, width, radius, turn, fillet and chamfer. Below zero only for a radius and a chamfer's distance |
| **N3** A fillet or chamfer that cannot fit | 1%, 10%, 50% or 200% larger than the smaller face beside the edge |
| **N5** A selection that names nothing, or two things where one is needed | A point on a face, off the part, on a corner or on the seam of a cylinder. A point as near to one edge as to the next. A direction without an edge. No selection at all |
| **N7** A cut that removes the whole part | A larger tool, and a tool that is the part itself. An intersection with something beside the part, and with something that only touches it |

The pool has 440 groups of four related requests, 1,760 in all, in the sizes, turns and places of the other pools.

**Left out,** because a reasonable reading gives a part, or because a history cannot say it:

- A negative height, which many kernels take as the other direction.
- A profile that crosses its axis, a turn of more than a full circle, and a hole that crosses the outline.
- Fillets that each fit and overlap each other.
- A size that is not a number. JSON has none.
- Shells, drafts and moved faces (part of N3, and N4). Moved
  faces are in [jobs](jobs.md), which also check that a refusal leaves the part unchanged.

## Who refused

An adapter often checks a request before the kernel sees it. That is fine, but it says nothing about the kernel. So a
refusal can now say who made it, in the field [`by`](protocol.md#responses):

| Answer | Verdict | Grade |
|---|---|---|
| The kernel refuses, and builds the twin | `match` | – |
| The adapter refuses, or does not say who did, and the twin is built | `match-loose` | – |
| Refused, and the twin is not built right either | That of the twin | That of the twin |
| A part that the kernel calls valid | `mismatch` | `wrong` |
| A part that the kernel itself calls invalid | `mismatch` | `invalid` |
| A crash, a timeout, or `unsupported` | As in any other pool | – |

The report has a table with a column for each of these answers. In every other pool a refusal still costs a point, and the
report says how many of them came from the adapter.

## Run it

```sh
python3 -B tools/refusals.py --output cache/refusals
target/release/lupabench run --suite cache/refusals --adapter CMD --output results/refusals
```

`tests/refusals.py` runs on every change. A small kernel answers in each of the ways above, and every kind of request goes
to Open CASCADE.
`baselines/generated-v2.sha256` pins the pool.

## What it does not show

- **Whether the message is right.** A refusal counts whatever its reason. The twin only shows that the rest of the request
  was no problem.
- **Whether the part is unharmed.** A kernel starts afresh for each request. [Jobs](jobs.md) check that on live parts.
- **Who really refused.** The adapter says so itself, and one that does not say counts as the adapter. Many refusals of selections (N5) come from adapters, because a kernel seldom has selectors like ours. Read its code before you compare kernels by that column.
