# Quick check

The quick check says within minutes whether a change to a kernel broke something. It runs a fixed part of the generated pools
and compares two builds:

```sh
python3 -B tools/kernel.py run remus --quick --source ../remus --ref my-work --against main   # a commit of your own against main
```

It needs no third-party data, no reference reader and no download but the kernel itself. The run fails when a case gets
[worse](change-report.md#what-counts-as-worse) or a wrong answer is new, and the [change report](change-report.md) says what they
have in common and how to run one again.

Without `--against` it holds a kernel to [baselines](kernels.md#how-a-pool-is-held) of your own. This repository has none, so name them in
`kernels.toml` first.

## What is in it

| Pool | Cases | Of |
|---|---:|---:|
| `precision` | 180 | 1,779 |
| `boundary` | 283 | 2,520 |
| `features` | 472 | 2,288 |
| `refusals` | 578 | 1,520 |
| `live` | 918 | 2,564 |
| `richer` | 1,865 | 5,488 |
| Together | 4,296 | 16,159 |

One rule picks the cases, and it knows no kernel: **within each family, every value of every parameter is in at least six cases**, or
in all that there are if the pool has fewer. So every kind of part is there in every place, size, base part and kind of request that
the pool has. A size that varies freely counts by its power of ten. `tools/quick.py` applies the rule, and
`baselines/quick-v1.sha256` pins the result. A pool that is added later gets its quick part in the same way. [Larger parts](larger-parts.md)
have none, because one of them can take minutes.

A kernel needs no entry for it. Each pool is held as `kernels.toml` says: to `"strict"`, or to the baseline of the whole pool, of
which only the chosen cases count. A pool that is only a `"report"`, as all are in this repository, fails the quick check without `--against`, because nothing says what broke.

## Does it say the same as the whole pools?

Yes. The files are the same, and a verdict depends on nothing but the file and the kernel. The quick check and a run
of the whole pools with the same programs agreed in all 1,513 cases of the first four pools for three kernels, in every value but
the times. A test holds that for the toy kernel on every change.

## What it misses

It has a quarter of the cases (a third of `live` and `richer`), so a fault that shows in very few of them can be missing. On whole runs of many
builds it had a case from nearly every group of failures with one family, verdict and cause, and from nearly every group of cases that
changed between two builds. The number six comes from that measurement: with four, more groups were missing, and with eight none was gained.

So run the whole pools as well, for example every night.

## How long it takes

Its first four pools take a kernel between half a minute and four minutes, depending on the kernel and the machine. `live` and `richer` came later and add almost twice as many cases.
Building the kernel comes on top.
