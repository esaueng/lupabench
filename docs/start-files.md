# Files to start from

A [job](jobs.md) that edits an imported part needs a STEP file, and some kernel has to write it. That is a trap. A kernel that puts a face in the wrong place
and reads it back with the same mistake finds nothing wrong, and its own files always look right to it. So every kernel saves every part that it
builds right, and **every other kernel reads the file**:

```sh
python3 -B tools/kernel.py files                                                        # the newest version of every kernel, and the 20 designs
python3 -B tools/kernel.py files springrep occt --designs designs/clevis.json           # two of them, and one design
```

The kernels have to take [jobs](protocol.md#jobs) and write files. Two are enough, if neither is a version of the other. One that cannot do this is named in the report, and left out.

## What happens to a part

1. **Every kernel builds it** from its history, and the [judge](design.md) holds it to the [settled answer](designs.md#when-an-answer-is-settled). A part without one is left out, and the report names it.
2. **A kernel that has it right saves it.** A file with a part that was wrong before it was saved says nothing about files.
3. **Every kernel reads every file**, and the judge holds the part to the same answer, with all its test points. This is a job that has no steps.
4. **The faces in the file have to [fit together](answers.md#files).** `tools/step_edges.py` sees that without a kernel.

Then each file is one of these:

| The file is | When | Jobs |
|---|---|---|
| `good` | Every other kernel finds the part in it | can start from it |
| `usable` | Some other kernel does, and another one does not | can start from it. The one that does not has failed those jobs |
| `disputed` | No other kernel does. It can be the file, or the same gap in all of them, so somebody has to look | never start from it |
| `broken` | Its faces do not fit together, whoever can read it | never start from it |

## A kernel that reads its own file is marked

- **In the report** its own files have a ¹ and are not in the last column. That one counts what it makes of the files of others, and only of those that a third kernel finds the part in. So
  nobody is blamed for a file that may be at fault, and nobody gets credit for one that only it can read. With two kernels there is no third one, so take three.
- **In every ledger** of a job that says who wrote its file: `"start": {"file": "9f0c…", "by": "springrep", …}`. Then the row has
  `"start_file": {"by": "springrep", "own": true}`, and `summary.md` gives the share of completed jobs again without those.
- **Two versions are one kernel.** What counts is the first word of the name that the adapter gives.
- **It never makes a file good or usable.** It is kept all the same. A file that only its writer can read is a strong sign of a mistake in writing.

## Which file the jobs start from

It is chosen here, before any job runs, and then every kernel gets the same one. Good and usable files have the same chance. Otherwise a part that is hard to read would
quietly get the file that everybody can read.

The kernel whose files were taken least often so far comes first. So one that cannot write some of the parts catches up on the others, and no kernel has many more files of its own
than another. Two versions of a kernel share its turns. Between equals the name of the part decides, as a coin would. A part without such a file has no jobs. They are [missing](answers.md#missing-jobs), and not failed.

## What comes out

All of it is in `results/start-files`:

| File | What is in it |
|---|---|
| `start-files.md` | The tables: what each kernel wrote, who reads whose files, and every file that is not good |
| `start-files.json` | The index. It has the same for each part and kernel: SHA-256, size, what each kernel found in it, and the file that jobs start from |
| `*/files/KERNEL/PART.step` | The files. The folder above is named after all that they depend on, so a run that has been done is not done again. If a kernel saves a part that it could not save the last time, all files are read again |
| `*/built`, `*/readings` | The ledger of each run |

**The files are not kept in this repository**, because they are large. The same build of a kernel writes the same bytes again: the date is the only thing that changes, and it is set to the first of January 2000. So
the index says whether a file is still the same. It also knows the answer that each part was held to. This asks whether it still belongs to the designs, and they to their answers. It needs no kernel:

```sh
python3 -B tools/start_files.py designs/*.json --check results/start-files/start-files.json                     # with --files FOLDER it looks at the files too
```

## What it does not show

- **That a good file follows the standard in everything.** Kernels can share a habit. It shows that others find the right part in it.
- **Files from other CAD programs.** They have [problems](test-parts.md#h-files) that no file from here has. Imports of [found files](campaigns.md#step-import) are for that.
- **Parts after an edit.** Only the designs themselves are saved. What a kernel saves at the end of a job is read by [another one](jobs.md#what-is-in-a-job) there.
