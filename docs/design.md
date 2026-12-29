# lupabench design

lupabench is a real-part qualification suite for B-rep kernels. It replays
real CAD feature histories in a kernel under test and judges each result
against the B-rep the reference kernel produced for the same history.

This document describes the DeepCAD control, the judge and its limits. See the [suites](suites.md)
and the [roadmap](roadmap.md) for the other sets.

## Purpose

Synthetic conformance suites, such as brep-conformance, test operations a
kernel author chose to test. They cannot say how often a kernel builds the
parts people actually design. lupabench measures that directly. Public
datasets hold hundreds of thousands of feature histories that a commercial
kernel (Parasolid, under Onshape) has already built. Replaying them in
another kernel and comparing the results gives one number:

> **Reference parts reproduced**: the share of parts whose replayed result
> matches the reference, among parts whose reference is usable.

The suite is kernel-neutral. It knows no kernel. A kernel plugs in through
an adapter subprocess speaking a documented JSON protocol
([`protocol.md`](protocol.md)), so the same corpus and judge can score
any kernel.

## Repository split

| Here (`esaueng/lupabench`, Apache-2.0) | In each kernel's repository |
|---|---|
| Corpus fetchers (DeepCAD; ABC STEP references) | The kernel's adapter |
| The neutral history format and converters | The kernel's CI gate and committed baseline |
| The judge and its oracle | Repro bundles for the kernel's failures (kept with results, never committed) |
| Verdicts, scoring, the ledger and the baseline gate | |
| The adapter protocol and its spec | |
| A toy adapter and synthetic fixtures for the harness's own tests | |

The judge depends on no kernel crate; its dependencies are `serde`,
`serde_json` and `sha2`. A kernel's adapter keeps its own copy of the protocol types,
so neither repository depends on the other.

## Corpora and licences

Every licence below was read at its primary source on 2026-12-20. **No
third-party dataset content is committed to this repository**, and none may
be: not models, histories, meshes, converted cases, or fixtures derived
from them. Corpora are downloaded into a cache outside version control
(`--cache`, ignored paths `cache/`, `results/`). The fixtures under
`fixtures/` are synthetic cases written for this repository.

