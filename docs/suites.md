# Running the qualification suites

The Rust judge owns verdicts. A manifest describes exactly one experiment. Every
record has a stable ID, a source revision, licence context and a content digest.
Use a new output directory per run. Keep caches, third-party inputs, reports and
repros private. None of the commands below changes a committed baseline.

## Local setup

Build the CLI and supply an executable implementing the existing `lupabench/1`
protocol. The examples use `ADAPTER` for its absolute path. Use paths without spaces
in adapter commands. The optional OCCT executable is a separate Linux C++17
program. It needs the Open CASCADE data exchange and modelling headers/libraries,
nlohmann JSON headers, GCC and TBB. On Ubuntu the development packages are
`libocct-data-exchange-dev nlohmann-json3-dev libtbb-dev`. No kernel is linked
to LupaBench. Use a trusted build and pin it for comparable runs.
In the hello response, identify the underlying kernel first, ahead of any role
or wrapper suffix. The runner rejects identical command fingerprints and matching
kernel families, including OCCT and Open CASCADE aliases. Independently verify
the engines behind wrappers. A subprocess cannot attest to its own independence.
Keep executable files, linked libraries, scripts and environment fixed during a run.

```sh
cargo build --release --locked --bins
cli=target/release/lupabench
sh tools/occt/build.sh /usr target/occt-reference --test-part
python3 -B tests/suites.py "$cli" target/release/lupabench-toy-adapter target/occt-reference
python3 -B tests/mistakes.py "$cli" target/release/lupabench-toy-adapter
python3 -B tests/right_work.py "$cli" target/release/lupabench-toy-adapter
python3 -B tests/repeat.py "$cli" target/release/lupabench-toy-adapter
```

## Original cases

The generator only needs Python 3.11 or newer. Precision uses millimetres, analytic
area, volume, bounds and material/void witnesses. Its score verifies those
properties. It cannot prove arbitrary surfaces equivalent. Synthetic runs a
second construction in a different adapter and qualifies it against the same
kinds of analytic constraints before comparing the candidate to its full body.
The included OCCT implementation handles the generator's centred rectangular and
circular prisms on translated XY planes. It rejects other sketches. Bolts and
placements are lowered to ordinary v1 operations. The ten families are blocks,
discs, tubes, drilled plates, pockets, shafts, flanges, ribs, housings and thin
plates. Their variations exercise a limited vocabulary. They are not 100,000
independent engineering designs. See [the roadmap](roadmap.md) for expansion.

```sh
python3 -B tools/suites.py precision --count 2000 --output cache/precision
python3 -B tools/suites.py synthetic --count 100000 --output cache/synthetic
"$cli" run --suite cache/precision --adapter "$ADAPTER" --output results/precision
"$cli" run --suite cache/synthetic --adapter "$ADAPTER" --count 1000 --seed 1 \
  --reference-adapter target/occt-reference --output results/synthetic
```

Without `--reference-adapter`, a Synthetic case is held to its formulas and witnesses alone, as in Precision. The
[comparison of kernels](compare-kernels.md) does that, because Open CASCADE cannot be scored against its own parts.

Generation counts include held-out cases. Selection defaults to dev. A suite
request larger than the split fails. List the selection with `list --suite DIR`.
Each suite directory contains a `manifest.json` tagged `lupabench.suite/1` with
`suite`, `source`, `license` and `entries` (ID, SHA-256 pairs). Files are
`cases/ID.json` for generated parts and `cases/ID.step` for imports. Generated
JSON extends the neutral case with `parameters` and an `expected` object containing
`bbox`, `volume`, `area` and `witnesses` (point, material boolean pairs). An optional
`clearance` says how far (mm) every witness is from the surface, at least. Meshes
are then asked for at a quarter of it or finer, so a coarse `--deflection` cannot turn
a right result into a mismatch. A clearance under a millionth of the box diagonal makes
the case invalid. An optional `shells` says how many separate closed surfaces the part
has: one for a solid, and one more for each further body or closed void. Any other
number is a mismatch, even if the piece is too small for every other check. Extra pieces
of less than a millionth of the volume are taken for rounding. A case that is edited by its faces also has
`rebuilt`, a history of the finished part without an edit. LupaBench does not read it, and no kernel gets it.

