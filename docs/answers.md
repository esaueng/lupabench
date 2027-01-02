# Right answers

Where the right answer for a part comes from, and what a [design](design-format.md) has to say so that it has one.

**In short:** a part starts as a recipe. Plain code builds it in several kernels and works out the answer. No kernel and no
model decides alone what is right.

## What a design is

A design is a recipe with named dimensions. It is data, never a program that runs. Because the
dimensions have names, code can change one and rebuild the part, which gives the answer to an
edit without needing any kernel's editing tools.

This one is shortened. [The design format](design-format.md) has every field, and `tools/design.py` turns a design into a history.

```json
{"format": "lupabench.design/1", "id": "bearing-block", "family": "bearing-block",
 "purpose": "Carries a 20 mm shaft above a machine bed. Two screws hold it down.",
 "covers": ["C1", "D2", "F1"],
 "dimensions": {
   "width": {"value": 80, "min": 60, "max": 120},
   "bore":  {"value": 20, "min": 8,  "max": 40},
   "wall":  {"value": 8,  "min": 2,  "max": 15}},
 "limits": ["bore + 2 * wall <= width"],
 "steps": [
   {"id": "body",  "type": "extrude", "…": "…"},
   {"id": "shaft", "type": "extrude", "operation": "cut", "needs": ["body"], "…": "…"}],
 "edits": [
   {"id": "bigger-bore", "covers": ["I4"],
    "change": {"bore": "bore + 4"},
    "direct": [{"type": "resize_hole", "faces": [{"type": "through", "point": ["bore / 2", 0, "axis"]}], "diameter": "bore"}]},
   {"id": "fill-shaft", "covers": ["I8"],
    "remove": ["shaft"],
    "direct": [{"type": "delete_faces", "faces": [{"type": "through", "point": ["bore / 2", 0, "axis"]}]}]}]}
```

- Expressions allow numbers, dimension names, `+ - * /`, brackets, `min`, `max`, `sqrt`, `sin`
  and `cos`. A small parser reads them. Nothing in a design is executed.
