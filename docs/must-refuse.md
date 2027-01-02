# Requests that must be refused

Some requests have no answer: a sketch that crosses itself, a hole of radius zero, a fillet larger than the wall beside it, a wall thicker than the part.
A kernel has to refuse them. One that builds something anyway hands its user a broken part, and one that refuses and leaves its part half changed is no better.
Two pools ask for such things and count who refuses. Together they cover every First item of [group N](test-parts.md#n-must-be-refused).

| Pool | What the kernel has | Requests |
|---|---|---:|
| `refusals` | Nothing. It starts afresh and gets a whole history | 1,760 |
| `live` | A part that is there already, as in a CAD program | 2,800 |

## How it works

**Each impossible request has a possible twin.** The twin is a design whose answer follows from its dimensions, as in the
[other generated pools](campaigns.md#boundary-cases). One change to one feature makes it impossible. The kernel gets both.

- **A refusal counts only when the twin is built right,** by verdict and by its own mesh. Otherwise a kernel that refuses
  everything would do best here.
- LupaBench sends the impossible request as it is. In every other pool it still rejects a history without a definite meaning.
- It checks each pair first. The twin has to agree with its answer, and the two may differ in one feature only.
- LupaBench has no kernel, so it cannot tell whether a request is impossible. [A test](../tests/impossible.py) proves that
  for all 4,560, from their numbers and apart from the programs that made them.

**On a live part** a kernel passes only by refusing and keeping the part as it was. One process does all of this, as in a [job](jobs.md):

1. It builds the part, which has to be right.
2. It is asked for something impossible, and has to refuse.
3. It is asked for the part. The volume, the area and the box may differ from before by a millionth, and the count of faces, edges and vertices not at all.
4. It does what the possible twin asks for, on the same part. So a part that only looks unharmed shows too.

An adapter without the [requests for jobs](protocol.md#jobs) gets `unsupported-feature` in the whole pool.

| Request | Changes | Only on a live part |
|---|---|---|
| **N1** A sketch that crosses itself or does not close | Two corners in the wrong order. A side bent past the opposite one. A side left out, or one that stops at 50%, 90% or 99% of its length | |
| **N2** A size of zero or below | Height, width, radius, turn, fillet and chamfer. Below zero only for a radius and a chamfer's distance | The wall of a shell. The new size of a hole, a round or a chamfer |
| **N3** A fillet, chamfer, shell or draft that cannot fit | A blend that is 1%, 10%, 50% or 200% larger than the smaller face beside the edge | The same for the wall of a shell, for a draft whose walls meet before the other end, and for a round or a chamfer that gets another size. A shell with every face open |
| **N4** A face moved right through the part | | The top or a side moved past the opposite face by 1% to 200% of the part, or exactly onto it |
| **N5** A selection that names nothing, or two things where one is needed | A point on a face, off the part, on a corner or on the seam of a cylinder. A point as near to one edge as to the next. A direction without an edge. No selection at all | A face to move, delete, resize, tilt or open: a point beside the part, inside it or in the mouth of its hole, on an edge and on a corner. A flat face to be resized as a hole, a round or a chamfer. A face to tilt that is parallel to the plane of the draft |
| **N7** A cut that removes the whole part | A larger tool, and a tool that is the part itself. An intersection with something beside the part, and with something that only touches it | |

A kernel that says it is done and hands back the part as it was fails too. Walls thicker than the part leave it solid, and whoever asked for a hollow has to hear that there is none.

`live` has all the changes of `refusals` too, but for the turn of a torus. Where the impossible feature is the first one of a history, `live` joins it to a plate.

`refusals` has 440 groups of four related requests and `live` has 700, in the sizes, turns and places of the other pools.

**Left out,** because a reasonable reading gives a part, or because a history cannot say it:

- A negative height, which many kernels take as the other direction.
- A profile that crosses its axis, a turn of more than a full circle, and a hole that crosses the outline.
- Fillets that each fit and overlap each other.
- The floor of a pocket moved out through the bottom, which makes a hole. A hole moved off the part, or made wider than it.
- A move by nothing, and a draft of zero. They change nothing.
- A size that is not a number. JSON has none.

Request N6, a helix whose turns collide or a sweep that folds into itself, comes with the sweeps along curves.

## Who refused

An adapter often checks a request before the kernel sees it. That is fine, but it says nothing about the kernel. So a
refusal can now say who made it, in the field [`by`](protocol.md#responses):

| Answer | Verdict | Grade |
|---|---|---|
| The kernel refuses, and builds the twin | `match` | – |
| The adapter refuses, or does not say who did, and the twin is built | `match-loose` | – |
| Refused, and the twin is not built right either | That of the twin | That of the twin |
| Refused, and the live part is another one now | `mismatch` | `wrong` |
| Refused, and then the kernel does not show the live part again | That of the failure, such as `refused` or `crash` | – |
| A part that the kernel calls valid | `mismatch` | `wrong` |
| A part that the kernel itself calls invalid | `mismatch` | `invalid` |
| An edit of a live part that the kernel calls done, after which it refuses to show the part | `mismatch` | – |
| A crash, a timeout, or `unsupported` | As in any other pool | – |
| A live part that was not right to begin with, so nothing was asked | That of the part | That of the part |

The report has a table with a column for each of these answers. A part that the kernel calls done and then does not show counts as one that it calls invalid. In every other pool a refusal still costs a point, and the
report says how many of them came from the adapter.

## Run it

```sh
python3 -B tools/refusals.py --output cache/refusals
python3 -B tools/live.py --output cache/live
target/release/lupabench run --suite cache/refusals --adapter CMD --output results/refusals
target/release/lupabench run --suite cache/live --adapter CMD --output results/live
```

`tests/refusals.py` and `tests/live.py` run on every change. A small kernel answers in each of the ways above, and every kind of request goes
to Open CASCADE. The [recipe checker](recipe-checker.md) agrees with every test point of the parts, before and after the twin.
`baselines/generated-v2.sha256` pins `refusals`, and `baselines/generated-v4.sha256` pins `live`.

## The file of a live request

```json
{"format": "lupabench.refusal/2", "request": "N3",
 "start": {"features": 1, "expected": { … }},
 "history": {"format": "lupabench.history/3", "id": "live-overshelled-1-00000024-0-0", "features": [ … ]},
 "possible": {"format": "lupabench.case/1", "history": { … }, "expected": { … }}}
```

`start` says how many of the first features make the part, and what it is. They are the same in both histories. The rest is one request, which the kernel does as a whole or not at all.
Without `start` the format is `lupabench.refusal/1`, and the kernel gets each history as a whole.

## What it does not show

- **Whether the message is right.** A refusal counts whatever its reason. The twin only shows that the rest of the request
  was no problem.
- **Impossible requests to larger parts.** These have one to three features, so that their answers and the proof stay simple. [Jobs](jobs.md) ask for such things between other edits.
- **Who really refused.** The adapter says so itself, and one that does not say gets no strict match. Many refusals of selections (N5) come from adapters, because a kernel seldom has selectors like ours. Read its code before you compare kernels by that column.