| Corpus | Licence (primary source) | Redistribution | Commercial use | Derived data | Attribution | Decision |
|---|---|---|---|---|---|---|
| **DeepCAD code** ([github.com/ChrisWu1997/DeepCAD](https://github.com/ChrisWu1997/DeepCAD), `LICENSE`) | MIT, © 2022 Rundi Wu | Yes | Yes | Yes | Keep notice if copied | **Not used.** No DeepCAD code is copied; the JSON reader here was written from the observed format. |
| **DeepCAD data** (`data.tar`, [cs.columbia.edu/cg/deepcad](http://www.cs.columbia.edu/cg/deepcad/data.tar)) | No licence stated. The README says the histories are parsed from Onshape public documents linked from ABC, so the Onshape terms govern the models | Unclear | Unclear | Unclear | — | **Used, never passed on.** Downloaded to the cache of the machine that runs it; never committed or redistributed. |
| **ABC dataset** (code: [github.com/deep-geometry/abc-dataset](https://github.com/deep-geometry/abc-dataset), MIT; data: [deep-geometry.github.io/abc-dataset](https://deep-geometry.github.io/abc-dataset/)) | Code MIT. Data: "The copyright of the CAD models is owned by their creators. For licensing details, see Onshape Terms of Use 1.g.ii." Downloading means agreeing to it; no warranties | Per Onshape terms | Per Onshape terms | Per Onshape terms | — | **Fetcher only.** Cache only. |
| **Onshape public documents** ([onshape.com/en/legal/terms-of-use](https://www.onshape.com/en/legal/terms-of-use), effective 15 July 2020, Public Documents clause) | A Free-plan user's public document created on or after 7 August 2018, or one created before it without a LICENSE tab, is licensed to anyone accessing it "to use … without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies". Paid-plan public documents created before that date with a LICENSE tab keep the terms in their tab | Yes, for most documents | Yes, for most documents | Yes, for most documents | None required by the grant | See below. |
| **Fusion 360 Gallery** ([github.com/AutodeskAILab/Fusion360GalleryDataset](https://github.com/AutodeskAILab/Fusion360GalleryDataset), `LICENSE.md`, updated 11/2021) | Custom Autodesk licence: non-commercial research only; no redistribution of the dataset; modified versions restricted to non-commercial research; binds the user's employer; Autodesk may terminate | No | No | Non-commercial only | Required | **Not used. Incompatible** with an Apache-2.0 project used commercially. |

### What the Onshape terms allow, and what is unclear

The Onshape grant is permissive (MIT-like wording, no attribution
condition), but two points are unclear:

1. **Per-model status cannot be verified.** The grant excludes paid-plan
   public documents created before 7 August 2018 that carry a LICENSE tab
   reserving more rights. Neither ABC nor DeepCAD records the plan, the
   creation date or the LICENSE tab of each document, so no model can be
   shown to fall under the open grant.
2. **The grant is not stated as irrevocable**, and the datasets were made
   before the current terms' effective date.

**What this project does:**

- **May:** download DeepCAD and ABC into a local cache; replay and judge
  them locally and in CI runners that fetch the data themselves and keep
  no copy, not even in a CI cache;
  publish **aggregate** scores, verdict counts, failure-cause classes and
  timing.
- **May not:** commit any model, history, mesh or converted case (including
  "minimised" repros derived from one) to a repository; redistribute the
  data; use the Fusion 360 Gallery at all.
- **Not in bug reports either:** repro bundles stay under
  `results/` with the data they come from. A failure worth fixing is
  reduced to a synthetic fixture written by hand.

### Apache-2.0 compliance

- All code here is original and Apache-2.0. Nothing is copied from DeepCAD,
  ABC or any other project. Their code was read only to learn the data
  format.
- Dependencies: `serde`, `serde_json` and `sha2` (MIT OR Apache-2.0).
- Data: none committed. `.gitignore` covers `cache/`, `results/`, archives.
- A kernel adapter lives in the kernel's repository, under its licence, or
  here in `tools/`, under this one.

## Replay format

Each corpus is converted to the neutral history `lupabench.history/1`
(spec in [`protocol.md`](protocol.md)): sketch profiles of lines, arcs and
circles on right-handed frames, extruded between two offsets along the
frame normal, combined with `new`/`join`/`cut`/`intersect`.
`lupabench.history/2` adds revolve, fillet and chamfer. Edges are chosen by
where they are, never by a kernel's own numbering, and a selector that two
kernels could read differently is refused. `lupabench.history/3` adds
patterns, mirrors, shells, edits by faces, sweeps, lofts and drafts.

### DeepCAD conversion

DeepCAD's JSON (`cad_json/<chunk>/<id>.json`) was read from its observed
structure:

- Lengths are in metres; the converter writes millimetres.
- Sketch curves are in sketch-local coordinates; the sketch's `transform`
  gives the frame (`origin`, `x_axis`, `y_axis`, `z_axis`).
- An `Arc3D`, as a point set, is the counter-clockwise arc from
  `ref + start_angle` to `ref + end_angle`, where `ref` is the angle of
  `reference_vector`; its `start_point`/`end_point` are those two ends in
  either order. An arc that breaks this rule converts as malformed. `normal` does not change the point set.
- Coordinates are stored to 1e-8 m (1e-5 mm): loop ends that should meet
  miss by up to about 1e-5 mm, and are welded within 5e-4 mm; sketch frames
  are orthonormal to about 1e-8 and are re-orthonormalized.
- Arcs are stored to about 1e-5 mm, so their ends miss their circles by up
  to that much. The converter refits each arc's centre onto its chord's
  bisector so both ends lie on the circle; the move is within the data's
  precision.
- `is_outer` is unreliable (both circles of an annulus may carry it). A
  profile is an Onshape region, which is connected, so the converter takes
  the loop enclosing the most area as the outer loop and the rest as holes
  (each must lie inside it).
- An extrusion of several regions of one sketch is the extrusion of their
  union. Onshape's regions partition the sketch, so adjacent regions share
  whole boundary segments; the converter cancels each shared pair and
  chains what is left into the union's loops (taking the sharpest left turn
  where regions touch at a vertex, so every loop is simple). No point
  moves. Regions that share no segment stay separate profiles, and the
  kernel unites their sweeps.
- Extents: one-sided `[0, d]` (`d` may be negative), symmetric
  `[−d, d]` (each side gets the full `extent_one`, as the reference boxes show, and
  not half of it), two-sided `[−extent_two, extent_one]`. Only
  `ProfilePlaneStartDefinition` and `DistanceExtentDefinition` occur, with
  zero taper.
- `properties.bounding_box` is Onshape's box of the finished model. It is
  the reference.
- Some histories do not build their own reference: the dataset
  dropped features the original model had (the box is taller than
  anything the history adds). A kernel-free check catches these: when the
  history only adds material, its box is exact and must equal the
  reference's; otherwise the reference must lie inside it, and any bound it
  pulls in from the history's box must be explained by cuts, unless the
  history intersects or blends edges. The cut tools' projections on that axis must cover
  the interval from the old bound to the new one. Several cuts can reach
  it in stages. Failing cases are `reference-invalid`, never charged to
  a kernel.

### Multi-body parts

`new` starts a separate part in Onshape. An adapter may unite new
bodies with the body so far (as DeepCAD's own reconstruction does); this
does not change the box.

## The oracle

The judge reads only protocol data: measured properties and meshes. All
tolerances are relative: to the reference's box diagonal for lengths, to
the larger value for volume and area.

| Check | Reference: box | Reference: B-rep | Strict | Loose |
|---|---|---|---|---|
| Box bounds (largest bound difference / diagonal) | ✓ | ✓ | 1e-6 | 1e-3 |
| Volume (relative) | | ✓ | 1e-6 | 1e-3 |
| Area (relative) | | ✓ | 1e-6 | 1e-3 |
| Two-way surface distance (sampled, 1,024 points each way) / diagonal | | ✓ | 2.5 × deflection / diagonal + 1e-6 | 1e-2 |
| Material probes (1,024 points: a quarter offset from each mesh's surface along its normal, in or out, by 2 to 64 × the margin; half uniform in the reference box; ray parity in both meshes, those within 3 × deflection of either surface skipped): share disagreeing. At least 256 must be decided and 64 decided inside the reference's material, else `mismatch` (`probes-undecided`) | | ✓ | 0 | 1% |
| Topology: F/E/V counts and faces by surface kind | | ✓ | separates match from match-loose | — |
| Self-consistency: the result's mesh is present, non-empty and closed; it encloses a positive volume equal to the reported one to the chord error (2 × deflection × area + 1e-3 × volume, never more than 10% of the volume); its box is the reported box to 2 × deflection; its area is the reported area within 10%; the reported volume, area and face count are positive | ✓ | ✓ | must hold | must hold |
| Validity: the kernel's own checks pass | ✓ | ✓ | must hold | must hold |

Mesh deflection is 1e-3 of the part's scale: the diagonal, but no more
than ten times the smallest box extent, nor twenty times the mean
thickness volume / area of a B-rep reference, and never less than 1e-4 of
the diagonal. A 100 × 100 × 0.5 plate is meshed at 0.005 mm, not 0.14, so
its probes land inside its material. The harness reads a B-rep reference
at the dataset box's scale first, and again finer when its thickness asks
for it. A STEP file on its own has no box, so the reader is asked for the size
first, without a mesh. The result is asked for at the same deflection. Probes and samples
come from a SplitMix64 stream keyed by the case id, so a run reproduces
exactly.

The reference is held to the same self-consistency, and must be thick
enough at that deflection for 256 of its own probes to be decided, 64 of
them inside it; otherwise the case is `reference-invalid`. Material much
thinner than the part's mean thickness (a thin rib on a block) is still
skipped by the probes; the surface distance covers it.

A **box-only** match proves the part has the right extent, not the right
shape. It catches gross failures (a dropped feature, a wrong extent, a
cut that removed nothing at the boundary). It cannot see a wrong hole
inside. Every ledger records its reference kind, and box-only scores are
reported as such. The B-rep reference is the real bar.

### Verdicts

| Verdict | Meaning |
|---|---|
| `match` | Every check within its strict tolerance, topology identical |
| `match-loose` | Every check within its loose tolerance, or only topology counts differ |
| `mismatch` | A check outside its loose tolerance, an invalid result, a result with no closed mesh or inconsistent with its own mesh, or too few decided probes |
| `refused` | An operation was refused with a typed error. The row says by whom, when the adapter does |
| `unsupported-feature` | The history uses something the converter or adapter does not replay |
| `crash` | The adapter exited abnormally, answered `error`, or broke the protocol |
| `timeout` | The adapter ran past its budget |
| `reference-invalid` | The reference is missing, unreadable or invalid, has no closed mesh consistent with it, is too thin to probe, or the history does not build it |

### Grades

A verdict cannot see everything. A 1 mm hole in the wrong place on a 100 mm plate
keeps the volume, area and box, and 1,024 random points hardly ever land in it. The
pairs in `fixtures/pairs.json` show this. Each is a part before and after one edit,
written by hand, with **test points** in and out of the material that only the right
part gets right. Without them, a kernel that skips the "move a hole" edit still passes
with each of the 50 random seeds in the test.

Synthetic cases carry such points already (`expected.witnesses`), worked out from the
design and not by a kernel. The judge looks each one up in the result's mesh:

- More than a deflection from the result's surface, the side decides: right or missed.
  In the rare case that the rays do not agree on a side, the point is undecided.
- Within a deflection of it, the side proves nothing. The point is missed when the
  reference's mesh is more than three deflections away. A right part cannot do that,
  because each mesh is at most a deflection from the true surface. Otherwise the point
  is undecided.

An undecided point counts neither way, and the row and the summary say so.

The design also says how many separate closed surfaces the part has (`expected.shells`).
The judge counts those in the result's mesh. A loose piece or a stray void changes the
count, even in a part so thin that it hardly changes the volume. A surface that holds less
than the strict limit on the volume may be rounding, so it never makes a count too high.
It can still be the small void that the design asks for.

The row records how good the part is beside its verdict:

| Grade | Meaning |
|---|---|
| `right` | Every measured check within its strict tolerance, no test point missed, the right number of surfaces, and nothing against it in its own meshes |
| `close` | The same, within the loose tolerance |
| `wrong` | A check past its loose tolerance, a missed test point, a wrong number of surfaces, no usable mesh, or meshes that prove another volume, area or box |
| `invalid` | The kernel itself calls the part invalid, whatever its shape |

Topology counts do not affect a grade: another way to split the faces is not another
shape. There is no grade when no part came back, or when the reference is only a box
or is invalid. Without test points (dataset parts and STEP imports), a grade rests on
the measured checks alone.

Volume, area and box are the kernel's own numbers. The judge also works them out from
meshes of several finenesses, with an accuracy for each part. That tells a wrong
shape from a wrong number, and the row has it as `fault`: `shape`, `number`, `mesh` or
`undecided`. [A kernel's own numbers](kernel-numbers.md) has the method and its results.

A request that [must be refused](must-refuse.md) has no right part. There a refusal is a `match`, any returned part
is a `mismatch`, and the grade is `wrong` when the kernel calls it valid.

A grade never changes a verdict or a score. A baseline keeps the grades beside the verdicts, and a gate fails when
one gets worse: a wrong answer that the kernel calls valid is worse than one that it calls invalid
([change report](change-report.md#what-counts-as-worse)). Reports list the parts
that match by verdict and are wrong at a test point or in their own mesh. Held-out parts are counted there
and never named, and uploaded aggregates name none. An analytic case already turns such
a point into a `mismatch`, and an undecided one too. The same goes for a wrong number of
surfaces.

[Planted mistakes](planted-mistakes.md) measure what the grades catch. [Right work](right-work.md)
checks that they accept a right part in any valid form, and that each limit sits where it should.

### Scoring

- **Headline:** reference parts reproduced = (match + match-loose) /
  (total − reference-invalid).
- **Strict:** match / (total − reference-invalid).
- **Returned but not certified:** a body its own kernel calls invalid is a
  `mismatch`, whatever its shape. The judge still finishes its measurements
  and records in `comparison.uncertified` what they would have scored. The
  reports count how many of these bodies have the right shape, so a missing
  proof is not mistaken for wrong geometry. No score, verdict or gate uses
  that number. A box reference records nothing here.
- Reported with the verdict counts, the top causes per verdict (numbers and
  handles stripped so one failure mode is one class), and case timing.

### Held-out split

A fixed 10% of every corpus is held out: case `id` is held out when
`FNV-1a("lupabench/holdout/v1/" + id) mod 10 = 0`. The rule is fixed, needs
no list, and applies to any corpus. Runs default to the `dev` split; the
held-out split is run only when asked (`--split holdout`), for reporting,
never while fixing, and its cases never get repro bundles (in any split):
the ledger scores them, and nothing else is written. Changing the salt
starts a new held-out split and must be recorded. Anyone can work the split out
from this rule, so it guards against fixing towards those cases by accident and
hides nothing.

The rule hashes the canonical id `<chunk>/<stem>`. A case found in a
four-digit chunk directory takes that chunk, whether the corpus path names
the whole corpus or the chunk itself; a DeepCAD stem (eight digits) found
anywhere else takes the chunk its first four digits name. So pointing
`--corpus` at one chunk cannot move a case between splits.

### Selection

`--count N --seed S` draws N cases from the split by a partial
Fisher–Yates shuffle on a SplitMix64 stream keyed by `S`, then sorts them
by id. The same corpus, split, count and seed always give the same cases.
Listing rejects duplicate canonical ids before selection. Baseline creation
and gating also reject duplicate ledger rows, and a baseline must have
unique case keys.

## The ledger and the baseline gate

`lupabench run` writes `ledger.json` (one row per case: verdict, cause,
grade, kernel message, reference kind, measured differences, the result's
properties, timing), `summary.md`, and repro bundles under `repros/` for
every mismatch, refusal, crash and timeout outside the held-out split (the
converted case, the exact request line, the row). Repro bundles hold
dataset content and stay with the results.

`lupabench baseline` turns a ledger into a baseline (verdict per case).
`lupabench gate` (or `run --baseline`) fails on:

- a baseline case missing from the run;
- a case whose verdict ranks below its baseline verdict
  (match > match-loose > refused, unsupported > timeout > mismatch, crash),
  so a match that becomes loose fails;
- a case moving into or out of `reference-invalid` (the converter or the
  reference changed);
- a new mismatch or crash on a case not in the baseline.

Improvements pass, and the gate prints how many there are; refresh the
baseline then. Until that is done, those cases can fall back
without failing.

## Risks

| Risk | Mitigation |
|---|---|
| The data's licence status cannot be verified per model | No data committed; aggregate results only; repros are never shared |
| Box-only references overstate parity | Reference kind recorded on every row and in every summary; B-rep references where a file has one |
| A history that no longer builds its reference is charged to the kernel | Kernel-free consistency check marks it `reference-invalid` |
| Self-read references (the kernel reads its own reference) hide importer bugs | A separate reference reader; self-read marked in the ledger |
| Converter mistakes look like kernel failures | The rules for the format are checked against the box that comes with each history; synthetic fixtures with closed forms |
| Fixing towards the benchmark | Fixed held-out split, run only for reports, and [hidden parts](answers.md#hidden-parts) |
| Meshes are approximations | Mesh checks scaled to the deflection; exact checks (volume, area, box) are kernel-measured |
| The NYU archive hosting ABC is unavailable | The fetcher retries; DeepCAD's box reference works without it |
