# The recipe checker

Every kernel gets its parts from one compiler. If that drops a step, all kernels build the same wrong part, and agree. The recipe checker
finds this. It works out from the [design](design-format.md) alone whether a point is inside the part, with no kernel:

```sh
python3 -B tools/recipe.py fixtures/designs/*.json                      # is the compiled history the same part, before and after each edit?
python3 -B tools/recipe.py fixtures/designs/turned-lever.json --edit no-boss --history FILE     # the same for a history made earlier
python3 -B tools/recipe.py fixtures/designs/turned-lever.json --edit lower-boss --direct        # only the direct form of an edit
python3 -B tools/recipe.py fixtures/designs/turned-lever.json --point 113 -40 30                # inside, outside or not decided?
python3 -B tools/recipe.py fixtures/designs/feed-hopper.json --landmarks                        # points that any right part must have, as JSON
python3 -B tools/recipe.py --cases cache/features                       # the points that a formula has decided, for generated cases
```

It ends with 0 when all is right, with 1 when something is wrong, and with 2 when it cannot tell. **What it cannot tell is never a pass.**

## What it says about a design

- **Is the history the same part?** Both are read into plain steps, by a reader of the checker's own. Every number is worked out exactly and rounded once, so a right history has the very
  same numbers, and one more or less, or the least change of one, shows. That also holds for what a history says twice, such as the radius of an arc, and for which way round
  an outline goes. Only the names of the steps and the part with which an outline starts may be others. In a loft that part counts too, because it says which points are joined. With the same steps it is the same part, whatever they make.
- **If the steps are not the same, is it another part?** Then points decide. Two parts can only differ up to a face of one of them, so most points are beside the faces of both.
  For every piece that a step adds or takes away, the checker finds a place where this piece shows, however small, and looks from there for the surface in 16 directions. A point that
  is inside only one of the two is the proof. Without such a point it says that it cannot tell.
- **Does every step change the part?** A step counts only when a point is found that is inside with it and outside without it, or the other way
  round. First it looks beside the faces of the step, and then it searches the space inside them. When the search ends, the step changes nothing. When it gives up, the checker cannot
  tell. That is so for a cut that only touches a face.
- **Can it be done?** A fillet that names no edge or has no room is found, with the reason, and so is a shell that names no face or leaves no hollow. So a `needs` that
  somebody forgot shows when an edit takes that step away: a later step has lost its edge, or changes nothing.
- **A range for the volume.** Space is split into cells. Those far enough from the surface are all inside or all outside, and one random point in each of
  the others gives the rest. A point that is not decided counts for both ends of the range. The real volume is outside of it at most once in 10,000 times. For the
  examples it is 1% to 13% wide, the most for thin walls, so it shows a missing feature and not a small error.

## How it is independent

| File | What it does |
|---|---|
| `tools/steps.py` | Reads designs and histories. It was written from the [two](design-format.md) [formats](protocol.md) alone, by an agent that never saw the compiler, and has its own arithmetic, edits and checks |
| `tools/solid.py` | Extrusions, revolutions, their copies, and joining, cutting and intersecting them |
| `tools/profiles.py` | Sweeps, lofts, and extrusions up to a face |
| `tools/blends.py` | Fillets and chamfers, equal and unequal |
| `tools/meets.py` | The corners where blends meet, and fillets along the crease between two others |
| `tools/shells.py` | Shells, and which faces a step names |
| `tools/drafts.py` | Drafts |
| `tools/landmarks.py` | Landmarks |
| `tools/recipe.py` | Compares, and calls the compiler as another program |

A body is a function that says how far a point is inside or outside, and never more than the real distance. Closer to a surface than 10⁻¹⁴ of the largest
coordinate, it does not say on which side the point is. That is 10⁻¹² mm for a part of 100 mm. No 64-bit number is 2π, so a turn counts as whole when its two
angles are what a whole turn is rounded to.

Two pieces that touch have such a surface between them, in the middle of the part, and a turned sketch that touches its axis has one there. The points of generated cases were chosen
without a look at the pieces, so with `--cases` it looks a little to all sides of such a point, and takes a gap or a wall thinner than 40 times this distance for closed. The search for sharp edges does the same, and nothing else.

## Sweeps

