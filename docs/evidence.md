# What an answer rests on

Two questions about the [settled answers](designs.md#when-an-answer-is-settled) of designs, and the tool that answers them:

- **Does a kernel mark its own work?** Each kernel is left out in turn, and the answers are settled again with those that are left. One may be lost that way, and no grade may change.
- **Whose fault is it when a kernel does not get a part right?** Every such result gets a cause that somebody has written down.

```sh
python3 -B tools/evidence.py run designs/*.json --cli target/release/lupabench \
  --adapter ONE --adapter OTHER --adapter THIRD --output evidence.json
python3 -B tools/evidence.py show evidence.json --causes causes.toml --designs designs/*.json
```

Nothing of a kernel is known to the tool, so a new one needs only its adapter.

## Without each kernel

`run` lets every kernel make every part, before and after each edit, by steps and by faces. All are graded against the answers that are there.

Then it takes each two kernels that share no code and made a part with the same volume, area and box, close to the answer at least. The judge compares the two parts with each other at the strict limits and with the same test points as when an answer is settled. That gives a list of who agrees with whom on each part.

With one kernel left out, one of these happens to an answer:

| What is left | Then |
|---|---|
| Two unrelated kernels that agree, and they gave the answer before | It stays as it is |
| Two others that agree | The volume, area and box are theirs now. Every kernel makes the part again and is graded again, also the one left out |
| No two that agree | It is not settled any more. That is allowed, and counted |
| Some that make another part by faces, and none that makes the right one | Not settled any more either, by [the rule for the two forms of an edit](designs.md#when-an-answer-is-settled). What counts is the grade by the new numbers |

**A grade that changes is an error.** The part is then so close to a limit that it depends on who settled it. Such an answer has to go, for every kernel.

The test points do not change, because they come from the recipe checker and never from a kernel. Two versions of a kernel count as one.

**The planted mistakes are not made again.** When an answer is settled, a kernel builds wrong parts on purpose, and the judge has to call each one wrong. That tests the judge and the test points. No answer comes from these parts, so it does not matter here which kernel built them.

## Causes

A result that is not right is at fault in one of three places:

| Cause | Meaning |
|---|---|
| `kernel` | The kernel cannot make the part, or makes another one |
| `adapter` | The kernel could, but what connects it to the benchmark asks in the wrong way or refuses by itself |
| `recipe` | The design asks for something that has no single right answer. Then it cannot keep its answer |

What nobody could settle has no answer, and no kernel is graded on it. `--unsettled unsettled.toml` has the reason for each such design.

Somebody looks at the results, one kind after the other, and writes down what is behind them:

```toml
[[cause]]
kernel = "toy"                   # without the version
cause = "kernel"
says = "^refused: unsupported"   # a regular expression for what the judge or the kernel says
note = "It cannot close a gap next to a round face."
cases = ["clevis--no-oil--by-faces"]   # only these. Without it, all that say so, except wrong parts
```

- The first entry that fits is the cause of a result.
- `says` is compared with the outcome, who refused if it was not the kernel, and the words of the kernel or the judge, such as `refused: adapter: move_faces: the faces do not meet`. If a part is as it was before an edit by faces, `the edit is not done` follows.
- **A part that is wrong is looked at by itself**, so it has to be named in `cases`. Two parts that are wrong in the same words can be wrong for different reasons.

## What `show` complains about

It prints the report, then everything that somebody still has to look at, and ends with 1 if there is any:

- a result without a cause, or a cause that fits no result any more
- a cause that says the design is at fault, while the design still has its answer
- a grade that changes without one of the kernels
- an answer that no two of these kernels agree on any more
- two unrelated kernels that make another part, both with the same volume, area and box. Then the answer may be wrong. It is no complaint if one has just left out an edit by faces, by the test points of the part before it
- a design without an answer and without a reason
- with `--designs`, an answer that is another one than in the run, or is missing there, or a part that can be made by faces and was not made that way

Runs of different designs can be shown together, if they were made by the same builds of the same kernels: `show one.json other.json`.

How it is tested: `tests/evidence.py`, with the toy kernel under several names. Each is off by less than a millionth, so that one of them is no longer right when another is left out.
