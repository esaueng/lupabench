# The trial

Twenty real parts go through everything that a CAD program does with a part, in every kernel that takes [jobs](jobs.md), on the desktop and in a browser. It
tests the whole path of the benchmark, and shows early whether a kernel cannot do
one of the tasks at all. One command builds the newest kernels, runs everything and writes a table for each task, with times, memory, and where each job stopped:

```sh
python3 -B tools/kernel.py trial                                    # every kernel, three rounds, on the desktop and in Node, Chrome and Firefox
python3 -B tools/kernel.py trial springrep occt --hosts --rounds 1  # two of them, on the desktop alone
```

## What happens to a design

Each of the [20 designs](designs.md) gives seven jobs, so one mistake does not hide the others:

| Job | From | Steps |
|---|---|---|
| `build` | The history | Build, save as STEP, change an early dimension and build again in the same process |
| `whole` | The STEP file | Three edits in a row. On the way an impossible request and a slow step that is given up. Then save, and go on from that file |
| `edit-1`, `edit-2`, `edit-3` | The STEP file | One of these edits alone |
| `refuse` | The STEP file | The impossible request, and then its possible twin |
| `cancel` | The STEP file | The slow step alone |

The rules are those of all [jobs](jobs.md#what-is-in-a-job): the part has to be right after every step, and a job ends at its first wrong one. The answers are
[settled](designs.md#when-an-answer-is-settled), also for the part after two and after three edits.

- **All kernels get the same files.** The kernels save the designs in turns, and another one has to find the design in each file, at its place. The faces in the file also have to
  [fit together](answers.md#files). Every kernel then starts from the same 20 files. A result is [marked](start-files.md#a-kernel-that-reads-its-own-file-is-marked) where a kernel reads a file of its own. Another version of the writer is not another kernel in any of this. The report names every kernel whose file was passed over, and why. If no kernel can write a design, its jobs are [missing](answers.md#missing-jobs), and not failed.
- **The file that a kernel saves is read by another one.** It has to find the same part in it. If that other kernel fails, for example because it crashes, the job is **not judged**, and is counted on its own.
- **One wrong round is enough.** A job counts as right only if no round went wrong. The report lists every job whose rounds ended differently.
- **An edit has only the faces to go by,** because a STEP file has no history. So it moves a face, deletes faces, or gives a hole or a fillet another size.

## The plan of a design

`designs/jobs/ID.json` says what is asked. The rest follows from the design and its answers. This is the one of the clevis:

```json
{"format": "lupabench.job-plan/1", "design": "clevis",
 "edits": ["bigger-pin", "deeper-rod", "softer"],
 "refuse": {"edit": "softer", "set": {"radius": "1.1 * gap"}, "request": "N3", "room": "gap", "why": "No face beside its edge is wide enough"},
 "cancel": {"after": 2, "at": {"origin": [0, 15, 0], "x": [1, 0, 0], "y": [0, 0, -1]}, "size": 12, "deep": 0.5},
 "rebuild": {"id": "longer-reach", "covers": ["K3", "K4"], "change": {"reach": "reach + 4"}, "keeps": "rims"}}
```

| Field | Meaning |
|---|---|
| `edits` | Three edits of the design that can be done [by faces](design-format.md#direct-edits), in this order |
| `refuse` | One of these edits, with one size or place `set` to something that no kernel can do: a fillet without `room` (N3), a face that is not there (N5), or a hole so wide that nothing of the part is left (N7) |
| `cancel` | A flat place on the part where 1,600 small holes have room, and after how many edits. Cut one by one they take seconds, and they are given up after 0.1 seconds. If a kernel is done before that, test points in five of the holes show whether they are where they should be, to a twentieth of their width |
| `rebuild` | An early dimension that changes, and the fillet or chamfer that has to stay on its edges. Three designs have neither |

`python3 -B tools/design_jobs.py designs/*.json --check` asks whether each plan fits its design. It needs no kernel, and CI runs it on every change. It checks that the impossible request
differs from its twin in one feature and really is impossible, that the small holes lie in one flat face and touch no test point, and that the early dimension moves the edges of the fillet.

## How it is measured

- **Time** is that of one request, from the last byte that goes to the adapter to the last one that comes back. The work of the judge is not in it. On the desktop `tools/watch.py` stands between
  LupaBench and the adapter. In a browser the clock runs in the worker.
- **After a cancel** the time runs until the part can be used again. If the kernel hears the cancel, it is the time until it answers. If its process had to be ended, it is the time to start
  a new one and open the saved copy. If the edit was done after all, that comes on top of the time until its answer, because the copy has to be opened then, too. The harness first waits two seconds for a kernel that says it can cancel. One in a browser does not say so, and is ended at once.
- **Memory** is the most that the process ever had. In WebAssembly it is the memory of the program, which never shrinks. The browser itself is not counted.
- Four jobs run at once. Every job runs in three rounds, and the middle time counts.
- **In a browser** the program runs in a worker for as long as the job takes, and keeps its part from one request to the next ([WebAssembly builds](webassembly.md#how-it-works)).

## What it does not show

- **Which kernel is better.** 20 designs are too few for that, and they were written by hand.
- **How a kernel does on parts that nobody has seen.** These are open to all, and kernels may be fixed with them.
- **Long jobs**, undo and many steps.
- **Files with problems.** These come straight from a kernel, without the problems of [real files](test-parts.md#h-files).
- **Phones and Safari.**