**They are exact.** A line of the route makes a straight piece, and an arc a piece that is turned about its axis. At a sharp corner both pieces go on up to the plane halfway between them. All pieces of one route
are one body, so nothing is unclear where they meet. A closed route has no ends. A sweep that comes back to a place where it has been takes that place once.

## Lofts

**They are exact too.** A straight line joins every point of a section to the one that matches it. That gives

- between parallel sections, a section at every height that is again made of lines and arcs
- between two lines that are not parallel, a curved side, for which there is a formula
- between arcs in planes that lean, a side of strips. A strip is halved until its distance from the arc no longer counts.

**It does not decide** a loft whose sides cross or touch each other between two sections.

## Extrusions up to a face

The checker finds the face, as a shell does, in the part as it is at that step. Each line of the extrusion ends where it first meets the surface of that face, and the surface goes on past the edges of
the face. That is decided for flat, cylindrical, conical, ball and ring faces. When a line misses the surface, the step cannot be done. A copy looks for its face at its own place.
How far the longest line can go is worked out from the surface, because a few lines do not show it: close to one that only touches, the others go on for longer and longer.

**It does not decide** the whole extrusion when it is not clear which face is named, when the face is a curved side of a loft, or when a line starts on the surface. If it is not known where it ends, all of its way is left open, however far, and the volume has no upper end. A single line is not decided when it only touches
the surface, so that the last digit would say whether it goes on.

## Fillets and chamfers

