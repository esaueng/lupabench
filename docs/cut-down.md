# Cutting a failure down

A real part has dozens of steps, and a kernel often fails because of two or three of them. This tool finds those. It takes a case that
fails, makes the part simpler again and again, and keeps what still fails in the same way.

The [change report](change-report.md) does it for the smallest part of each new failure. For one case:

```sh
python3 -B tools/minimize.py --ledger results/a/ledger.json --suite cache/features --id "$FAILED_ID" \
  --cli target/release/lupabench --adapter "$ADAPTER" --other "$ANOTHER_ADAPTER" --output results/smaller
```

`results/smaller/suite` then has one case, which `lupabench case` and `lupabench run` take like any other. `reduction.json` says how
far it got, who makes the part right, and what was tried.

## What is tried

In this order, and again from the start until nothing gets any further:

1. **Fewer steps.** First the part as it is after some step. Then without some steps in between: half of them, a quarter, and at last
   single ones. A pattern or a mirror goes when nothing is left for it to copy.
2. **Simpler steps.** Fewer sketches, holes, corners, edges, faces and copies, and a line in place of an arc. No outline may cross or
   touch itself or another one.
3. **At the origin.** The first sketch moves to the origin and onto the axes.
4. **Rounder numbers.** All at once, and then one at a time. A number that is there more than once changes everywhere, so what was in
   one place stays together.

## When a simpler part counts

Two things have to hold.

**The kernel still fails in the same way**, and the judge says so. A refusal has to be one of the same stage with the same words, without
the numbers. A part that fails a check of the kernel has to fail the same check. A wrong part has to stay wrong, and not only close, with the
fault in the same place: the shape, the mesh, or a number that the kernel gives. If it had too much material, it may not have too little. A
crash stays a crash, and a request that ran out of time has to run out of time again. Before anything else, the whole case has to fail again as it did.

**Somebody else makes the part right.** Otherwise the part may be one that nobody can make. So the tool needs another kernel, or an older
build of the same one. `--other` can be given more than once, and the first that makes the part counts. What it makes has to pass the same
checks as any part, with the test points of the [recipe checker](recipe-checker.md), which knows no kernel. If the recipe checker proves that
the part is impossible, it does not count.

Take another kernel before an older build, because two builds can share a mistake. `tools/kernel.py others KERNEL` lists what is built.

The recipe checker needs seconds for a large part. So the kernels alone cut a part down first where their numbers are enough to show the
failure, and the checker looks at what is left. If it objects, the tool goes back to an earlier part, and from there on it asks the checker
about each one.

## What the result is worth

- **It is a smaller part that fails, and not the smallest.** Another order of changes can lead to another part.
- **It can be another fault.** A part that fails with the same words need not fail for the same reason. After a fix, run the whole
  part again too.
- **The other kernel can be wrong.** The test points find most of that. Where the recipe checker could not check every step,
  `reduction.json` has `"sure": false`, and the change report says so.
- **It is a starting point for a case of your own.** Its answer comes from a kernel. Before it guards anything, give it
  [an answer that needs none](answers.md).

## What it cannot do

- It takes a case that is one history with an answer: the generated pools, designs, and DeepCAD files. Jobs, requests
  that must be refused, and STEP files stay as they are.
- A part with an edit by faces also keeps the history that makes the edited part without it. Each change is made in both, and the other
  kernel has to make the same part of both. The edit itself stays, or goes as a whole.
- It stops after `--seconds`, 600 unless you say otherwise, with what it has by then. No single part may take a kernel longer than a tenth of
  that, or twice as long as the whole part took.
- If the failure is that the kernel takes too long, each part needs its whole time limit, so few are tried. With less time than four
  such limits it does not start.
- **What is made from a dataset stays under the rules of the dataset.** A part that was cut down from a DeepCAD file is not an original
  one. Never commit it ([data rules](design.md)).
