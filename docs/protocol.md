# The lupabench adapter protocol, `lupabench/1`

A kernel takes part in lupabench through an **adapter**: a program that
replays a history in the kernel and measures the result. The harness never
links a kernel, and a kernel never links the harness. Everything crosses
this boundary as JSON.

## Transport

- The harness starts the adapter once per request, with the command line it
  was given (`--adapter "path/to/adapter arg …"`, split on whitespace).
- It writes **one request**: a single line of JSON terminated by `\n`, to
  the adapter's stdin, then closes stdin. The adapter should read all of
  it; the harness writes from its own thread, so an adapter that never
  reads cannot stall the harness, only time out.
- The adapter writes **one response**: a single JSON object to stdout
  (trailing whitespace is ignored), and exits with status 0.
- Anything on stderr is ignored, except that the last lines are kept when
  the adapter crashes. Only the last 1 MiB of stderr is kept.
- The adapter runs in its own process group. When it exits, runs past its
  budget, or overflows stdout, the harness kills the whole group, so
  nothing the adapter starts outlives the request. A helper that must
  outlive it has to leave the group and close the adapter's stdout and
  stderr; a pipe still held open at the budget is a `timeout`.
- The harness kills a request that runs past its budget (`--timeout-ms`,
  default 60 s) and records `timeout`. A non-zero exit, a signal, more than
  256 MiB on stdout, or output that is not a response is recorded as
  `crash`.

