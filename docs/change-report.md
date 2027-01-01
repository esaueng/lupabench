# Change report

One command says what changed between two builds of a kernel. This one compares a branch with `main`:

```sh
python3 -B tools/kernel.py run remus --ref my-branch --against main
```

It builds both, runs the same pools with each, and answers four questions in this order:

1. Which cases got worse, and which got better?
2. What do the new failures have in common?
3. What is the smallest part that still fails, which of its steps does it take, and how is it run again?
4. Is it slower, or does it need more memory?

Without `--against` the same report compares a build with the baselines in its [entry](kernels.md#how-a-pool-is-held). A baseline holds no times, so only two builds answer the fourth question.

## What counts as worse

The run fails when a case gets worse, and does not fail for one that gets better. It also fails when the build is clearly slower or
needs clearly more memory ([below](#speed-and-memory)).

| A case | Counts as |
|---|---|
| Falls in this order: `match`, `match-loose`, `refused` or `unsupported-feature`, `timeout`, `mismatch` or `crash` | Worse |
| Keeps its verdict and falls in this order: right, close, invalid, wrong | Worse |
| Is graded wrong and was not before, whatever its verdict | Worse |
| Goes the other way | Better |
| Fails in another way that is no better or worse, such as a crash instead of a mismatch | Neither. The report lists it |
| Is missing, or its reference stopped or started to work | Worse, because the two runs no longer measure the same thing |

The second and third rows are there because a wrong part that the kernel calls valid costs trust. When a kernel first called a
part invalid and now calls the same wrong part valid, the verdict is a `mismatch` both times. When it refused a part, and now
returns one that has the right volume and a hole in the wrong place, the verdict even improves.

A baseline therefore holds the grade of every part that is not right. An older one without grades still works. It compares the
verdicts only, and the report says so. A pool that is held to `"strict"` fails for any part that is not graded right.

## What it looks like

This is the part about one pool, slightly shortened. The kernel and all numbers are made up. The later build has a new fault in slots:

> **Changes** against the build before: 12 worse, 3 better, 2,273 the same of 2,288.
>
> | Before | Now | Cases |
> |---|---|---:|
> | match | mismatch (invalid) | 12 |
>
> **12 cases, now mismatch (invalid): `invalid-result: check: open shell at edge #`**
>
> | In common | Of these 12 | Of the 2,200 that work, with this and all above |
> |---|---:|---:|
> | family: slot | 12 | 100 |
>
> The smallest is `precision-slot-1-00000012-0-0` with 2 steps and 8 curves. Run it again:
>
> ```sh
> target/release/lupabench case --suite cache/features --id precision-slot-1-00000012-0-0 --adapter .lupabench/mykernel/target/release/mykernel-adapter --build 0123456789ab
> ```
>
> **Cut down to 2 steps and 6 curves**, it still fails like that: new extrude, cut extrude. It is right in otherkernel 1.2.
>
> ```sh
> target/release/lupabench case --suite results/mykernel/0123456789ab-01234567/features/changes/smaller/1/suite --id precision-slot-1-00000012-0-0-smaller --adapter .lupabench/mykernel/target/release/mykernel-adapter --build 0123456789ab
> ```

So all the new failures are slots, one check of the kernel rejects them, and 100 other slots still work. Six lines and arcs are enough to show
it. The speed did not change:

> | | Before | Now | Change | Range | |
> |---|---:|---:|---:|---:|---|
> | CPU time of all | 2.00 s | 2.02 s | +1% | -1% to +3% | The same |
> | Wall time of all | 1.50 s | 1.50 s | +0% | -2% to +2% | The same |
> | Memory of the largest | 50 MiB | 50 MiB | +0% | -4% to +4% | The same |

## How to read it

- **A group** is all cases that now fail with the same verdict, grade and cause. Numbers in a cause are left out, so that one mistake
  makes one group. The largest group comes first.
- **In common** is what at least nine in ten failures of a group share: the family, a kind of step, a place far from the origin, a
  range of sizes. A trait is only listed when it rules out at least half of the working cases that the traits above it left.
  It is a hint and not a proof. The report says so when nothing sets the failures apart.
- **The smallest** has the fewest steps, and then the fewest lines and arcs.
- **Cut down** is the same part with all taken out that the failure does not need ([how](cut-down.md)). Another kernel or an older build has
  to make it right, so build one that you trust first: `tools/kernel.py build OTHER`. All that is built under `.lupabench` takes part,
  and `--against` brings its own older build. The report says so when a part could not be cut down, or when the time ran out. Each
  pool has two minutes for it. `SMALLER=600` before the command gives it ten, and `SMALLER=0` leaves it out. Of a part from a dataset the
  report shows only how small it got.
- **Run it again** repeats one case on the later build. `--build` names that build, and
  `--reference-build` the reader of the reference files, so the command stops when another program has taken its place. For the build before, use the adapter in `.lupabench/KERNEL.before` and leave `--build` out. Add `--output DIR` to keep
  the request and the answer, for a debugger for example.
- **ARCADE and Zero-to-CAD files** are only counted, because a case name or a cause can repeat text from a file. They never fail a run.

The whole report, with every case, is in `results/KERNEL/BUILD/POOL/changes`. It stays on the machine.

## Speed and memory

The command times both builds in turns, on up to 100 parts of the chosen pools that both get right. The run fails when a group of them
is clearly more than 10% slower, or clearly needs more than 10% more memory. [Speed and memory](speed-and-memory.md) explains how it
measures, and how sure it is. `kernel.py speed` runs the same check against an older build.

## Without the kernel list

The parts of the command also work alone, on two ledgers or on a ledger and a baseline:

```sh
"$cli" changes --before results/a/ledger.json --after results/b/ledger.json   # JSON, one entry for each change
python3 -B tools/changes.py --cli "$cli" --before results/a/ledger.json --after results/b/ledger.json \
  --cases cache/features --adapter "$ADAPTER" --other "$ANOTHER_ADAPTER" --smaller 120 --output results/changes
python3 -B tools/speed.py --cli "$cli" --before "$OLD_ADAPTER" --after "$ADAPTER" \
  --pool features cache/features results/a/ledger.json results/b/ledger.json --output results/speed
```

In place of `--before` a baseline or the word `strict` is possible. `strict` lists every case that is not right. The
comparison stops when the two runs differ in anything but the build: the selection of cases, the limits, the time budget, the
reference reader or the kernel. A case that only the later run lacks counts as worse. It also stops when `$ADAPTER` is not the
build that made the later ledger, or when either side holds a held-out case. `speed.py` ends with status 1 when a group is worse, and with 2 when it cannot measure.
