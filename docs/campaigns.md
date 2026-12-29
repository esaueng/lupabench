# Campaigns, exchange trials and diagnostics

These tools sit around the Rust judge. None of them changes a verdict, a tolerance
or a baseline. They need Python 3.11 or newer. Campaigns also need a POSIX system
and GNU `time`. See [Running the qualification suites](suites.md) for the inputs
and the [roadmap](roadmap.md) for the rules.

All of them evaluate development cases only and refuse a ledger that contains a
held-out case. Dataset files mix both splits, so finding the selected rows hashes
every STEP and can decode neighbouring programs in memory. Those rows are never
converted, evaluated, stored or shown. Keep all output private. It can hold
third-party geometry.

## Recoverable campaigns

```sh
python3 -B tools/campaign.py --suite cache/synthetic --cli "$cli" \
  --adapter "$ADAPTER" --reference-adapter target/occt-reference \
  --environment "ubuntu-24.04/occt-7.6.3" --shards 48 --jobs 6 \
  --output results/synthetic-campaign
python3 -B tools/report.py --suite cache/synthetic --cli "$cli" \
  --campaign results/synthetic-campaign --output results/synthetic-report --require-strict
```

A campaign pins the digests of the executables and manifest, the selection, the
job settings, the host and the environment label. It runs one shard at a time and
publishes each finished shard with a receipt. After an interruption run the same
command again. It verifies every cached shard and input, then continues. Changed
binaries, inputs, settings or host are refused instead of mixed. `--environment`
is a label you supply for whatever the digests cannot see, such as shared libraries.

`report.py` repeats the selection and checks each shard against the merged ledger.
It reports verdicts per family, case and kernel time, CPU time and peak memory, and
which history constructs the pool exercises, fewest designs first. An unexercised
construct is untested however good the score is. The [change report](change-report.md)
compares two kernel builds on an identical experiment.
`report.json` names the cases whose face types differ. `aggregate.json` holds their
number instead and names no case.

## Boundary cases

```sh
python3 -B tools/precision.py --output cache/boundary
```

This Precision pool holds 700 groups of four related cases. A group is one design
at three scales and once far from the origin, in rotated frames. Every group stays
on one side of the held-out split. Gaps range from 0.002 to 0.5 of a unit on parts
about 20 units across.

| Family | Tests |
|---|---|
| `sleeve` | Thin walls between concentric cylinders |
| `ligament` | Two holes that almost touch |
| `shoulder` | A step in a shaft that almost vanishes |
| `islands` | A narrow cut that leaves two bodies |
| `lens` | The sliver where two cylinders intersect |
| `obround` | Tangent lines and arcs with an inner loop |
| `twins` | One feature with two profiles that almost touch |

Volume, area, bounds, witness points and face types come from closed forms. The
face types are a supplementary check in the report and never affect a verdict.
Witnesses beside the walls of a `sleeve`, `ligament`, `shoulder` or `islands` case show
where each feature stands. Such a case states how far its witnesses are from the surface,
so the mesh is fine enough for them. The gap between `twins` is too narrow for a point.
Its area, its face types and the number of separate bodies check it.
`baselines/generated-v1.sha256` pins the manifests of the generated pools with version 1 histories.

## Version 2 cases

```sh
python3 -B tools/features.py --output cache/features
```

This Precision pool holds 640 groups of four related cases, scaled, rotated and
moved like the boundary cases. Every history uses `lupabench.history/2`. Features
take from 1% to 90% of the room they have. A feature in the wrong place can keep the
volume, area and box, so witness points show where each one is: which edge is blended,
which way a part faces, and where a hole, boss or groove stands to within a quarter of
its radius. Each case states how far its witnesses are from the surface.

| Families | Tests |
|---|---|
| `ring`, `cone`, `dome`, `ball`, `torus` | Full turns that make each kind of surface |
| `sector` | Part turns into every quadrant, forwards and backwards |
| `groove` | A turned cut |
| `rounded`, `pebble`, `cove` | Straight fillets, all twelve edges with their corners, and a concave edge |
| `rim`, `root` | Fillets around a convex and a concave circle |
| `bevel`, `crown`, `facets`, `sink` | Chamfers on one edge, a rim, all twelve edges and a hole |

All values come from closed forms, and each selector type is used.
`baselines/generated-v2.sha256` pins the pool. The version 1 pools keep their
digests.