The checker finds the sharp edges, follows the [rules](protocol.md#fillet-and-chamfer) for naming them, and works out the cross-section of the blend. It
decides them along

- a straight edge between flat faces, or round ones parallel to it
- a circle around the axis of both its faces, whole or in part
- the crease between two earlier fillets of one radius, on faces that are square to each other, up to where it fades out.

It also decides [where edges end and meet](protocol.md#where-edges-end-and-meet):

- one flat or cylindrical face that ends the edge, straight or slanted
- an edge that goes on along a tangent outline
- two blends that meet while the third edge stays sharp
- two that would meet beyond a short edge between them, when the blend on that edge takes the place, as at the foot of walls that lean with bevels at the corners
- fillets on all edges of a corner between flat faces, however many, all convex or all hollow
- fillets on convex and hollow edges that meet. The odd ones come first, so this step is carried out as several
- the flat corner of three equal chamfers
- faces that are used up to the last bit, and those that are too small by more than 0.000001 mm.

**How a corner is decided.** The middle of the ball stays in a shape that is known exactly. At a corner that is the space between the faces, each moved in by the radius, and along a crease it is an ellipse.
The fillet takes, or fills, all that is farther from this shape than the radius. A section across the crease would be a little different, and wrong.

**It does not decide** what is close to

- an edge of any other form, such as where two cylinders cross, or a round face meets a slanted one. The foot of a rounded corner between two walls that lean is one
- a corner that the [protocol leaves open](protocol.md#corners-without-an-answer), or whose faces are almost across one plane
- a crease between fillets of two radii, one for a ball just as large as those two fillets, and one that runs into something before it fades out
- a corner of three unequal chamfers
- a chamfer beside a round face that is parallel to its edge, or around an arc that is smaller than the chamfer
- an edge of which other blends take a part that does not start at a corner where they meet, or all but very little. At the foot of walls that lean this happens when the blend there is wider than the bevels at the corners
- a blend smaller than 10⁻⁹ of the largest coordinate, or any blend after a revolve that leaves a gap this small in a whole turn
- a blend in a part with a slit or a wall that is thinner than 10⁻¹³ of the largest coordinate. Two faces that are closer than 10⁻¹⁴ of it count as one, because rounding could be the reason
- all edges, when it is not clear which one a step names, or along which ones the blend goes on.

It names the steps with such places, and decides all other points. The history can still be the same part, because that does not depend on what the steps make.

**It is no proof that a blend can be made.** It reports those that cannot be for a reason in the protocol: no such edge, more than one, no room on a face, or other blends that take
all of an edge. Whether a sketch is sound is for the compiler to check.

An unequal chamfer is decided wherever an equal one is, but for the corner of three. The face that the step names gets the first distance, on every edge, also on those to which it goes on along a tangent outline. Where one ends at an edge that goes the other way, such as at the mouth of a pocket, both are carried on.

## Drafts

A draft goes back to the extrusions that made the wall. A flat side of one leans, and an arc becomes a cone. So do the walls that go on smoothly from there. Then the checker looks at every edge of the part from before and
of the new one. Only when both have the same edges, between the same faces, is the draft decided. This holds for

- flat walls and cylinders of extrusions, with every hole through them and every boss, pocket or other face beside them
- the slanted end of an extrusion, or its flat end when the extrusion lies on its side
- walls of which only one of several faces leans
- parts that already have a draft on other walls
- what is added to a hollow part or cut out of it after the shell, such as a boss on a housing.

**It does not decide** a draft

- of a wall that was there before a shell, or on the same surface as one, or of a wall beside a fillet or a chamfer
- of a wall that no extrusion made, such as the side of a loft or a sweep
- by which a wall or an edge comes or goes, or gets another neighbour
- of a flat wall that ends on a round one that stays, or the other way round, when they touch without an edge.

Then every point is open between the old and the new wall, as far as they reach. If it is not even clear which walls lean, the whole part is.

## Patterns and mirrors

**They are exact.** To see whether a point is in a copy, the checker moves the point back to the original, with 60 digits, and rounds once. A step that names features is carried out copy by copy,
each with its own operation, and a blend in a copy looks for its edges there. So what is decided for a feature is decided for its copies. A point looks only at copies that are close, so
among 1,000 studs it takes a few times as long as among two.

## Shells

The checker does not build the hollow. It says of a point of the part whether it is wall, by the [rules](protocol.md#shell). It is, in three cases:

- it is closer than the thickness to a face that is not open, straight across that face
- it is behind an inside corner, between the edge and the place where the copies of its two faces meet, or the same where three faces meet
- it is under an open face that leans, where the copy of the face beside it is carried on.

The surface of an open face that runs on behind an inside corner ends these walls. All other points are in the hollow. That is decided for flat, cylindrical, conical, ball and ring faces, with holes, bosses, thin ribs, and
blends of any radius before the shell, also one that goes on around a round corner. Any step can come after it, a second shell too.

`extreme` needs the center of a face. That of a flat face, and of a round one that goes all the way round, is exact. For any other, up to 400 random points on it give a range that is far wider than chance could make it, and
fewer when they already show that another face is farther. If this leaves open which faces are meant, nothing about the shell is decided.

**It does not decide** what is close to

- what the protocol leaves open: a kink of at most 0.1 rad, an open face that carries on smoothly, and the rounded foot of a rib or a boss without a hollow
- an inside corner of more than three faces, or a line where more than two meet
- an inside corner with a rounding of at most the thickness right beside it, so that the copies would meet somewhere else
- an edge between two faces that are almost parallel, when the search for it gives up
- a part with a curved side of a loft: there nothing about the shell is decided
- a slit or a wall that is thinner than a billionth of the size of the part or its distance from the origin, such as 0.0001 mm at 100,000 mm: there nothing about the shell is decided either
- the end of a wall under an open face, where the edge between that face and a kept one is not decided
- a rounded corner right at an open face, if a wall beside it leans away from that face, so that its copy is carried on there. So it is at the narrow end of a housing. At the wide end all of it is decided
- a place that an earlier blend does not decide.

Near a corner that is not decided, it also leaves open every point closer than the thickness to the surface of a kept face, whether that face goes on there or not. An edge that is not decided still
counts as an edge: the faces beside it may be there, and are not taken for absent. Nor does it decide anything when it cannot tell whether there is a hollow at all, such as in a rod that is just as thick as two walls.

## Landmarks

A mistake in one step can leave most of the part as it was. So for each step there are places where a mistake shows. `--landmarks` writes them, and the [answers of the designs](designs.md) take their test points from them:

```json
{"witnesses": [[[10.0, 0.0, 3.0], true], [[10.2, 0.0, 3.0], false]], "clearance": 0.08, "steps": {"pipe": {"shown": 128, "gone": 8, "small": 0, "undecided": 0}}}
```

`witnesses` and `clearance` are those of a [case](protocol.md). The points come in pairs, one on each side of the surface:

| Step | Where |
|---|---|
| Extrusion | On the walls, at both ends and in the middle of each stretch that other steps leave of a line. On both ends, beside the outline and elsewhere |
| Revolution | On every wall at a few angles, and on both ends if it is no whole turn |
| Shell | Straight under each face that stays, as deep as the wall is thick. At each open face, on the walls around the opening, closer to it than a wall would be |
| Pattern, mirror | On every copy, a few of the places of the step that it copies |
| Loft | On the outline of every section, and a quarter, half and three quarters of the way to the next one. At a tip, and on both ends |
| Sweep | On the outline at the start, at the end, and between, on every piece of the route. On both sides of every corner, and on both ends |
| Draft | On each tilted wall, near the line about which it turns and far from it |
| Fillet | Halfway along each edge: at both ends of the round, in its middle, and on the two faces beside it. The same at three heights of a crease. At a corner, on the ball at each place where it comes to rest, and towards each face. At the end of an edge, on both sides of that end |
| Chamfer | Halfway along each edge, as below, and in the middle of the flat corner of three |
| Unequal chamfer | Halfway along each edge: at both ends of the slope, and on the two faces beside it |
| Extrusion up to a face | On the outline near the start, halfway and near the end. On the end itself, and where the same lines next enter or leave the part |

Each place comes from the meaning of the step, and not from the functions that decide points. One exception is an open face of a shell, where the search for the wall beside it asks the part. For a loft and a sweep, a place is worked out point by point. For a fillet, a ball goes step by step to where it touches both faces, also on a crease. Then the whole part decides whether the place is still there.
**A round edge or a revolution has only a few places all around**, and a later step can cut away every one of them: all four of a chamfered blank lie in gaps when 16 teeth are cut around it. **A cut can be much longer than what there is to cut**, such as a gap that narrows to a point between two teeth of a bevel gear, and then its usual places lie in the open. If none of a fillet, a chamfer, a revolution, a loft or a sweep shows,
the checker looks at up to 60 more along it, at fixed random shares of its length, and on each side of a loft or a sweep at up to 240. It does the same for their copies. Equal steps could all meet the same part of a pattern. There a place only counts if the part would be another one without the step. A ring that is cut off again leaves the face it stood on, and that says nothing about the ring.
`steps` counts them: `shown`, `gone` when a later step took the place away, `small` when there is no room for two points, and `undecided`. Only what shows gives witnesses.

**The distance from the surface** is 1/2000 of the diagonal of the part, straight across the surface. Where there is no room it is halved, up to three times. A place keeps at least 3.7 times that distance from every edge
of its step. Only on a loft and a sweep can it be closer to an edge that a corner of the outline makes. `clearance` is what the checker is sure of for the closest point. For the examples it is 0.06 to 0.08 mm.

It ends with 2 if a place is not decided, or if a step shows nowhere. With `--history` it also writes `wrong`, the points that this history has on the other side, and ends with 1 if there are any.

## Edits by faces

**It reads them and does not work out what they make.** What it says about each form of an edit:

- **Done to the design**, the result is a plain recipe again, and the checker decides it like any other.
- **Done [directly](design-format.md#direct-edits)**, by faces, it only says whether the compiled history has the same steps and edits with the same numbers. A wrong number shows. It cannot say whether both forms make the same part.
  Kernels do that, in `tests/design.py`.
- **Generated parts that are edited** carry a second history, `rebuilt`, which makes the finished part without an edit. `--cases` looks at the points on that one.

Asked for a point of a history with such an edit, it answers "not decided" and ends with 2.

## How it is tested

- **Every point that a formula has decided, in every generated set**: precision, boundary cases, versions 2 and 3, larger parts, the possible neighbours of the requests that
  must be refused, and Synthetic. CI does all of them that are not [held out](suites.md), but only every tenth of the 100,000 Synthetic cases. None is wrong and none is left open.
- **A compiler that drops a step**, for every step of the examples before and after every edit. Each one is caught, with a point that proves it.
- **Blends worked out from only what is near them**, against the same ones worked out from the whole part. And parts that take over what an earlier one has worked out, against the same parts from the start.
- **A dozen other mistakes**, each with such a point: another operation, a height off by a millionth of it, a sketch moved by 0.00001 mm, a diameter taken for a radius, a hole, a
  region or an edge left out, an arc turned round, a blend off by a thousandth, a chamfer for a fillet, and steps in another order. And an edit that is not carried out.
- **Steps that do nothing, and steps that do very little**, such as a cut that takes 0.0001 mm off one corner: left out, put in, or moved by 0.0000001 mm.
- **What is small beside its distance from the origin**, such as a plate of 0.000001 mm at 99,980 mm.
- **Patterns, mirrors and shells by hand**: points on both sides of every face of a dozen parts, small, large and far away. Copies are also compared with the same part written out step by step.
- **Mistakes in them**: a copy or an operation left out, a count, a step, an angle, an axis or a plane that is off, a wall off by a millionth of a millimetre, a face left closed, another face open, and a hollow with a
  rounded corner. Each one is caught, with a point that proves it.
- **Sweeps, lofts, extrusions up to a face, unequal chamfers and drafts by hand**: each against a formula of its own for whether a point is inside, and most against the volume from a closed form. All of them small,
  large, far from the origin and turned in space. For lofts with arcs in planes that lean, against points that are put on the side one by one.
- **Housings by hand**: rounded boxes with a hollow and blends along one to three of its rims, and walls that lean with bevels at the corners and along the foot, solid and hollow, in several orders of the steps. Each against a formula of its own.
- **Mistakes in them, and in fillets and chamfers**, 47 kinds: a section, a hole or a wall left out, corners paired one place round, a loft or a route the other way, a bend left sharp or a corner rounded, a route cut short, a profile that does not turn with
  the route, distances swapped, an angle or a draft to the wrong side, another plane, a pin that stops at the wrong face, a radius that is 2.5% off, an edge at a corner left sharp, and edges in the wrong order. **Each one is caught twice**: by comparing, with a point that proves it, and by the landmarks alone.
- **Lines that almost touch a surface**: 1,500 of them near a ball, a cylinder or a cone, from up to 80 m away, against numbers with 70 digits. Each ends in the right place, or misses. Only one
  that comes within 4 · 10⁻¹⁴ of the largest coordinate may stay undecided.
- **The space of an extrusion up to a face**: 1,500 random sketches before a plane, a ball, a cylinder, a cone or a ring, some almost along the axis and some with a side that only touches. No line ends outside of it.
- **Corners by hand**: three and four edges against the places where the ball touches three faces, creases against the line that its middle follows, and the flat corner of three chamfers. Fillets that end at walls, holes and posts, or that use up a face, in one step and in two. The parts of the
  [`corners` set](planted-mistakes.md), with a corner made wrongly, are never taken for the right part.
- **The landmarks against kernels**: two kernels put every one of them on the right side, in the three examples with the steps of version 3, before and after each of their edits.
- **Random parts with fillets that meet, end somewhere and use up faces**, more than 1,500 of them, against two kernels.
- **Random steps one after the other**, with the new ones among them: no crash, and no two points of which one is inside, the other outside, and both say that the surface is farther away than the other point.
- **Random shells against a slow way.** In a part of boxes a point is in the hollow if the cube around it is inside, so no rule for corners is needed.
- **Random parts against two kernels**, more than 1,500 of them, with patterns, mirrors, blends and shells one after another. Kernels are no proof, so the parts on which they differ from the checker were judged
  one by one from the protocol. In the last runs every difference was a mistake of a kernel, or came from a step of less than 0.000001 mm that the rounding of the random numbers had made. The checker left
  2% to 6% of the points open.
- **Along every edge**, in random parts: the answers beside an edge must be the same close to it and a little further away, and all along it. These two checks found nine causes of wrong answers in the
  checker and one crash. Each has a test, in `Unknown` in `tests/recipe.py`.
- **No value is more than the real distance**, between every two points of which one is inside and one outside.

```sh
python3 -B tests/steps.py
python3 -B tests/recipe.py
```

## Limits

- It reads history versions 1 to 3. A later version brings its own part of the checker.
- Working out 1,000 copies of a blend takes a minute, and so can a second shell of a part with many faces. A part with dozens of rounded edges and a shell takes up to half a minute.
- For a design with 30 to 70 steps, the whole check before and after each edit takes 5 to 12 minutes. Nearly all of that shows that every step changes the part. What the part is takes 1 to 16 seconds.
- After a loft with arcs in planes that lean, a step that names faces takes a few seconds, and after a copy of such a loft up to ten.
- It does not see whether a part falls into pieces. A kernel says how many it has.
- When it looks for sharp edges, or for what blends leave of one, it passes over pieces shorter than about 10⁻¹¹ of the largest coordinate.
- A hole in the way of a fillet can be so narrow, or so far from the origin, that it cannot feel out what is in it. Then it does not decide there. One that
  reaches into the line of touch by less than about 10⁻¹³ of the largest coordinate can count as touching it.