- `limits` say when the part makes sense.
- Each edit is written twice. [`direct`](design-format.md#direct-edits) is what the kernel is asked to do to an imported part. The
  other form is the same thing done to the design, and gives the answer: `change` sets new dimensions,
  `remove` takes steps out and `add` puts steps in. Removing a fillet or a feature, or adding one (I7, I8 and
  I14), needs the last two. A size of zero never stands for a missing step. A history rejects it.
- The amount is written once, in the design form. `direct` finds its target on the part before the edit and reads
  its sizes from the design after it, so the `bore` above is already 4 mm bigger. A distance to move is the
  difference between the two.
- An edit that removes a step which another step needs is rejected, unless it says what happens to
  that step too. In a job, each edit applies to the design as the earlier edits left it.

## Where the right answers come from

Each part gets the strongest evidence available:

| Evidence | Meaning |
|---|---|
| **Exact** | A formula gives the volume, area, box and test points |
| **Agreed** | Two kernels that share no code return the same part to the strict limits, and the recipe checker supports it, by its test points or by [landmarks](#landmarks) |
| **Checked** | Fewer than two kernels agree, but the recipe checker decides the whole part. Every kernel is held to the checker's test points and volume range, at the loose limits only. No kernel's part is the reference |
| **Unsettled** | None of these. Kept and counted, but not scored |

Every kernel is then judged against the same answer. This is why a kernel cannot mark its own
work: its part counts only when a formula, the recipe checker or an unrelated kernel backs it.

The generated pools have **exact** answers, and the [designs](designs.md) have **agreed** ones. No set uses the third kind yet.

A part is one of the agreeing parts if it matches the part of at least one unrelated kernel. If there are
two separate groups of agreeing parts, the answer is unsettled. **The list of accepted parts is the same for every kernel**, so two
kernels that return the same result always get the same grade.

| What happens | What to do |
|---|---|
| All agree, and the checker supports it | Settled |
| All agree, but no check of the design supports it | Unsettled. They may share one misreading |
| Two unrelated kernels make the same part from an edit, and it is not the rebuilt one | Disputed, unless it is the part before the edit, which is simply wrong. The two forms of the edit may differ. It is not scored until a person settles it |
| Two agree and one differs | Settled for now. Before the odd one is called wrong in a published result, the recipe checker or a person confirms it |
| Two disagree and one refuses | Recipe checker, then a person. Otherwise unsettled |
| One builds and the rest refuse | Recipe checker, then a person. Otherwise unsettled |
| All refuse | Unsettled. Kept as a challenge |

Report the unsettled share for each group. If it passes 10%, the group needs better evidence
before its score means much. Kernels copied or ported from one another count as one.

Agreement has a weak point. Every kernel is fed by the same compiler, and every adapter reads the
same rules. If the compiler dropped the middle section of a loft, every kernel would build the same
wrong part. Three things guard against that:

- The recipe checker reads the design itself and shares no code with the compiler.
- Agreement alone never settles a part. The checker has to support it.
- The meaning of each step is written before its adapters, and a different person or session writes
  each adapter from that text.

**A kernel failing is never a reason to reject or change a design.**

## The recipe checker

[The recipe checker](recipe-checker.md) is there for every kind of step that a design has.

Most recipes can be checked without a kernel. For any point, the recipe itself says whether it
is inside: is it within the outline, between the two heights, not in a hole? Joins, cuts,
patterns, mirrors and turns follow by simple logic.

- **It decides:** extrude, revolve, holes, patterns, mirrors, sweeps, lofts, joins and cuts.
- **It decides an edit** as the design has it, because the result is a recipe again. Of the direct form it only checks the numbers. That both make the same part, kernels show.
- **It decides everywhere except near some edges or faces:** fillets, chamfers, shells, drafts and extrusions up to a face.
- **It cannot decide points for now:** freeform parts, which no design has yet.
- **It writes [landmarks](#landmarks)** for every step, because a mistake in one can leave most of the part as it was.

"Unknown" is reported as unknown and is never a pass. The checker gives a volume range by
sampling, so it catches a missing feature and not a tiny error. Exact values come from formulas
and kernel agreement.

## Test points

A small mistake in a large part hardly changes its volume or area, and points picked at random can miss it.
So every step and every edit has test points of its own: places that are inside the material if the work was
done, and outside if it was not, or the other way round.

- They come from the design, through the recipe checker, and never from a kernel. [The designs](designs.md#when-an-answer-is-settled) says how they are chosen.
- An edit that moves something has points at the old place and at the new place.
- One point in the middle of a feature is not enough. A hole that is off by less than half its width still
  covers it. So each feature also has points close to its walls, inside and outside, in more than one direction.
- Every point is farther from the surface than the mesh error, and the mesh is made finer when it has to be.
  Generated cases already state this distance as their [clearance](suites.md#original-cases). If a change is
  too small for any point, measure it directly, such as the position of the moved face. If that is not
  possible either, the edit is not used, and the reason is recorded.
- **They are proved before a case is used.** The judge must fail the part without the step, the part before
  the edit, the same edit done to the wrong feature, and the feature moved or resized by the amount that
  [must be caught](roadmap.md#planted-mistakes). If one of these passes, the case is not used.

Test points are always scored, whatever the evidence for the answer. For a **Checked** part there are no
exact numbers to compare, so it is right when every test point and the volume range are.

## Landmarks

Facts that any right part must show, worked out from the design and measured on the result.

| Step | Landmark |
|---|---|
| Loft with straight sides | The outline of **every** section lies on the part. So does the whole outline a quarter, half and three quarters of the way to the next one, found by joining matching points |
| Smooth loft | None yet. The sections do not fix the shape between them, so it stays unsettled until the step's written meaning does |
| Sweep | The section's outline, turned as the step says, lies on the part at the start, the end and three places between |
| Shell | The wall has the stated thickness at points on every inner face, the outer faces have not moved, and the open faces are gone |
| Draft | The faces lean by the stated angle in the stated direction, and the line they turn about has not moved |
| Fillet and chamfer | Halfway along each edge, the new face touches both neighbours at the right distance. At each corner, a point worked out from the corner's written meaning lies on the part. An unequal chamfer has the first distance on the face that the step names |
| Extrusion up to a face | The outline lies on the part from the start to that face, the end lies on it, and behind it the part goes on as before |

A new kind of step needs its landmarks before any part that uses it can be settled. The recipe checker [writes them](recipe-checker.md#landmarks) for a design.

**Landmarks must be tested too.** Take two equal squares, one above the other, and pair each corner
with the next one round. The right part twists. A compiler that forgets the pairing makes a straight
box, yet both squares lie on it, and so does every line that joins two paired corners. Only the
outlines in between show the mistake.

So plant mistakes in the compiler: drop a section, pair the corners one place round, reverse a
direction, use the wrong side. If one gets past the landmarks, that step is settled only by a formula.
A design states which points of each section match.

## Edits past the limit

The limit of a design says what suits the part, not what is possible, and an imported file does not carry it. So for an edit that goes
past it, the right outcome is worked out each time:

| Past the limit | Right outcome |
|---|---|
| The part is still possible, such as a 31 mm hole in a 100 mm plate whose design stops at 30 | The rebuilt part. Refusing costs a point |
| No part can result, or the step's written meaning says to refuse, such as a fillet larger than the room it has | A refusal that leaves the part unchanged |
| Kernels may fairly differ | Left out of the score |

## Files

A job starts from a STEP file that a kernel wrote:

- Each file is read back in **every other** kernel. A kernel reading its own file proves nothing.
- **The faces of a start file fit together.** They run along every edge twice, once each way, as STEP asks for.
  `tools/step_edges.py` reads that from the file alone, without a kernel. Some readers repair a file that breaks this and others take it
  as it is, so such a file would test the repair. It is passed over, whoever wrote it, and the report says why. Whether surfaces and
  curves lie where they should is left to the kernel that has to find the design in the file.
- The start file of each job is chosen before any candidate runs, taking turns between the exporters. A usable file is never
  passed over because one candidate cannot read it: that candidate has failed the job.
- Every candidate gets the same files, and a kernel that is reading its own export is [marked](start-files.md#a-kernel-that-reads-its-own-file-is-marked).

[One command](start-files.md) saves the designs from every kernel, has every other one read them, and chooses.

### Missing jobs

A part that nobody can export is usually a difficult one, so leaving it out quietly would flatter
every kernel. Always report:

- **planned jobs**, and how many of them had a settled answer and a start file
- **jobs completed**, as a share of the jobs that could start
- the same score with every missing job **counted as failed**, as the lowest it could be

If more than 10% of the planned jobs are missing, in total or in any size group, the headline is not
used to compare kernels.

## Hidden parts

A kernel can be tuned to parts that everyone can see. Two things are kept apart from each other:

- **The held-out split** of the pools and datasets. A tenth of the cases, picked by a [public rule](design.md#held-out-split), is never run
  unless asked for. That keeps a developer from fixing against it by accident. It hides nothing: anyone can work out which cases they are.
- **Hidden designs** never go into this repository, which has none so far. It would get only the digest of such a set, so that it can be
  shown later that nothing changed. Only totals would ever be reported.

## Records and licence

- **In this repository:** designs, settled answers and digests. Each answer has its evidence, and the kernel versions that settled it.
- **Never here:** third-party models, or anything derived from them. No design copies a product, or the tables of a standard.
- **Licence:** Apache-2.0, like the code.