The pool never uses the `intersect` operation, inner loops, several profiles in one
feature, or two blends with different radii in one part.

## Version 3 cases

```sh
python3 -B tools/richer.py --output cache/richer
```

This Precision pool holds 1,536 groups of four related cases, scaled, rotated and moved like those of version 2. Every history uses
[`lupabench.history/3`](protocol.md#version-3-lupabenchhistory3), but for most of the corners at the end, which need only version 2. It grows as more steps join that version, and the cases that are there
already stay as they are. The first 576 groups have patterns, mirrors and shells:

| Families | Tests |
|---|---|
| `row`, `grid` | Up to 40 holes in a line, close together or far apart, and up to 1,000 studs in straight or slanted rows |
| `bolts`, `fan` | Up to 24 holes all the way round, either way, and blades that go only part of the way round a hub |
| `pads` | Copies that overlap, touch, or are a thousandth of their width apart |
| `posts` | A boss with its hole, its fillet and its chamfer, copied together |
| `halves`, `pair` | A part mirrored across its own face, and across a gap by a plane that leans |
| `hands` | A pocket and a turned groove that differ from their mirror images |
| `wheel` | A piece of a ring copied all the way round, so that the pieces close it, or nearly |
| `ends` | A pattern of holes and its first hole, mirrored to the other end of a shaft |
| `tray`, `tank`, `channel` | Hollow boxes with one open side, none, and two or three |
| `sieve`, `cells` | Rows of holes and of ribs in a hollow box |
| `hive` | Hollow boxes copied so that neighbours share a wall |
| `cup`, `bowl` | Round, leaning and ball-shaped walls |
| `tub`, `pan` | Rounded edges with a radius above, equal to and below the wall |
| `step`, `bored` | A boss that is hollow too, or too thin for that, and a hole that gets a wall |
| `ell` | An inside corner, whose wall is sharp and not round |

The next 432 have [edits](protocol.md#edits) of the finished part by its faces:

| Families | Tests |
|---|---|
| `lift` | A face under a boss and around a blind hole, moved up to their ends, exactly to them and past them |
| `crossed` | A face that comes down to a hole across its way, opens it and passes it |
| `terrace` | The lower and the upper one of two steps, up to the very level of the other |
| `leaning`, `bevelled` | A face between leaning ones, or beside chamfers that stay in their planes, go along or vanish |
| `rims`, `mouth` | Rounds that go along: all twelve of a block, a rim, upright ones, and those at a hole and at a foot |
| `wider` | A hole or a boss with another radius, until it cuts the side of the part or another hole |
| `depth`, `walls` | The floor of a pocket until it is flush or breaks through, and its walls, alone and together |
| `wander`, `shifted` | A hole that goes to where the part is thicker, over an edge and into another hole, and a whole boss with its rounds and its hole |
| `filled`, `bared` | Holes, pockets, slots, bosses, ribs and steps that are taken away, also with their rounds and where they cross another hole |
| `sharp`, `rounder`, `bevels` | Rounds and chamfers that are taken away or resized: one of several, one that names a whole outline, and all |
| `later` | Copies and mirrors after an edit, one copy of a row taken away, an edited shell, and edits one after another |

In the next 120, holes, slots and chamfers cross the way of the edited face:

| Families | Tests |
|---|---|
| `behind` | The floor of a hole or a pocket that goes right through a tunnel or a slit, in part or all of its width, and on behind it |
| `aside` | The same for walls: of a pocket and of a step through an upright hole, of a hole that gets wider than a slot beside it is far away, and a roof through a round tunnel |
| `notched` | A hole or a slot across a chamfer that goes along, stays in its plane, gets another size or vanishes |
| `tilted` | Leaning holes, also blind ones: moved aside with a long slide along themselves, made wider, to a thicker or a thinner step, over an edge and into another hole |
| `rejoined` | Faces that a groove, a channel or tunnels cut in pieces, which grow together on the way |

The next 216 have extrusions up to a face, sweeps, lofts, drafts and unequal chamfers:

| Families | Tests |
|---|---|
| `upto` | A post, a pocket and a web that end at a flat face, a leaning one, a rod, the wall of a hole, a cone, a ball or a ring. Some end beside the face, in its plane, and some name the far side of a rod and end at the near one |
| `piped` | Pipes, bars, angles and half discs along lines and arcs: one bend, two in a plane or in none, closed ones, and a channel through a block |
| `framed` | The same around sharp corners of 30° to 150°, also with hardly any room between two of them, picture frames with three, four and six sides, and corners beside bends |
| `hopper` | Lofts with flat sides: straight and shifted ones, with a hole, with a waist or a belly, to a leaning section, and to a point at one end or at both |
| `funnel` | Lofts with curved sides: between circles that stand beside each other, between round corners of other radii, to a triangle or a square that is turned on the way, and cut out of a block |
| `drafted` | One wall of a block, all of them, those of an outline with round corners, and one that leans already, about a plane at the foot, halfway or at the top, and both ways |
| `drawn` | The same for a hole, a boss, a pocket, and walls with a hole across them |
| `uneven` | One edge, two that meet, a tangent outline, the rim and the foot of a boss, the rim of a hole, and an edge that is not square. With two distances and with an angle, from either side |
| `copied` | One of these steps, mirrored, in rows and all the way round |

The last 192 have fillets that [meet at corners, run into something or use up a face](protocol.md#where-edges-end-and-meet):

| Families | Tests |
|---|---|
| `peak` | Every edge of a pointed solid, or of a hollow with that shape, with three, four or five edges at the tip. Upright, leaning, and so long that no ball touches more than three of the faces there |
| `bin` | The floor, the mouth and the upright edges of a pocket: in one step, and one after the other with different radii, in both orders |
| `nook` | The same for a bracket shaped like an L: its inside corner, and the edges of its ends that run into it |
| `stand` | The same for a square boss on a plate: its foot, its top and its upright edges |
| `order` | The three edges at one corner of a block: alike, with different radii, two before the third and the third before the two |
| `stop` | An edge that ends at a slanted face, a slanted wall, a round post, a hole, a boss or a slot. Some of these are hardly wider than the fillet |
| `brink` | Fillets that take 90% of a face, or all of it: of a plate, a bar, a step, a slot, a disc, a rod, a boss and a round groove |
| `again` | A second fillet beside an earlier one on the same face, in both orders, that leaves a tenth of the face or nothing. And one around the end of a bar whose upper edges are rounded already |

Where a ball follows the crease between two fillets, volume and area are integrals along the way of its middle, like those of a sweep. Test points stand at each corner itself. Some of them
are only 0.15% to 0.4% of the radius away from the round face, because a section straight across a crease, or a patch over a corner, is hardly farther off than that. Fillets that need
101% to 300% of a face are among the [requests that must be refused](must-refuse.md).

Each edited part is drawn twice: with its old sizes for the steps before the edit, and with the new ones. The second drawing gives the numbers and the test points, and comes with the case as
`rebuilt`: a history of the finished part without an edit. No kernel gets to see it. Two kernels that share no code were used to check these histories, so a miss on
the edited case is one of the edit.

The volume and the area of a sweep or a loft are integrals along its outline, worked out to the last digits of a double.

All values come from closed forms, and `baselines/generated-v3.sha256` pins the pool. Walls take from 1% to 45% of the room they have, and up to 80% in a ball.
Test points stand on both sides of every wall, inside and outside, and in the corner where a rounded wall would leave a hollow. Every copy has a test
point of its own.

An agent wrote an adapter for each of two kernels from the protocol alone, and neither saw the generator. That tests whether the protocol says enough. **The test points at the
corners matter:** by volume and area alone, some wrong corners would pass as right.

One loft is left out: **a square that becomes round.** The kernels match a line with an arc in different ways, and the [protocol](protocol.md#loft) does not decide it.

## Exchange trials

```sh
# Construct, export, check the STEP with another kernel, then import it again.
python3 -B tools/exchange.py --cli "$cli" --suite cache/synthetic --count 100 \
  --adapter "$ADAPTER" --reader target/occt-probes --exporter "$EXPORTER" \
  --output results/roundtrip
# Convert dataset programs, check them against their own STEP, then replay.
python3 -B tools/exchange.py --cli "$cli" --suite cache/arcade --count 1000 \
  --adapter "$ADAPTER" --reader target/occt-probes --training "$TRAINING_SHARDS" \
  --output results/arcade-replay
```

`exchange.json` counts each stage separately. A case moves on only after a strict
match at the previous stage. The second kernel must reproduce the supplied STEP
from the converted history before the candidate sees that history.

Campaigns, trials, probes and adjudication stop if an executable, or a symlink that
leads to it, is rebuilt, replaced or renamed while they run, even if the original is
put back. Campaigns also compare the build recorded in each shard. None of this covers
the shared libraries, scripts or other files an executable loads, or every way to swap
the folder around it. Keep those fixed. Adapter and reader paths cannot contain spaces.

Dataset programs are parsed as text and never executed. A program converts only if
every statement is understood, so one unsupported call refuses the whole program.
Most of the rest use splines, mirrors, sweeps or tapers, which the converter does
not read. Never read a replay rate without the conversion rate beside it.

On 1,000 ARCADE development programs, 226 convert. ARCADE's own STEP files
were written by Open CASCADE. So when that kernel reproduces them, it checks the conversion, and is
not a second opinion on a blend's shape.

`tools/remus/export.rs` is an exporter for Remus. See the next section to build it.

## Advanced operations

A two-part assembly is in no history version. It exists only as
`lupabench.probe/1` fixtures, beside simple forms of sweep, loft, face pull,
revolve, fillet, chamfer and shell that predate versions 2 and 3.
They are sent only to an adapter that lists that capability, so existing adapters
are unaffected.

```sh
sh tools/occt/build.sh /usr target/occt-reference --probes
python3 -B tools/probes.py --adapter "$PWD/target/occt-probes" --samples 40 \
  --output results/occt-probes.json
```

Each sample varies the dimensions, including blends close to the far edge and thin
or thick walls. Volume, area and bounds are compared with closed forms. An edge is
selected by its two endpoints and a planar face by its centroid and normal. No
match or more than one match is a refusal. Topology numbers are never used.

These are simple fixtures on a single block or profile. Passing them shows that an
operation works, not that it survives inside a real part.

The Remus adapter does not list the capability. To run the probes in Remus,
copy the example into a separate checkout of it. This changes nothing in Remus.

```sh
cp tools/remus/export.rs "$REMUS/tools/lupabench-adapter/examples/lupabench_export.rs"
cp tools/remus/probes.rs "$REMUS/tools/lupabench-adapter/examples/lupabench_probes.rs"
(cd "$REMUS" && cargo build --release -p remus-lupabench-adapter --examples)
```

## Investigating failures

`adjudicate.py` replays saved ABC mismatches in a second kernel. `repeated` means
that both kernels miss the STEP on the same property with equal volume and area.
That points to the history, its conversion or the STEP pairing. It does not say
which one, and it does not clear either kernel.

`assess.py` scores a local model and a fixed rule against those labels. The model
sees aggregate groups only and may abstain. `sections.py` draws aligned sections of
a reference and a replay, with sampled deviations in millimetres.

## STEP import

Open CASCADE 7.6.3 is the independent reader of the `arcade` and `zero` pools. Files without a usable reference are excluded and counted. The mesh follows the size of the part, and the
reader has to agree with [its own meshes](kernel-numbers.md#step-imports).

A kernel can return a body for a file and then call it invalid, for example because it
cannot prove that an edge and its curve on a face agree. The score treats such a body
as a mismatch, because its own kernel does not stand behind it. The judge measures it
anyway, with the same checks and limits as any other result, and the reports count how
many have the right shape. *Same* would have been a strict match, *close* a loose one.
That separates a missing proof from wrong geometry. It never changes a verdict, a
score or a gate.

Read the import rate and the shape counts together. A right shape without a proof is
still a file that users of the kernel cannot rely on.

## All pools of a kernel

`tools/qualify.sh` prepares, runs and reports each pool of a kernel in turn. `python3 -B tools/kernel.py run KERNEL` [calls it](kernels.md#run-one). One failing pool does not
stop the others. The run fails when:

- a result is worse than the [entry of the kernel](kernels.md#how-a-pool-is-held) allows;
- a pool cannot be prepared, no longer matches its pinned digest, or does not finish.

Import rates are reported and never fail the run.

**To run them on a schedule**, keep the results out of reach. A log, a job summary and an artifact of a public repository can be read by anyone, and
a pull request from a fork can read its caches. Download third-party data for each run, and never upload or cache it. Held-out cases never belong in a scheduled run.
Run them on the same kind of machine every time, because another [math library](same-result.md) can move a borderline case.