One process per request isolates crashes and memory, and lets the harness
kill a stuck kernel. An adapter needs no state between requests, unless it
offers [jobs](#jobs): those keep one process and one part for many requests.

Every request and response carries `"protocol": "lupabench/1"`. An adapter
must answer a request of another version with `error`. Readers ignore
fields they do not know, so later revisions of version 1 may add optional
fields.

Units: millimetres throughout. Angles: radians.

## Requests

Every request has an `op`.

### `hello`

```json
{"protocol": "lupabench/1", "op": "hello"}
```

The adapter names itself:

```json
{"protocol": "lupabench/1", "status": "hello", "kernel": "remus",
 "version": "0.1.0", "capabilities": ["extrude"]}
```

`capabilities` lists the feature types it replays. It is advisory: the
harness still sends every case, and the adapter answers `unsupported` for
what it does not replay.

The optional field `jobs` lists the requests of a [job](#jobs) that it takes.

### `replay`

```json
{"protocol": "lupabench/1", "op": "replay", "id": "9999/00000001",
 "history": { … lupabench.history/1, /2 or /3 … },
 "options": {"deflection": 0.05, "mesh": true}}
```

Build the history in the kernel and measure the final body (below).
`options.deflection` is the chordal deflection for the mesh, in mm (the
harness derives it from the part's size and thickness). The harness always
asks for the mesh (`options.mesh: true`) and the judge requires it: a
result without a closed, non-empty mesh is a `mismatch`. Only when
`options.mesh` is false may an adapter omit the mesh.

The harness may send the same request again with a finer `deflection`, each time a quarter of the
one before, to [check the reported numbers](kernel-numbers.md). Most parts need one or two more
meshes, and four at most. It asks for the same part, so the numbers have to be the same too. An
adapter that cannot make a finer mesh may refuse: the verdict and the time rest on the first answer.
The further ones may take five times the limit of a case, and ten minutes at most. No answer may be
longer than 256 MiB.

### `reference`

```json
{"protocol": "lupabench/1", "op": "reference", "id": "9999/00000001",
 "files": ["/abs/path/00000001_….step"],
 "options": {"deflection": 0.05, "mesh": true}}
```

Read the files (STEP) with the kernel's importer, and measure all their
solids together as one body, with its mesh. A reference without a closed,
non-empty mesh consistent with its measured properties is
`reference-invalid`. The harness may ask for the reference twice: at the
dataset box's scale, then finer when the part is thinner than its box. For a
STEP file on its own it first asks for the size, with `options.mesh` false, and
then for a mesh that fits it. A run names a **reference reader** separately
from the kernel under test (`--reference-adapter`); when it does not, the
kernel under test reads the reference too and the ledger marks the
reference `brep (self-read)`, since the importer then judges its own kernel.

## Responses

Every response has a `status`.

| `status` | Meaning | Fields |
|---|---|---|
| `hello` | Identification | `kernel`, `version`, `capabilities`, `jobs` (optional) |
| `ok` | Built and measured | `body` |
| `done` | A step of a [job](#jobs) is done | `ms` (kernel time, optional) |
| `cancelled` | A step of a job was given up, and the part is as it was before | |
| `refused` | An operation was refused with a typed error | `stage` (`profile`, `extrude`, `boolean:cut`, `import`, `measure:volume`, …), `reason` (the kernel's message), `by` (`kernel` or `adapter`, optional) |
| `unsupported` | The history uses something the adapter does not replay | `feature`, `reason` |
| `error` | The request was malformed, or the adapter failed internally | `reason` |

`refused` is a kernel limit, and counts against the kernel, unless the
request [must be refused](must-refuse.md). `by` says who refused: `kernel`
when the kernel was asked and gave an error or nothing at all, and `adapter`
when the adapter stopped before it asked. A size of zero or below, an outline
that does not close and a cut that leaves nothing are all `refused`, not
`error`. `unsupported`
says the adapter does not attempt the feature at all. `error` is recorded
as a crash.

### The body

```json
{"volume": 1234.5, "area": 678.9,
 "bbox": {"min": [0, 0, 0], "max": [10, 20, 30]},
 "faces": 6, "edges": 12, "vertices": 8,
 "face_kinds": {"plane": 6},
 "valid": true,
 "invalid_reason": null,
 "mesh": {"positions": [x0, y0, z0, x1, …], "indices": [0, 1, 2, …]},
 "ms": 12.3}
```

| Field | Contract |
|---|---|
| `volume` | Enclosed volume, mm³, as the kernel measures it (exactly, where it can). |
| `area` | Boundary area, mm². |
| `bbox` | Tight axis-aligned box of the boundary. Exact where the kernel can make it so (lines, circles, ellipses); a sampled box must say so in the adapter's documentation. |
| `faces`, `edges`, `vertices` | Distinct topological entities of the body. |
| `face_kinds` | Faces by surface kind: `plane`, `cylinder`, `cone`, `sphere`, `torus`, `bspline` (any freeform surface), `other`. |
| `valid` | The kernel's own validity checks pass. `invalid_reason` gives the first failure. |
| `mesh` | A triangle mesh of the boundary within `deflection` of it: closed, consistently wound with normals pointing out of the material. Vertices may be repeated. Those with the same coordinates, bit for bit, count as one. If that leaves open edges, the judge joins the corners on them that differ by rounding or in the sign of a zero: a group that all lies within a billionth of the mesh's diagonal along each axis. A corner may stay open when a different one is within three billionths of the diagonal along every axis. A triangle with two such vertices, as at the pole of a sphere, has no area and is ignored. |
| `ms` | Kernel time for the request, ms (optional). |

Numbers must be finite. A body with several solids (a multi-body part) is
measured as their sum: volumes, areas and counts add, boxes join, meshes
concatenate.

## What the judge does with it

The judge never re-measures a body with a kernel. It compares the
properties, then reads the meshes on its own: a two-way surface distance
sampled over both meshes, and material probes (points classified inside or
outside both meshes by ray parity). It also holds each body to its own
mesh: the mesh must be present, closed, enclose a positive volume equal to
the reported one to the chord error (never more than 10% off), have the
reported box to the deflection and the reported area within 10%; the
reported volume, area and face count must be positive. See `design.md`, "The oracle".

## Jobs

In a [job](jobs.md) one process opens a part, edits it step by step and saves it. An adapter that can do that says so in its answer
to `hello`:

```json
{"protocol": "lupabench/1", "status": "hello", "kernel": "springrep", "version": "2.6.1",
 "capabilities": ["extrude", …], "jobs": ["open", "edit", "measure", "export", "cancel"]}
```

`open`, `edit` and `measure` are needed for any job. Without `export` a job ends where it saves the part, and without `cancel` a slow
step is given up by ending the process. An adapter that lists nothing stays as it is, and its jobs are `unsupported-feature`.

### How they are sent

- The harness starts the adapter once and keeps its stdin open. Each request is one line. The adapter answers each with **one line** of JSON,
  at once and in the same order, and flushes it.
- The next request comes after the answer to the one before. Only `cancel` comes in between.
- When stdin closes the job is over, and the adapter exits with status 0. Until then it keeps running, whatever it had to refuse.
- Each answer has the time limit of a case, and the limits on output hold for each answer. After a timeout or a crash the part is lost, and the
  job ends there.

Every other request may come in between and has no effect on the part of the job. So the same loop serves both ways: read a line, answer it, and stop at the
end of the input.

### Requests of a job

```json
{"protocol": "lupabench/1", "op": "open", "id": "job-plate-7", "history": { … }}
{"protocol": "lupabench/1", "op": "open", "id": "job-plate-7", "files": ["/abs/path/part.step"]}
{"protocol": "lupabench/1", "op": "edit", "history": {"format": "lupabench.history/3", "id": "job-plate-7", "features": [ … ]}}
{"protocol": "lupabench/1", "op": "measure", "options": {"deflection": 0.05, "mesh": true}}
{"protocol": "lupabench/1", "op": "export", "file": "/abs/path/part.step"}
{"protocol": "lupabench/1", "op": "cancel"}
```

| `op` | What it asks for | Answer |
|---|---|---|
| `open` | Build the history, or read the file as `reference` does. That is the part from now on | `done` |
| `edit` | Carry out the features on the part, as if they followed the steps that made it | `done`, or `cancelled` |
| `measure` | The part as it is now, like the body of `replay`. It changes nothing | `ok` |
| `export` | Write the part to this file, as STEP in millimetres. It changes nothing | `done` |
| `cancel` | Give up the request that is being worked on | None of its own |

- **All or nothing.** After `refused`, `unsupported`, `error` or `cancelled` the part is exactly what it was before the request. That holds for an edit
  whose first feature could be done and whose second could not, and for an `open` that fails.
- **An edit knows the part and not its history.** The part may come from a file. So a pattern or a mirror can name features of the same edit only, or take the whole
  body. A name may be used again in the next edit.
- **A cancel is for the request that was read last.** The adapter answers that one with `cancelled`, as soon as it can. If it was done
  in the meantime it answers `done`, and the edit counts. A cancel that arrives after the answer does nothing, and nothing later is stopped by it.
- **To hear a cancel, an adapter has to read while it works.** One with a single thread, as in a browser, cannot do that, and leaves
  `cancel` out of its list. The harness then ends the process and opens a saved copy of the part in a new one.
- Without a part, `edit`, `measure` and `export` are `refused` by the adapter.

`serve` in `src/protocol.rs` does all of this for an adapter in Rust, and `tools/occt/reader.cpp` shows it in C++.

## The history format, `lupabench.history/1`

```json
{"format": "lupabench.history/1", "id": "9999/00000001",
 "features": [
   {"type": "extrude", "name": "Extrude 1", "operation": "new",
    "from": 0.0, "to": 12.5,
    "profiles": [
      {"frame": {"origin": [0,0,0], "x": [1,0,0], "y": [0,1,0], "z": [0,0,1]},
       "profile": {
         "outer": {"segments": [
           {"type": "line", "start": [0,0], "end": [10,0]},
           {"type": "arc", "start": [10,0], "end": [10,10],
            "center": [10,5], "radius": 5, "ccw": true},
           {"type": "line", "start": [10,10], "end": [0,10]},
           {"type": "line", "start": [0,10], "end": [0,0]}]},
         "holes": [
           {"segments": [{"type": "circle", "center": [4,5],
                          "radius": 1, "ccw": false}]}]}}]}]}
```

- **Frame.** `origin`, `x`, `y`, `z` are a right-handed orthonormal frame,
  with `z = x × y`. A sketch point `(u, v)` at offset `h` is the model point
  `origin + u·x + v·y + h·z`.
- **Segments.** `line` runs from `start` to `end`. `arc` runs from `start`
  to `end` about `center`, counter-clockwise about `z` when `ccw`, sweeping
  less than a full turn; its ends lie on its circle to rounding (converters
  refit the centre when the source data is stored to fewer digits).
  `circle` is a whole circle, alone in its loop, travelled counter-clockwise
  when `ccw`; it starts at angle 0, `center + (radius, 0)`.
- **Loops.** Each segment starts exactly where the previous one ends, and
  the last ends where the first starts.
- **Profiles.** One connected region: the `outer` loop counter-clockwise
  about `z`, each of the `holes` clockwise and inside it.
- **Extrude.** Every profile is swept along its frame's `z` from offset
  `from` to offset `to` (`from < to`); the sweeps' union is the feature's
  tool body. `operation` combines it with the body so far: `new` and `join`
  unite it, `cut` subtracts it, `intersect` intersects with it.

## Version 2, `lupabench.history/2`

Version 2 adds three feature types. Everything above holds unchanged, and
version 1 documents stay valid.

- A writer uses the lowest version that expresses the part. A part made only
  of extrusions stays `lupabench.history/1`.
- An adapter answers `unsupported` for a history format or a feature type it
  does not know. Nothing needs to be advertised in `hello`.
- The harness rejects a case whose tag is older than its features, or whose
  version 2 features have no definite meaning (an axis outside the sketch
  plane, a profile that crosses it, a direction that is not a unit vector, a
  `through` point outside the box of everything built so far). Only the pool of
  [requests that must be refused](must-refuse.md) sends such a history on.
- The harness has no kernel, so it cannot tell whether a selector names an edge.
  A selector that names nothing is a fault in the case, but shows up as a refusal
  by the candidate. Generated cases are known to be sound. Exchange trials send a
  converted case on only after a second kernel has reproduced its reference.
  `lupabench run` does not check this, so qualify your own cases first.

### Revolve

```json
{"type": "revolve", "name": "Revolve 1", "operation": "cut",
 "from": 0.0, "to": 1.5707963267948966,
 "axis": {"origin": [0,0,0], "direction": [0,0,1]},
 "profiles": [ … as for extrude … ]}
```

Every profile is turned about `axis` from angle `from` to angle `to`, in
radians. Angle 0 is the sketch plane, and positive angles are right-handed
about `direction`, a unit vector. `from < to`, and they span at most one full
turn. The axis is in model space and lies in the plane of every profile. A
profile may touch the axis but not cross it. The union of the turns is the
tool body, and `operation` works as for extrude.

### Fillet and chamfer

```json
{"type": "fillet", "name": "Fillet 1", "radius": 2.0,
 "edges": [{"type": "through", "point": [10, 0, 5]}]}
{"type": "chamfer", "name": "Chamfer 1", "distance": 1.0,
 "edges": [{"type": "all"}]}
```

Both change the body built so far, so neither can be the first feature. The
selectors in `edges` are resolved together on the body before the feature, and
all the edges they name are blended in one step. Naming an edge twice changes
nothing.

- A **fillet** is the surface of a ball of `radius` rolling along the edge in
  contact with both faces. It removes material at a convex edge and adds it at
  a concave one.
- A **chamfer** is a flat cut, or a ruled one along a curved edge. It meets
  each face at `distance` from the edge, measured across the edge.

**Sharp edges.** Selectors see only sharp edges: those where two different
faces meet at an angle of more than 0.1 rad (about 5.7°) from smooth, measured
at the middle of the edge. Before selecting, treat adjoining faces on one
surface as one face, and adjoining edges on one curve between the same faces as
one edge. A seam is therefore never an edge, and it does not matter how a
Boolean split the body. The angle is that large because real sketches store
tangent curves with rounded coordinates, which leaves shallow kinks nobody
designed.

| Selector | Names |
|---|---|
| `{"type": "all"}` | Every sharp edge |
| `{"type": "through", "point": P}` | The one edge that passes within 1e-6 mm of `P` |
| `{"type": "nearest", "point": P}` | The one edge whose centre is nearest to `P` |
| `{"type": "parallel", "direction": D}` | The straight edges parallel to `D`, either way, to 1e-6 rad |
| `{"type": "extreme", "direction": D}` | The edges whose centre lies farthest along `D` |
| `{"type": "face", "direction": D}` | The edges of the faces whose centre lies farthest along `D` |

The centre of an edge is its centroid by length, and of a face its centroid by
area. `D` is a unit vector. `extreme` and `face` keep every candidate within
1e-6 mm of the farthest.

**Room.** A blend has to touch both faces beside the edge, all along it. When one of them ends
before the ball or the cut reaches it, the answer is `refused`. The blend does
not run on past the end of the face, and does not roll over onto the next one, also not onto an earlier fillet.

- **A whole face may be used up.** Then the blend touches the far edge of the face, and the face is gone. Two blends may share a face in this way, in one step or
  one after the other. So two fillets make a slot with a round bottom. Up to 1e-6 mm too much counts as exactly this. More is `refused`.
- **A round face can be too tight for the ball.** On its way around an earlier fillet, a ball that touches it from inside must not be larger than that fillet. A
  larger one is `refused`.
- **A hole or a boss in the way** ends the face too, so a blend whose line of touch runs into one is `refused`. Where such a feature cuts the edge itself, the
  edge [ends there](#where-edges-end-and-meet).

**Refusals.** An adapter answers `refused`, and never picks for itself, when
no selector is given, when a selector names nothing, when `through` or `nearest` names more than one edge,
or when a candidate for `nearest`, `extreme` or `face` is more than 1e-6 mm but
less than 1e-4 mm behind the best. Kernels could disagree about such a case.

**Along the edge.** A blend continues along every edge that carries on from a
selected one with a turn of at most 0.1 rad, so one edge of a tangent outline
selects the whole outline.

#### Where edges end and meet

**An edge ends** at a face that the two faces beside it run into, such as the end of a bar, a wall or a hole. The blend goes on until it meets this
face and stops there. The face is carried on as far as that needs, a plane as a plane and a round wall as a round wall. If the blend is wider than the face, and so would meet
another one as well, there is [no answer](#corners-without-an-answer).

**Two blends meet, and the third edge stays sharp.** Both run on until they meet.

**Fillets on all edges of a corner,** all convex or all hollow, between flat faces, in one step. The ball goes wherever there is room for it:

- At a convex corner the part keeps every point that a ball of this radius can cover while it stays inside the part. At a hollow corner the gap keeps every point that a ball in the gap can cover.
- With three edges that is the ball at rest against the three faces.
- With four or more edges there may be several places where the ball rests against three of the faces. Between two of them it rolls along two faces that share no edge.
  Such a corner is made of balls and round pieces, and of nothing else. A patch that only looks smooth is wrong.

**Fillets on convex and hollow edges of one corner.** Such a corner is at the inside of an L, at the foot of a boss and at the mouth of a pocket. Three edges meet there, and one of them is the
odd one: the only convex one, or the only hollow one. **The odd ones come first.** The step counts as two:

1. All named edges that are the odd one at one of their ends, where another named edge meets them.
2. The other named edges, on what the first step has left. There the corner has become an arc, so the blend [goes on along it](#fillet-and-chamfer) to the
   edge behind it, named or not. The second step is read by the same rules, so it can count as two again.

**Different radii at one corner** take several steps, and their order counts. Each step works on what the earlier ones have left:

| Before | Then | The later fillet |
|---|---|---|
| One edge | The other two | Goes on around the arc between them. Its radius is at most the earlier one if the ball is inside the arc |
| Two edges alike, both convex or both hollow | The third | Follows the crease between the two earlier fillets, as far as that goes. There the two run into one flat face, and the later fillet has faded out |

The two orders give different shapes. Along a crease the ball touches both faces, but its middle moves at an angle to the crease. A round section that is measured square to
the crease is a different shape again, and it is wrong here.

**Chamfers.** Where three chamfers meet on three convex or three hollow edges, the corner is cut flat through the three points
where neighbouring chamfers cross on a face.

#### Corners without an answer

Nothing above says what to do at these. A case with one of them is unsettled, however many kernels agree on it, and the generated pools avoid them:

- four or more edges of which only some are named, or that are not all convex or all hollow
- a corner of fillets with a round face, except along a tangent outline
- chamfers where convex and hollow edges meet, or on more than three edges
- edges that would have to come before each other, because each is the odd one at another end, or goes on along a tangent outline into one that is
- a blend that ends at more than one face.

## Version 3, `lupabench.history/3`

Version 3 adds patterns, mirrors, shells, extrusions up to a face, sweeps, lofts, drafts, unequal chamfers, and edits of a finished body by its faces.
Everything above holds unchanged, and a writer still uses the lowest version that expresses the part. The types did not all join at once. An
adapter answers `unsupported` for one it does not know, and names it.

### Patterns and mirrors

```json
{"type": "linear_pattern", "name": "Row",
 "of": {"type": "features", "names": ["Boss", "Hole"]},
 "along": [{"step": [20, 0, 0], "count": 5}, {"step": [0, 15, 0], "count": 3}]}
{"type": "circular_pattern", "name": "Bolts",
 "of": {"type": "features", "names": ["Hole"]},
 "axis": {"origin": [0,0,0], "direction": [0,0,1]}, "angle": 1.0471975511965976, "count": 6}
{"type": "mirror", "name": "Other half",
 "of": {"type": "body"},
 "plane": {"origin": [0,0,0], "normal": [1,0,0]}}
```

Each makes moved copies of something. The original stays, and every `count` includes it: a count of 5 makes four copies.

| Type | Its copies |
|---|---|
| `linear_pattern` | One or two directions in `along`. Copy (i, j) is moved by i times the first `step` and j times the second, for every i and j below their `count` but not both 0. The two steps are not parallel |
| `circular_pattern` | Copy i is turned about `axis` by i times `angle`, in radians and right-handed about `direction`, for i from 1 to `count` − 1. The angle may be negative. The last copy is less than a whole turn from the original |
| `mirror` | One, reflected in `plane`. `normal` is a unit vector, and either side of the plane will do |

`of` says what is copied:

- **`features`**: the named features. A copy carries them out again on the body so far, each with its own `operation`, as if their sketches, axes
  and points had been moved. That is done copy by copy. In a linear pattern i runs faster than j. Within a copy the features keep the order that
  they have in the history, so a boss is there before its hole is drilled.
- **`body`**: the whole body so far. Each copy is a copy of that body, and all of them are united with it.

Only some features can be named:

- an `extrude`, a `revolve`, a `sweep` or a `loft` that is `new`, a `join` or a `cut`, and not one that intersects
- an `extrude_to_face` of the same kind that names its face with `through`. Each copy goes up to the face that it finds at its own place
- a `fillet`, a `chamfer` or an `unequal_chamfer` that names each edge and face with `through`. Another selector could name others in every copy
- an earlier pattern or mirror that copies `features` itself. That repeats the copies it made, and not their originals. To repeat those as well,
  name them too.

A shell, a draft or an [edit](#edits) cannot be named. A name stands for the one earlier feature that has it, so a name that two of them share cannot be used. `names` is not empty and has no name
twice, and its order means nothing. A blend in a copy has to be possible there, and a cut has to leave something, as anywhere else.

**Only the result counts.** Where a kernel has a pattern or a mirror of its own, or can move a finished shape, an adapter should use that and not
draw the sketches again, so that a run tests it. It may unite the copies before it joins or cuts them all at once, and blend the edges of several
copies together, when that gives the same body.

The harness rejects a history that breaks these rules, and one with a `count` below 2, a step without length, an angle of zero, or more than
10,000 copies of features, blends included. The originals do not count. A copy of the body counts once for each extrusion, revolution, sweep and loft that the
body so far was made of, with those of its earlier copies. Steps within 1e-9 rad of parallel are rejected as parallel, and so is a last copy that
lacks less than 1e-9 rad of a whole turn. The harness calculates with doubles, so exactly at these two limits the last digit may decide either way.
An adapter need not check any of this. One that cannot tell what to copy answers `refused`.

One thing is not specified, and the generated pools avoid it: copies that touch each other or the body only along an edge or in a point.

### Faces

A selector names faces by where they are, as for [edges](#fillet-and-chamfer). It sees faces as a designer does: adjoining faces on one surface
are one face.

| Selector | Names |
|---|---|
| `{"type": "through", "point": P}` | The one face that passes within 1e-6 mm of `P` |
| `{"type": "extreme", "direction": D}` | The faces whose centre lies farthest along `D` |

The centre of a face is its centroid by area. `extreme` keeps every face within 1e-6 mm of the farthest. As for edges, an adapter answers
`refused` when a selector names nothing, when `through` names more than one face, such as at an edge, and when a candidate for `extreme` is more
than 1e-6 mm but less than 1e-4 mm behind the best.

### Extrude to a face

```json
{"type": "extrude_to_face", "name": "Boss", "operation": "join", "from": 0.0,
 "face": {"type": "through", "point": [0, 0, 20]},
 "profiles": [ … as for extrude … ]}
```

Every profile is swept along its frame's `z`, from offset `from` until it meets a face of the body so far. The union of the sweeps is the tool body, and
`operation` works as for extrude. `face` is one [selector](#faces), and it names exactly one face.

- **The face counts with its whole surface**: a plane without end, or all of the cylinder, ball or ring, and of a cone the half that the face is on. So a
  sweep can end beside the face, where its surface goes on.
- **Each line of the sweep ends where it first meets that surface.** So the end has the form of the surface. If the face is on the far side of a
  cylinder, and the sweep comes from outside, it ends at the near side.

The harness knows no box for such a part, because only the kernel knows where the face is. An adapter answers `refused` when the selector names no face or several, and when a line of the sweep does not meet the surface at all. Two things are
not specified, and the generated pools avoid them: a sweep of which a line starts on the surface, or only touches it, and a face that is a curved side of a loft.

### Sweep

```json
{"type": "sweep", "name": "Pipe", "operation": "new",
 "path": [
   {"type": "line", "start": [0,0,0], "end": [0,0,40]},
   {"type": "arc", "start": [0,0,40], "end": [20,0,60], "center": [20,0,40], "normal": [0,1,0]},
   {"type": "line", "start": [20,0,60], "end": [50,0,60]}],
 "profiles": [ … as for extrude … ]}
```

Every profile is carried along `path`, a chain of lines and arcs in space. The union of what they pass through is the tool body, and `operation` works as for
extrude.

- **The path.** Each segment starts exactly where the one before it ends. An arc runs from `start` to `end` about the axis through its `center` along `normal`, a unit vector,
  right-handed and by less than a full turn. Its centre lies in its plane. The path starts in the plane of every profile and leaves it along that frame's `z`. It need not go through the profile.
- **The profile is fixed to the path.** Along a line it is moved, and along an arc it is turned about the axis of the arc. It does not turn about the path
  besides. So the body consists of extrusions and turns, also when the path does not lie in a plane.
- **Two lines may meet in a corner.** There both sweeps are carried on, or cut back, to the plane that halves the corner, like the sides of a picture frame.
  From there on the profile is turned as the path is: by the angle of the corner, about the line square to both. No adapter rounds the corner.
- **At both ends of an arc the path goes on smoothly.**
- **A path can be closed.** Then it ends exactly where it starts and lies in one plane, and the body has no ends. Where the path closes there is a
  joint like any other, smooth or a corner between two lines.

An adapter should use the sweep of its kernel, and not put the body together from extrusions and turns, so that a run tests it.

The harness rejects a path that breaks these rules, a corner that turns back by more than 170°, an arc whose axis a profile crosses, and a line that is too short for its
corners, so that somewhere on the profile nothing of it is left. It takes a turn of up to 1e-9 rad for smooth. Two things are not specified, and the
generated pools avoid them: a sweep that comes back to where it has been, and a profile that touches the axis of an arc.

### Loft

```json
{"type": "loft", "name": "Hopper", "operation": "new",
 "sections": [
   {"frame": { … }, "profile": { … }},
   {"frame": { … }, "profile": { … }},
   {"point": [0, 0, 50]}]}
```

A body with straight sides from section to section. It has two sections or more, in order. The first or the last one can be a point, and `operation` works
as for extrude.

- **The first and the last section are flat ends.** Between two neighbouring sections, straight lines join the points that match. They make up the
  sides. At a section in the middle the sides can meet in a sharp edge. No adapter smooths it.
- **The design says what matches.** Every section has as many holes as the others, and every loop as many segments as the one that it goes on to. The first loop matches the first, the
  first segment the first, and so on. A design with other numbers of corners divides a side in two.
- **Like matches like.** A line matches a line, and equal shares of their lengths match. An arc matches an arc of the same angle that turns the same way, and equal
  angles match. A circle matches a circle, by the angle from the `x` of its own frame. A line against an arc has no meaning that kernels agree on: one goes by the angle and another by
  the chord, which moves the volume of a square that becomes round by 0.14%.
- **All sections look the same way.** Each lies wholly in front of the one before it, on the side that its `z` points to, and that one lies wholly behind it. They need not be parallel.
- **To a point**, every point of the next section is joined to it. That section has no holes.

The harness rejects a loft that breaks these rules. Two angles that differ by less than 1e-9 rad count as the same. One thing is not specified, and the generated pools avoid it: sides that cross or touch each other, such as those of a square matched with one that is turned by half a turn.

### Unequal chamfer

```json
{"type": "unequal_chamfer", "name": "Lead-in", "distance": 3.0, "other": 1.0,
 "faces": [{"type": "extreme", "direction": [0,0,1]}],
 "edges": [{"type": "through", "point": [10, 0, 20]}]}
{"type": "unequal_chamfer", "name": "Seat", "distance": 3.0, "angle": 0.5235987755982988, … }
```

A [chamfer](#fillet-and-chamfer) that takes more from one face than from the other. `edges` names the edges as there, with the same rules for sharp edges, room, refusals and tangent
outlines. `faces` names [faces](#faces), and says from which side `distance` counts:

- It meets the named face beside the edge at `distance` from the edge, and the face on the other side at `other`. Both are measured straight across the edge, as for a chamfer, and not along
  a curved face.
- With `angle` in place of `other`, it leaves the named face at that angle, in radians. That is the angle of the cut-off corner at the named face, or of the filled one at a
  concave edge. Where the two faces are square to each other, `other` is `distance` times the tangent of `angle`.
- **Along a tangent outline the side stays the same.** The outline counts as one edge here: a named face beside any part of it says which side is meant, and the faces that carry on from that one need not be named too.
- Two unequal chamfers that meet while the third edge stays sharp both run on until they meet, as others do.

An adapter answers `refused` also when an edge has no named face beside it, or one on both sides. To [`resize_chamfer`](#edits) it is no chamfer, unless both sides
are equal. The harness rejects one that has both `other` and `angle` or neither, and an angle that is not between 0 and π. A corner of three or more chamfers with an unequal one is not specified, and the generated pools avoid it.

### Draft

```json
{"type": "draft", "name": "Draft", "angle": 0.05235987755982989,
 "plane": {"origin": [0,0,0], "normal": [0,0,1]},
 "faces": [{"type": "through", "point": [10, 0, 5]}, {"type": "through", "point": [0, 7, 5]}]}
```

Tilts walls of the body so far, so that the part comes out of its mould. Where the surface of a wall meets `plane`, it stays. From there the part gets narrower along `normal`
when `angle` is above zero, and a hole gets wider. On the other side of the plane it is the other way round.

- **A flat wall** turns about the line in which its surface meets the plane, until it leans by `angle`, in radians: the part of its outward unit normal along `normal` is then the sine of
  `angle`. How far it leaned before makes no difference. A wall in several pieces, such as on both sides of a slot, is several faces, and only the named ones turn.
- **A cylinder along `normal`**, of a hole, a boss or a rounded edge, becomes a cone through its circle in the plane. It leans by the same angle.
- **A wall that carries on smoothly from a tilted one is tilted too**, with a turn of at most 0.1 rad, as along a tangent outline. It need not be named.
- **Every other face stays on its surface**, and is carried on or cut back until it meets its neighbours again, as for an [edit](#edits).
- **There has to be room.** When nothing is left of a face, the answer is `refused`.

An adapter answers `refused` also when a named face is of another kind, or parallel to the plane. The harness rejects a draft without faces, with an angle of zero, or with
one that is not between −π/2 and π/2. Two things are not specified, and the generated pools avoid them: a tilted wall beside a round or a chamfer that is not tilted, and one that carries on smoothly
into a face of another kind.

### Shell

```json
{"type": "shell", "name": "Hollow", "thickness": 2.0,
 "open": [{"type": "extreme", "direction": [0,0,1]}]}
```

Hollows the body so far and leaves a wall of `thickness` inside its faces. `open` names the faces that get no wall. It can be an empty list, and
then the hollow is closed on all sides.

- **Every other face stays where it is, and has a copy `thickness` further inside**: a parallel plane, or a cylinder, cone, ball or ring around the
  same axis or centre. So the copy of a round outside is smaller, and that of a hole is larger.
- **The copies are carried on, or cut back, until neighbours meet.** So the hollow has a sharp edge wherever the part has one, also behind an
  inside corner. There the wall is thicker, measured across the corner. No adapter rounds it.
- **A copy with nothing left is left out**, and its neighbours are carried on until they meet. That happens to a rounded edge with a radius of
  `thickness` or less, so its hollow has a sharp edge.
- **At an open face, the copies beside it are carried on to the surface of that face.** The rim lies in that surface. Behind an inside corner the
  surface runs on into the part, just far enough to end the wall of the face beside it.
- **What the copies enclose is taken away**, with the open faces.
- **Where two walls do not both fit, the part stays solid.** A rib or a boss that is no thicker than two walls has no hollow in it, and the copy of the
  face it stands on runs on beneath it. Nor has the strip between a pocket and a side, or a whole piece of a body in several pieces.

An adapter answers `refused` when there is no hollow at all, when `open` names every face, or when `thickness` is not above zero. Whether there is a
hollow is for the kernel to find out, so that refusal is the kernel's. Two things are not specified, and the generated pools avoid them:

- faces that meet with a turn of at most 0.1 rad but not smoothly, and an open face that carries on smoothly from one beside it
- a rib or a boss without a hollow that has a rounded foot

### Edits

```json
{"type": "move_faces", "name": "Taller", "by": [0, 0, 5],
 "faces": [{"type": "extreme", "direction": [0,0,1]}]}
{"type": "delete_faces", "name": "No hole",
 "faces": [{"type": "through", "point": [12, 3, 5]}]}
{"type": "resize_hole", "name": "Wider", "radius": 4.0,
 "faces": [{"type": "through", "point": [12, 3, 5]}]}
{"type": "resize_fillet", "name": "Rounder", "radius": 3.0,
 "faces": [{"type": "through", "point": [0.5, 20, 9.5]}]}
{"type": "resize_chamfer", "name": "Less off", "distance": 1.5,
 "faces": [{"type": "through", "point": [39, 20, 9]}]}
```

An edit changes the body so far by its faces, as somebody does with an imported part that has no history. How the body was made does not matter, and the
steps before it stay as they are. The selectors in `faces` are resolved together on the body before the edit. Naming a face twice changes nothing.

| Type | The named faces |
|---|---|
| `move_faces` | Each goes with its surface by the vector `by`. A face that only slides along its own surface, as a flat one within its plane or a cylinder along its axis, stays where it is |
| `delete_faces` | They are taken away. The faces around the gap are carried on until they meet and close it |
| `resize_hole` | Each is a cylinder, of a hole or of a boss, whole or a part of one, and no round. It gets `radius` around its own axis |
| `resize_fillet` | Each is a round, and gets `radius` |
| `resize_chamfer` | Each is a chamfer, and gets `distance` |

- **Only the named faces change.** Every other face stays on its surface, and is carried on or cut back until it meets its neighbours again. A face with nothing
  left is gone, and those beside it meet. Faces that come to lie on one surface next to each other are one face from then on.
- **A face that moves outwards fills the room that it passes over, and one that moves inwards empties it.** That room ends at the faces beside the moved one, carried on. So
  a boss that stands on the face gets shorter, and a blind hole in it gets deeper when the face moves out. A boss, or a blind hole, that lies all within the outline of the face is gone once the
  face has reached its top, or its floor. A face that moves in opens a hole that runs across its way.
- **All faces of a feature are the feature.** With all of them named, a hole, a pocket or a boss is taken away as `delete_faces` does, and put on the same body again at its
  new place. There its walls are carried on, or cut back, until they meet the faces of the part. So a hole can move onto an edge of the part, into another hole, or to where the part is thicker. Its floor,
  if it has one, moves by `by` and no further. A hole that gets wider can open a side of the part or another hole in the same way.
- **A chamfer is a face like any other.** It stays on its surface, and gets wider or narrower, unless it is named as well. Only `resize_chamfer` takes it for what it is.
- **A face can pass through a hole, a slot or a tunnel and go on behind it.** Its pieces grow together where the hole ends, and it is cut in pieces where one begins. What the hole takes away
  stays away: a floor that comes down through a tunnel leaves the part of the tunnel that lies below it.

**Rounds.** A round is a face as a fillet leaves it, whatever made it: a part of a cylinder, a ring or a ball that runs smoothly into the faces on both its sides, and without it those would meet in a sharp edge. With it go the
rounds into which it runs on smoothly, as along a tangent outline, and the balls at its corners. It ends at such a ball: the rounds that meet there are different ones, and the ball names them all.

- **A round beside a named face goes with it.** The answer is the same as if every such round had been taken off before the edit, and put on again after it with the radius that it had. So a moved face keeps
  its rounded rim, a hole its rounded mouth, and a boss its rounded foot. A round whose edge is gone is gone too.
- `delete_faces` and `resize_fillet` can name rounds themselves. The answer is the part as if their edges had never been rounded, or had been rounded with `radius`. One face of a round names all
  of it, as one edge of a tangent outline selects the whole outline for a [fillet](#fillet-and-chamfer). Another round that it meets at a corner is another round, and keeps its radius.
- What a fillet needs, a round needs: when one has no [room](#fillet-and-chamfer) after the edit, the answer is `refused`.

**Chamfers.** To `resize_chamfer`, a chamfer is a flat face or a cone between two faces that without it would meet in a sharp edge, equally far from that edge on both. It is cut again at `distance` from the edge. One face of a chamfer along a tangent outline names all of it.
A hole or a slot that cuts a chamfer changes none of this. It stays where it is, and its walls end at the new chamfer, whether that reaches it before the edit, after it or both times. For everything else
beside it, a chamfer needs the same [room](#fillet-and-chamfer) as any other.

An adapter answers `refused` when no face is named, when a selector [names none or too many](#faces), when a named face is not what the type asks for, when a size is not above zero or `by` has no length, when the faces do not
meet again, and when nothing is left of the body. It may also refuse a move by more than a kilometre, whose rounding can hide a short way out of a surface. Ten things are not specified, and the generated pools avoid them:

- a face that moves past the level of one beside it that is not within its outline, such as the lower one of two steps past the upper one, the top of a boss down past the face it stands on, the floor of a pocket out
  past its mouth, or a wall of a slot past the other wall. Up to that level it is specified, and there the wall between the two is gone
- a boss that at its new place does not stand on the part all around
- a hole or a boss that gets wider and then runs into a higher step of the part beside it
- a hole that goes through, where at its new place the part is all higher or all lower than the hole was, such as on another step
- a hole or a boss whose rounded mouth or foot comes to lie in another face than before
- what becomes of a hole in the top of a boss, or of a boss on the floor of a pocket, once the face below has reached that top, or the face above that floor
- the faces of a whole separate piece to `delete_faces`
- the size of a chamfer that holes or slots have cut in pieces, when only some of those are named
- a named face that runs on smoothly into one that is no round, and faces that meet with a turn of at most 0.1 rad but not smoothly
- a corner of rounds or chamfers that a [fillet or a chamfer](#fillet-and-chamfer) leaves open, such as one of four edges of which only some are rounded, and one that took several steps

## The neutral case file, `lupabench.case/1`

A corpus directory holds case files: DeepCAD JSON, or the neutral form
that any converter can write:

```json
{"format": "lupabench.case/1",
 "history": { … lupabench.history/1, /2 or /3 … },
 "reference_box": {"min": [ … ], "max": [ … ]}}
```

`reference_box` is the box the reference kernel reported, when the source
has one. `lupabench convert FILE` writes this form from a DeepCAD file.

## Writing an adapter

The toy adapter (`src/bin/lupabench-toy-adapter.rs`) is a complete
example with no kernel. The Remus adapter lives in the Remus repository
(`tools/lupabench-adapter`) and keeps its own copy of these types, so
neither repository depends on the other. The adapters of springrep and
Open CASCADE live here, in `tools/springrep` and `tools/occt`
([kernels](kernels.md#the-kernels-in-the-list)).

Check an adapter with `lupabench hello --adapter CMD`, then run the
synthetic fixtures: `lupabench run --corpus fixtures/deepcad/synthetic
--adapter CMD --output OUT --split all`. `tests/adapters.py CLI CMD` checks
those verdicts, all versions of the history, the answers `unsupported`
and `refused`, and a job.