An analytic case shows only what its witnesses show: two parts with equal volume, area
and box match if no witness tells them apart. So the generators put witnesses on both
sides of a feature's walls, all around it. [Planted mistakes](planted-mistakes.md) test
whether that is enough.
In a synthetic case the witnesses and the number of surfaces first qualify the reference
part. The candidate is then held to them too, which sets its [grade](design.md#grades)
and not its verdict.
Keep the directory immutable throughout a run. Missing and modified inputs fail
preflight. Invalid or unavailable references are recorded separately.

## External STEP import

Use a local directory of exported STEP files or training Parquet shards from
[Zero-to-CAD 100K](https://huggingface.co/datasets/ADSKAILab/Zero-To-CAD-100k)
(Ataei et al., Autodesk Research, [Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0))
or [ARCADE](https://huggingface.co/datasets/DeCoDELab/ARCADE)
(DeCoDELab, StepCAD, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)).
Retain notices and identify extracted or transformed material when sharing.
The input directory must be specific to the declared training source and revision.
Only Parquet needs the optional PyArrow package. The loader projects the STEP
column and never runs a dataset's Python programs. A content hash determines
membership even after renaming duplicate STEP files.

`tools/imports.sh` downloads the pinned shards of one source (2.1 GB for ARCADE, 0.4 GB
for Zero-to-CAD), checks them against `baselines/import-sources.sha256` before anything
reads them, and extracts the pool that the import runs use. Other files in the folder are
ignored. `baselines/import-v1.sha256` pins the pools.

```sh
python3 -m venv target/import-venv
target/import-venv/bin/pip install --require-hashes --only-binary :all: \
  -r tools/requirements-import.txt
sh tools/imports.sh cache arcade target/import-venv/bin/python
sh tools/imports.sh cache zero target/import-venv/bin/python
```

To use other shards, package them yourself:

```sh
python3 -B tools/suites.py external --input "$TRAINING_SHARDS" --source zero \
  --revision "$SOURCE_COMMIT" --count 1200 --output cache/zero
"$cli" run --suite cache/zero --adapter "$ADAPTER" --count 1000 \
  --reference-adapter target/occt-reference --output results/zero
```

Use `--source arcade` for ARCADE geometry shards. Both adapters receive the
same STEP, options and deflection via the existing reference request. A failure
of the independent reader is an exclusion. A candidate import refusal counts
against the candidate. So does a body that the candidate returns and calls invalid. The
reports also say how many of those have the right shape ([STEP import](campaigns.md#step-import)). This measures import only. Neither source replaces missing
ABC references. Record the input file list alongside the manifest for provenance.

## Shards and gates

```sh
for i in 0 1; do
  "$cli" run --suite cache/precision --shard "$i/2" --adapter "$ADAPTER" \
    --output "results/p$i"
done
"$cli" merge --suite cache/precision --output results/combined \
  results/p0/ledger.json results/p1/ledger.json
"$cli" baseline --ledger results/combined/ledger.json --output results/candidate.json
"$cli" gate --ledger results/precision/ledger.json --baseline results/candidate.json
```

The gate fails when a case is [worse](change-report.md#what-counts-as-worse) than in the baseline. In place of
`gate`, `changes --before results/candidate.json --after …` lists every change as JSON.

Selection happens once logically before round-robin partitioning. Retry a failed
shard in a fresh directory. Merge checks every expected ID against the manifest,
the split and the seed, and requires identical adapter builds. Repros stay with
the shards. Gate permits a new candidate build but checks task, reader, judge,
tolerances, budget and input identity. Preserve the existing default box controls.
ABC runs fingerprint the selected histories and ordered STEP contents, including
missing references. Older B-rep ledgers without input and reader provenance need a
fresh baseline. A self-read ABC gate also pins the build used to read the STEP.
A split hash does not replace independent review of near duplicates.

## Intelligence

```sh
python3 -B tools/intelligence.py --ledger results/zero/ledger.json \
  --output results/zero-analysis --explore-seed 42
```

Open the resulting `index.html` locally. The JSON groups causes, IDs, family
coverage and observed kernel timings. `--deepcad DIR` optionally checks a local
DeepCAD corpus for an unused trailing sketch. That is a diagnostic lead only.
Mixed and held-out ledgers are refused. There is no model or network dependency.

For optional local inference install [llama-cpp-python](https://llama-cpp-python.readthedocs.io/en/latest/)
(tested with 0.3.38) in a dedicated Python environment and supply a local,
chat-capable GGUF model. The example limits inference to four CPU threads and
uses a JSON schema for decoding. A repeated hypothesis in the verification
field stops exploration and leaves the response in the audit. Check every
claim against the saved evidence. Even well-formed output can invent causes.
Use an absolute interpreter and paths. Place the advisor command last.

```sh
python3 -B tools/intelligence.py --ledger results/precision/ledger.json \
  --output results/advice --explore-seed 73 \
  --advisor "$PYTHON" "$PWD/tools/local_advisor.py" "$MODEL_GGUF"
```

The advisor is explicitly trusted local software, not a sandbox. It receives one
JSON prompt with bounded categories and aggregate counts only. It must return
JSON strings `model`, `version`, `hypothesis`, `verify` and optionally a
`proposal` object with one known family and scale in [0.1, 10]. The prompt,
response or failure and elapsed time go to a separate audit file. The model
never controls a command or an output path. A fresh development seed produces
25 proposed designs. Run them through the synthetic suite and inspect them before
considering adoption. No proposal enters an existing benchmark.

For an original tube, plate or flange mismatch or refusal, try successively
smaller prefixes of the hole pattern. The original must reproduce and the
same failure class must survive, including the exact witness for material
failures. This reducer does not claim a global minimum.

```sh
python3 -B tools/minimize.py --ledger results/synthetic/ledger.json \
  --suite cache/synthetic --id "$FAILED_ID" --cli "$cli" --adapter "$ADAPTER" \
  --reference-adapter target/occt-reference --output results/reduction
```
