# Edits of real parts

A kernel gets a finished part as a STEP file, without its history, and has to change it. That is the daily work of a CAD program, and the hardest thing that this
benchmark asks for. The [generated jobs](jobs.md#the-generated-jobs) do it with simple parts. Here the parts are [designs](designs.md), and there are two kinds of jobs:

| Job | From | Steps |
|---|---|---|
| One edit | The STEP file of a design | The edit |
| A row | The same | Ten edits, one after the other. Then save, and go on from that file |

The rules are those of all [jobs](jobs.md#what-is-in-a-job): the part has to be right after every step, and a job ends at its first wrong one.

## Where the edits and the answers come from

**Every edit is one that its design offers.** The design says it twice: as new sizes, and as what to do to the [faces](design-format.md#direct-edits) of the finished part. The kernel is asked for the second.
**The answer is always the first**: the whole design, built again with the new sizes. So no kernel's way of editing is ever the measure for another one.

An edit can come more than once, each time by another amount. This makes ten edits out of the six to eight that a design has:

| In a row | What it asks for | The answer |
|---|---|---|
| An edit by faces | Move, delete or resize these faces | The design with the new sizes, or without the steps that made them |
| The same with a `share` | Only so much of it, more of it, or the other way | The design with sizes that change by this share |
| The same with `back` | Make again what this edit has taken away, in the sizes that the part has by now | The design with these steps at its end |
| An edit that adds steps | Do these steps to the finished part | The design with these steps at its end |

An edit that only works with the history, such as another number of teeth, cannot be asked for here. The tool says so.

## The plan of a design

[`designs/edits`](../designs/edits) has one for each of the 20 designs. This is a short one:

```json
{"format": "lupabench.edit-plan/1", "design": "clevis",
 "alone": [{"edit": "bigger-pin", "share": 0.5}],
 "row": [{"edit": "no-oil"}, {"edit": "softer", "share": -0.5}, {"edit": "no-oil", "back": true}]}
```

| Field | Meaning |
|---|---|
| `design` | The design from which each job starts. It is in the folder above, or in `versions` beside it |
| `edits_of` | The design that has the edits, if it is another one. This one has to be the same in another size |
| `alone` | Edits that are jobs by themselves. Those of the 20 designs are in the [trial](trial.md), so here they have none |
| `row` | The edits in a row. The part after the first two is called `clevis--r1--r2` |
| `share` | From −2 to 2, and 1 if it is not there. With 0.5 the pin grows by half of what the design says, and with −0.5 it shrinks by as much. Only for an edit that changes nothing but sizes |

The rows of the 20 designs were drawn by a program, from a fixed seed. Three rules hold for each, and `--check` asks for them without a kernel:

- **It stays inside the design.** The ranges and limits hold after every edit.
- **No part comes twice,** neither the one from the file nor one after another edit. Otherwise nobody could tell that an edit was left out. Two sizes are the same part if all
  steps do the same, also when a dimension differs that none of them has any more.
- **No edit comes twice in a row.** In these plans each comes at most three times, and one of the jar lid four times.

Before a plan was used, a program also compared the two forms of each edit at its place in the row. It took them from the design and asked no kernel.

## When is an answer settled?

`tools/settle.py` takes a plan in place of a design, and the [same rules](designs.md#when-an-answer-is-settled) hold: two kernels that share no code make the same part, the recipe checker supports it, and every planted mistake is caught. These
mistakes are planted for each edit:

| Mistake | |
|---|---|
| Not done | The part from before the edit |
| Done too far | By a tenth of the change, or a tenth too little if the limits allow no more. If no test point can show that, by a half |
| Another edit done | Each of the other edits of the design in its place, as far as they are possible there |
| Too early or too late | The part after every other edit of the row |
| A step left out | Each step that the edit changes or adds |

A [test point](answers.md#test-points) has to show each of them, and the judge has to call the part wrong. It gets that part from a real kernel. Only if the edit went too far, or another one
is done, and no kernel can make that, the test points alone have to do. In the 20 rows this was never needed: 3,438 mistakes were planted, 11 of them cannot be made at all, and the
judge called all the others wrong.

The answers are in `designs/edits/answers`. They say which two kernels agreed, and not what any other kernel made of the edit.

## Run it

Every job needs the STEP file of its design. [One command](start-files.md) makes them, and its index says which one to take:

```sh
python3 -B tools/kernel.py files
python3 -B tools/design_edits.py designs/edits/*.json --index results/start-files/start-files.json --output cache/design-edits
target/release/lupabench run --suite cache/design-edits --split all --adapter "$ADAPTER" --reference-adapter "$READER" --output results/design-edits
# Does each plan fit its design, and each answer its plan? Without a kernel. CI asks this on every change.
python3 -B tools/design_edits.py designs/edits/*.json --check
python3 -B tools/settle.py designs/edits/*.json --check
```

A job without a settled answer for every step, or without a file to start from, is not written. Nor is one with an answer that was settled for something else, such as another
amount. The tool names each of these and says why. They are [missing](answers.md#missing-jobs), and a report has to count them.

## What it does not show

- **Files with problems.** These come straight from a kernel. [Real files](test-parts.md#h-files) are worse.
- **What a kernel does when an edit asks for too much.** Every edit here is possible. Impossible ones are in the [trial](trial.md#what-happens-to-a-design) and in the [requests that must be refused](must-refuse.md).
- **Which kernel is better.** 20 designs are too few for that, and everybody can see them.
- **Undo, and sessions of 50 or 100 steps.**
