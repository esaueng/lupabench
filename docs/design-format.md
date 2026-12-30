# The design format, `lupabench.design/1`

A design is a recipe for a part. It has named dimensions, steps that use them, and edits. `tools/design.py` turns it into a plain
[history](protocol.md#the-history-format-lupabenchhistory1), which any kernel under test can build:

```sh
python3 -B tools/design.py --check fixtures/designs/bearing-block.json                    # is it sound, before and after each edit?
python3 -B tools/design.py fixtures/designs/bearing-block.json                            # the history
python3 -B tools/design.py fixtures/designs/bearing-block.json --edit taller --edit fill-shaft
```

- **It is data.** Nothing in it runs. No kernel is needed, and the compiler never looks at one.
- **The same design gives the same bytes**, on every machine and with every version of Python.
- **An error says what is wrong in words**, because a model that writes a design gets it back to try again.

The [real parts](designs.md) are in [`designs`](../designs). [`fixtures/designs`](../fixtures/designs) has seven small examples for the tests. On every change springrep and Open CASCADE build them, before and after each edit, and a
formula gives the volume. This is a short one:

```json
{"format": "lupabench.design/1", "id": "small-plate", "family": "plate",
 "purpose": "Closes a box. One screw holds it.",
 "covers": ["C1", "D1"],
 "dimensions": {
   "side": {"value": 40, "min": 20, "max": 80},
   "hole": {"value": 6,  "min": 3,  "max": 12}},
 "limits": ["hole + 10 <= side"],
 "steps": [
   {"id": "plate", "type": "extrude", "operation": "new", "from": 0, "to": 5,
    "sketch": {
      "frame": {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0]},
      "regions": [{"outer": {"rectangle": {"from": [0, 0], "to": ["side", "side"]}}}]}},
   {"id": "screw", "type": "extrude", "operation": "cut", "needs": ["plate"], "from": -1, "to": 6,
    "sketch": {
      "frame": {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0]},
      "regions": [{"outer": {"circle": {"center": ["side / 2", "side / 2"], "diameter": "hole"}}}]}}],
 "edits": [
   {"id": "bigger-hole", "change": {"hole": "hole + 2"}},
   {"id": "no-hole", "remove": ["screw"]}]}
```

Every field above has to be there, except `covers` in a step or an edit, `needs`, and `holes`. A field that the format does not know is an error.

## Numbers

- **Lengths are in mm and angles in degrees.** A history has radians, and the compiler converts them.
- **Any number can be an expression**, in quotes: numbers, dimensions, `+ - * /`, brackets, `min`, `max`, `sqrt`, `sin` and `cos`.
  Such a number has digits and maybe a point, and no exponent. `min` and `max` take two values or more.
- **They are worked out exactly**, as decimals: `0.1 + 0.2` is `0.3`, and `cos(60)` is a half. A root that has no end is cut
  off after 100 digits after the point, and a sine or cosine is rounded to 50. So everyone who works out a design gets
  the same numbers. Each is rounded once, when it is written into the history.
- **Two numbers count as equal** when they differ by less than 1e-40. Only roots and angles need that.
- A number is zero, or between 1e-12 and 1e9 in size.
- **A plain number has at most the digits that a 64-bit number keeps**, about 16. One with more is an error, and not silently another
  number. In an expression every digit counts.

## Sizes

A history has 64-bit numbers. Rounding to them moves a point by less than 0.0000000001 mm within these bounds, which is far less than
the least gap between two outlines. So it changes no part:

| What | Bounds |
|---|---|
| A length or a coordinate in a step or in a [direct edit](#direct-edits) | At most 100,000 mm in size |
| The diameter of a circle, the radius of a fillet, the distance of a chamfer, an extrusion, a side of a rectangle, and the way from start to end of each part of a path | At least 0.000001 mm |
| The angles of a revolve | From -360 to 360 degrees, and at least 0.000001 degrees apart. Either a whole turn, or at least 0.000001 degrees less |
| How far a revolved sketch gets from its axis | At least 0.000001 mm |
| The thickness of a shell, both distances of an unequal chamfer, the length of a `step`, the new size in a direct edit, and how far one moves faces | At least 0.000001 mm |
| The `angle` of a draft, either way, and of an unequal chamfer | At least 0.000001 degrees. That much less than 90 at most for a draft, and than 180 for a chamfer |
| The radius of a `bend`, and what is left of each straight piece beside one | At least 0.1 mm. A shorter one would lose its direction when it is rounded. Between two bends it can also be nothing |
| The turn at a point of a route | At least 0.000001 degrees, or none at all. At most 170 degrees without a `bend`, and 179 with one |
| What is left of each straight piece at a sharp corner, over every point of the sketch, and how far a sketch stays from the axis of a `bend` | At least 0.000001 mm |
| How far each section of a loft lies wholly in front of the plane of the one before it, and that one wholly behind its plane | At least 0.000001 mm |
| A `count` | A whole number, 2 or more |
| How far the last copy of a linear pattern is moved, in x, y and z, for each direction alone | At most 100,000 mm |
| The `angle` of a circular pattern | At least 0.000001 degrees, either way. The last copy is at least that much less than a whole turn from the original |
| Two directions of a linear pattern | The sine of the angle between them is at least 0.000001 |

- **Outlines touch when they come within 0.000000002 mm of each other**, by the numbers before rounding. In a history they are still
  0.000000001 mm apart. Two parts of an outline that join are this close next to their joint, and in a narrow corner for some
  way. That is no touch. They touch if they come this close at another place, more than 0.00000001 mm from the joint: at an end
  of one of them or halfway along it, where they cross, or where the distance between them is least.
- A sketch crosses its axis when it reaches further than 0.000000002 mm to both sides.
- Distances between outlines and from an axis have roots in them, so they are worked out with 100 digits. **One within 10⁻³⁰ mm of
  its bound counts as just on it**: such outlines touch, and such a sketch does not cross its axis and is large enough. The other
  bounds are exact.
- A design has at most 100 steps, 20 edits and 1,000 parts of outlines. A circle is one part, and a rectangle four. A route has at most 100 points, and a loft
  100 sections.

## Dimensions and limits

- A dimension has a `value` inside its range from `min` to `max`. All three are plain numbers.
- A limit compares two expressions with `<=`, `<`, `>=` or `>`. A design whose limits do not hold is rejected.
- Every dimension has to be used, by a step, a limit or an edited step.

## Steps

The first step is `new`, and no other. The steps are carried out in turn.

| Type | Has | Meaning |
|---|---|---|
| `extrude` | `operation`, `sketch`, `from`, `to` | As in a history |
| `revolve` | `operation`, `sketch`, `axis`, `from`, `to` | `axis` is a `point` and a `direction` in the sketch, so it always lies in its plane. The sketch may touch it and not cross it. At 0 degrees the sketch is where it was drawn, and the angles are right-handed about `direction`. Up to 360 degrees |
| `fillet` | `radius`, `edges`, `needs` | [As in a history](protocol.md#fillet-and-chamfer), with the same ways to select edges |
| `chamfer` | `distance`, `edges`, `needs` | The same |
| `shell` | `thickness`, `open`, `needs` | [As in a history](protocol.md#shell). `open` can be an empty list |
| `linear_pattern` | `of`, `along` | [As in a history](protocol.md#patterns-and-mirrors). `along` has one or two directions, each with a `step` of three lengths and a `count` |
| `circular_pattern` | `of`, `axis`, `angle`, `count` | `axis` is a `point` and a `direction` in space. `angle` is in degrees, from one copy to the next |
| `mirror` | `of`, `plane` | `plane` is a `point` and a `normal` in space |
| `extrude_to_face` | `operation`, `sketch`, `from`, `face`, `needs` | [As in a history](protocol.md#extrude-to-a-face) |
| `sweep` | `operation`, `sketch`, `route`, `closed` | The sketch is carried along a [route](#routes), [as in a history](protocol.md#sweep). `closed` is `true` or `false`, and can be left out for `false` |
| `loft` | `operation`, `sections` | Straight sides between [sections](#sections), [as in a history](protocol.md#loft) |
| `unequal_chamfer` | `distance`, `other` or `angle`, `faces`, `edges`, `needs` | [As in a history](protocol.md#unequal-chamfer), with `angle` in degrees |
| `draft` | `angle`, `plane`, `faces`, `needs` | [As in a history](protocol.md#draft), with `angle` in degrees. `plane` is a `point` and a `normal` in space |

**`needs` names the earlier steps without which this one makes no sense.** A step that selects edges or faces always has to say whose they are. The compiler knows
no shapes, so it cannot see by itself that a hole goes through a boss.

**`of` says what is copied**: `"body"`, or a list of steps such as `["boss", "hole"]`. [What a history says](protocol.md#patterns-and-mirrors) about
the features that can be named, their order and the number of copies also holds for steps. A pattern or a mirror needs the steps in the list, whether `needs`
names them or not.

A **sketch** has a `frame` and one or more `regions`:

- The `x` and `y` of a frame are at a right angle, and may have any length. So may every other direction in a design.
- A region has an `outer` outline and maybe `holes`. The outlines of a region cannot cross or touch each other or themselves, and the holes lie inside.
- Regions of one sketch may overlap. The step uses all of them together.

An **outline** is one of three things, drawn either way round:

| Outline | Has |
|---|---|
| `circle` | `center` and `diameter` |
| `rectangle` | `from`, its lower left corner, and `to`, its upper right one |
| `path` | A list of parts. Each has the point `to` which it goes. The first starts where the last one ends, so a path is always closed. A part with a `center` and a `turn`, `left` or `right`, is an arc |

In a history, an outer outline goes counter-clockwise and a hole clockwise, however they were drawn. It still starts at the same point. The `radius` of an arc is the distance from its
`center` to where it starts in the design.

### Routes

A sweep follows a `route`: points in space, joined by straight lines.

```json
{"id": "pipe", "type": "sweep", "operation": "new",
 "route": [{"at": [0, 0, 0]}, {"at": [0, 0, 60], "bend": 20}, {"at": [50, 0, 60]}],
 "sketch": {"frame": {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0]},
            "regions": [{"outer": {"circle": {"center": [0, 0], "diameter": 12}}}]}}
```

- **A `bend` rounds the corner at its point**: an arc of this radius runs smoothly into the lines on both sides. It is the radius of the route, and not that of the inside of a pipe. Where the route goes straight on there can be none.
- **Without a `bend` the corner is sharp**, or the route goes straight on.
- The first and the last point have no `bend`. With `"closed": true` the route goes from the last point back to the first. Then only the first has none. A closed route lies in one plane. Any other has to end at least 0.1 mm from its first point.
- **The sketch belongs to the first point.** The plane of its frame goes through that point, and the frame looks along the first line: `x` × `y` has the direction to the second point.
- When two bends take all of the line between them, nothing of it is left, and the arcs follow each other. A bend cannot take all of a line that has a sharp corner at its other end.

The history has the straight pieces that are left and the arcs, each from the end of the one before it. The start, the end, the center and the normal of an arc
are rounded to 50 digits after the point, like a sine.

### Sections

A loft has two or more `sections`, in order. Each is a sketch with one region. The first or the last can be a point instead:

```json
{"id": "tip", "type": "loft", "operation": "new", "sections": [
  {"frame": {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0]},
   "regions": [{"outer": {"rectangle": {"from": [-10, -10], "to": [10, 10]}}}]},
  {"point": [0, 0, 30]}]}
```

**What matches follows from the order in the design.** Every outline is followed counter-clockwise from where it starts, however it was drawn. The first part matches the first, the second the second, and so on. A `path`
starts where its last part ends, a `rectangle` at `from` and along its lower side, and a `circle` matches by the angle from the `x` of its frame. The first hole matches the first hole.

So neighbouring sections need as many holes and as many parts as each other, and [like parts](protocol.md#loft): a line for a line, a circle for a circle, and an arc for an arc of the same angle that turns the same
way. To join a square to an octagon, draw each side of the square in two parts. A section that goes to a point has no holes.

## Edits

An edit does one or more of these, in this order:

| Field | Meaning |
|---|---|
| `change` | New values for dimensions. All are worked out from the sizes before the edit, and rounded to an ordinary 64-bit number before they are checked. From then on, that is the number as it would be written: 0.1 is a tenth |
| `remove` | Takes steps out |
| `add` | Puts steps in, one by one, each right `after` a step that is there by then. `after` is one more field of the step itself, beside its `id` and `type`: `{"after": "bore", "id": "oil-hole", "type": "extrude", …}`. So of two steps after the same one, the second comes first. One with the name of a removed step stands in for it: steps that need that name find it, if it comes before them |

- **The result is a design again.** So edits can follow each other, and each starts from what the earlier ones left. It has to pass every check of a
  design: ranges, limits, outlines and needs.
- **An edit that takes away what another step needs is rejected**, unless it puts something else in its place, or takes the other step away as well.
- **An edit has to change the history.**

An edited design is called `ID--EDIT`, and so is its history.

### Direct edits

An edit can also have `direct`. It says the same for somebody who has only the finished part, and changes it by its faces:

```json
{"id": "bigger-bore", "change": {"bore": "bore + 4"},
 "direct": [{"type": "resize_hole", "diameter": "bore",
             "faces": [{"type": "through", "point": ["bore / 2", 0, "axis"]}]}]}
```

`direct` is a list of 1 to 20 edits of the part, which follow each other. The [protocol](protocol.md#edits) says what each means:

| `type` | Has `faces`, and |
|---|---|
| `move_faces` | `to`, a point in space that goes along with the faces, such as one on them. It is worked out with the sizes before the edit and with those after it, and the faces are moved by the difference |
| `delete_faces` | Nothing else |
| `resize_hole` | The new `diameter` |
| `resize_fillet` | The new `radius` |
| `resize_chamfer` | The new `distance` |

- **Places are those before the edit, and sizes those after it.** The [faces](protocol.md#faces) are looked for on the part as it is, so in the example the point has the old `bore`, and
  `diameter` has the new one. The amount of an edit is so written only once, in `change`. "Before the edit" means before all of `direct`, for its second edit as for its first.
- **Both forms make the same part.** The compiler cannot see whether they do, and kernels can. The usual mistake is a dimension that something else hangs on as well: when the place of
  a screw hole follows from the bore, a bigger bore moves the hole in the design, and not on the part.
- **A wrong `direct` is an error** in the design, also when nobody asks for that form.
- **Not every edit has this form.** It cannot add a step, and it cannot count the copies of a pattern again. A [job](jobs.md) can add steps to a live part, because its edits hold any
  step of a history. Each of the first 20 designs has at least three edits in this form, which is what the [trial](trial.md) needs.

`tools/design.py DESIGN --edit EDIT --direct` writes the history: the steps before the edit, and then its direct edits, called `EDIT/1`, `EDIT/2` and so on. With more than one `--edit`, only the last is done
directly.

## What the compiler cannot see

It checks the recipe and each sketch, and knows nothing of the solid. The [recipe checker](recipe-checker.md) finds these, before and after each edit:

- A step that does nothing, such as a cut through empty space.
- A `needs` that somebody forgot, when an edit then leaves a step with nothing to do.
- An edge that no longer exists where a fillet looks for it.

Only a kernel sees that a part falls into pieces.
