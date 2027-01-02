# Jobs

A CAD program does not build a part in one go and close. It opens a part, changes it many times, gives up what takes too long, and saves
it. A **job** asks a kernel for just that, and the part has to be right after every step. All other pools start the kernel anew for each request.

The [trial](trial.md) takes real parts through such jobs. The [protocol](protocol.md#jobs) says what an adapter has to do.

## What is in a job

```json
{"format": "lupabench.job/1", "id": "job-file-1-00000003-1-0",
 "start": {"file": "9f0c…", "expected": { … }},
 "steps": [
   {"type": "edit", "name": "wider", "features": [ … ], "expected": { … }},
   {"type": "refuse", "name": "round", "request": "N3", "features": [ … ]},
   {"type": "edit", "name": "round", "features": [ … ], "expected": { … }},
   {"type": "cancel", "name": "specks", "features": [ … ], "after_ms": 100, "expected": { … }},
   {"type": "save"},
   {"type": "reopen"}]}
```

It starts with a `history`, or with a `file`: the SHA-256 of the STEP file that lies beside the job under the same name. Beside `file`, `by` can name the kernel that wrote it, as its adapter does. Then
a kernel that reads [its own file](start-files.md#a-kernel-that-reads-its-own-file-is-marked) is marked. A job with a file and no steps asks only whether the kernel reads the right part.

| Step | What happens | It is right when |
|---|---|---|
| `edit` | The features are carried out on the part. They are those of [version 3](protocol.md#version-3-lupabenchhistory3): edits by faces, blends, cuts, joins, patterns | The part is the `expected` one |
| `refuse` | The same, with something [impossible](must-refuse.md). The next step is its possible twin, which differs in one feature | The kernel refuses, and the part is unchanged |
| `cancel` | Something slow is started and given up after `after_ms` | The part is unchanged, and can be used again |
| `save` | The part is written to a STEP file | Another kernel reads the same part from it, and the part is unchanged |
| `reopen` | The job goes on with that file | The part is the one that was saved |
| `rebuild` | Another `history` is built in the same process, such as that of the same part with an early dimension changed | The part is the `expected` one, and nothing of the part before is left |

**After each step the harness asks for the part** and [judges](design.md) it as in every other pool: volume, area, box, test points, the count of closed surfaces and
the kernel's own mesh. LupaBench checks the whole job before a kernel sees it.

- **A job ends at its first wrong step,** because nothing after it can be trusted. The report names that step and why.
- **Unchanged means more than right.** After a refusal or a cancel the volume, the area and the box may differ from the answer before by a millionth, and
  the count of faces, edges and vertices not at all. So one tiny hole that is left behind shows, although it is far too small for the other checks. Saving must not change it either.
- **Through a file a part may change a little more:** ten millionths, and any count, because a round face may be cut in two there. In 6,600 trials the numbers of right parts moved by about a millionth at most.
- **All or nothing.** An edit can have several features. When the second is impossible, the first must not stay.
- **The saved file is read by another program.** In the kernel that wrote it, a mistake could cancel itself out.
- A refusal by the adapter, before the kernel was asked, is a `match-loose` here as well.

## What the report says

`summary.md` begins with the share of **jobs completed**. A job is completed when its part is right after every step. Then follow:

- **How each job ended,** best first: completed, close, refused, out of time, crashed, wrong. A job with a part that was only close to the answer is not completed, and it is not wrong either.
- **Who wrote the files** that the jobs start from, if they say so. When some are the kernel's own, the share of completed jobs is given again without them.
- **How far the jobs came:** how many reached each step, and how they came out of it.
- **The edits by what they ask for,** such as `move_faces`. That shows what a kernel finds hard.
- **Where a job stopped being right:** the step, its name and what was wrong. When the part was only close there, the step that ended the job follows. The report names up to 40 jobs, and `ledger.json` has all. Held-out jobs are only counted.

```text
| Job | Step | Name | What happened |
| `long-disc-1-00000007-2-0` | 7 of 12, edit | `wider` | Wrong: volume |
```

Sometimes a job cannot be judged, as when the other kernel fails on a saved file, or when the part is [lost in a finer mesh](kernel-numbers.md) and does not come out the same a second time. That is not held against the kernel under test. The report then gives the share twice: of the jobs
that were judged, and with the others counted as failed.

## When something is given up

After `after_ms` the harness sends a `cancel` and waits two seconds. The time limit of a case holds here too. The report says how each such step ended:

| How it ended | What it means |
|---|---|
| The kernel stopped and kept its part | It heard the cancel. The time runs from the cancel to its answer |
| Its process was ended, and a saved copy opened | It cannot hear a cancel, or took too long. That counts as well, as a browser can do nothing else. The time runs until the copy is open |
| It was done before that | A fast kernel. The part with the edit has to be right, and the job goes on with the saved copy |

The copy is written just before the slow step, and its time is not counted.

## The generated jobs

The answers of these jobs follow from the dimensions at every step, with no kernel. A part is kept as its sizes, and an edit is a request and the sizes
afterwards. There are two pools.

### Every kind of step

`tools/jobs.py` makes short jobs that have all kinds of steps but `rebuild`.

| Family | The part |
|---|---|
| `plate` | A block with rounded corners, a hole, a boss and a pocket |
| `disc` | A disc with a hub, a bore, four to seven bolt holes and in half of them a chamfer |
| `box` | A box with rounded corners inside and a hole in its floor |
| `file` | A block with one or two holes, from a STEP file that `tools/step_file.py` writes from its dimensions. No kernel has seen it before |

Each job has three edits out of 22, one impossible request, one slow step (1,600 small holes), a STEP file to go on from and one at the end. The edits
move faces, holes and bosses, delete them, give holes, rounds and chamfers another size, and add new ones. The impossible requests are of the kinds N1 to N5 and N7 of
the [test parts](test-parts.md#n-must-be-refused). As in the other pools each job comes in four sizes, turns and places, one of them far from the origin.

The answers were checked in three ways: every test point and every face that an edit names against a second description of the part, every part against the same part built at once by
two kernels, and the jobs themselves in both.

### Ten edits

`tools/ten_edits.py` makes test part [K1](test-parts.md#k-jobs): a part is read from a STEP file, edited ten times, saved, and read back. That makes twelve steps after the start.

- **The parts** are those of the table above. All of them start from a file here, so the last family is called `block`.
- **The edits** are the same 22, and three that put back a hole, a ring of bolt holes or a boss after another edit has taken it away.
- **An edit can come up to three times,** with another amount or on another feature, and never twice in a row.
- **There is always room.** An edit that would leave too little between two things, or a wall that is too thin, is not asked for. So a refusal is never right here.

Two unrelated kernels do all development jobs of this pool right to the end.

## Does the judge notice wrong work?

`tools/job_mistakes.py` plants mistakes in the work of a kernel that edits a live part, as [planted mistakes](planted-mistakes.md) do for finished ones. A program between the harness and the
adapter has the kernel do something else, or changes the answer. A mistake counts as caught only when the job ends at that very step.

200 jobs for each mistake and size, with Open CASCADE 7.6.3 as the kernel:

| Mistake | Caught |
|---|---|
| An edit not done, but called done | all |
| An edit done by half, or the other way | all |
| Another edit than the one asked for | all |
| Only the first of two features of an edit done | all |
| A refused edit that changed the part | all |
| The same, with the numbers from before | all |
| An impossible edit called done | all |
| A cancelled edit that left a part of its work | all |
| After a refusal, a cancel or a file: the part from before the last edit | all |
| A saved file with another part | all |
| The right file, and a part that saving it has changed | all |
| The part mirrored | all |
| A mesh with a triangle missing or turned, or without a face | all |
| Moved too far or not far enough, by a share of its width | from 5% |
| A new size that is too large or too small, by a share of it | from 5% |
| A loose piece or a closed void, by a share of the volume | from 0.001% |
| The right part with a wrong volume or a wrong area | from 0.1% |

The jobs of ten edits get one mistake each: an edit not done, done by half, done the other way or mistaken for another one, a wrong saved file, or an older part read back. It was
planted in 200 jobs at each of the twelve steps. All 2,400 jobs ended at that very step, and the report gave it.

Each of these jobs also ran without a mistake. One that the kernel itself gets wrong is left out.

## Run it

```sh
python3 -B tools/ten_edits.py --groups 80 --output cache/ten-edits
target/release/lupabench run --suite cache/ten-edits --adapter "$ADAPTER" --reference-adapter "$READER" \
  --output results/ten-edits
# The same for `tools/jobs.py`, which has every kind of step.
# Does the judge notice wrong work? CI runs this with 20 jobs for each mistake. The numbers above come from 200.
python3 -B tools/job_mistakes.py run --cli target/release/lupabench --adapter target/occt-probes \
  --parts 20 --output results/job-mistakes
```

The reader of the saved files has to be another kernel than the one under test. For Open CASCADE the adapter of springrep does that, and for all others `target/occt-reference`.
`lupabench case --suite cache/ten-edits --id ID` runs one job again. With `--output` it keeps the requests that the adapter got,
one in each line of `request.json`.

## What it does not show

- **Real parts.** These are simple, so that a formula knows them after every step. There are also [ten edits of each real part](design-edits.md). The [trial](trial.md) changes an early dimension of these and builds them again.
- **Long sessions.** Ten edits show no growing memory and no slow decay.
- **Browsers.** These jobs run on the desktop alone. Those of the trial also run in Node, Chrome and Firefox.
