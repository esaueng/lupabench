# Test parts

Everything that test parts should contain one day. Not all of it is covered yet, and the list is no promise.
[Right answers](answers.md) says where the answer for a part comes from.

Every item has an ID. Each design lists the IDs it covers, so an untested item is visible.

Lengths are millimetres. `L` is the longest side of the part's box.

## A. Sketches

| ID | Item | Include |
|---|---|---|
| A1 | Lines, arcs and circles | Closed outlines, whole circles, arcs over 180° |
| A2 | Holes and islands | 0, 1, 10 and 100 inner loops. Islands inside holes, as separate regions |
| A3 | Tangent outlines | Slots, rounded rectangles, belts round two circles |
| A4 | Nearly tangent joints | Kinks of 0.001°, 0.1° and 5° |
| A5 | Tiny segments | One edge of 0.001 `L` beside long ones |
| A6 | Ellipses | Whole and partial |
| A7 | Splines | Through points and by control points, open and closed, degree 2, 3 and 5, weighted |
| A8 | Lettering | Outlines with holes, at least ten characters |
| A9 | Several regions in one sketch | Apart, sharing an edge, touching at a point |

## B. Basic shapes

| ID | Item | Include |
|---|---|---|
| B1 | Extrude | One side, both sides, uneven sides, very thin, very long |
| B2 | Extrude to a face | To a flat, slanted, cylindrical and freeform face. Through everything |
| B3 | Extrude with taper | Inwards, outwards, with holes, almost to a point |
| B4 | Revolve | Full and partial turns. An outline that touches the axis at a point or along an edge |
| B5 | Sweep along lines and arcs | Pipe bends, square sections, sharp and rounded corners, closed paths |
| B6 | Sweep along a spline | Flat and three-dimensional paths, twist, changing size |
| B7 | Helix | Springs, threads and augers. Left and right hand, tapered, running out |
| B8 | Loft | Two and five sections, different corner counts, with holes, to a point. Square to round [stays unsettled](protocol.md#loft) |
| B9 | Guided loft | Guide curves, tangent and curvature-matched ends |
| B10 | Rib and web | Against flat walls, slanted walls and fillets |
| B11 | Raised and cut lettering | On flat, cylindrical and conical faces |

## C. Combining shapes

| ID | Item | Include |
|---|---|---|
| C1 | Join, cut and intersect | Each pair of plane, cylinder, cone, sphere, torus and freeform faces |
| C2 | Flush faces | Same plane, same cylinder. Exactly flush, and off by 1e-7, 1e-5 and 1e-3 |
| C3 | Tangent contact | A cylinder touching a plane, a hole touching a wall, a ball in a socket |
| C4 | Touching at an edge or a point | Expected result stated for each: joined, separate or refused |
| C5 | Equal pipes crossing | At 90°, 60° and 30°. Radii equal, and different by 1e-6 and 1e-3 |
| C6 | Thin leftovers | Walls and slivers of 0.1, 0.01 and 0.001 |
| C7 | Many tools | 10, 100 and 1,000 holes, in one step and one at a time. Both must give the same part |
| C8 | Several pieces | A cut that leaves two bodies. A join that bridges them |
| C9 | Internal voids | A closed cavity, a cavity inside a cavity, a cut that opens one |
| C10 | A part with itself | Union, cut and intersect with an identical copy |
| C11 | Split | By a plane, a cylinder and a freeform sheet, keeping both sides |

## D. Holes, slots and grooves

| ID | Item | Include |
|---|---|---|
| D1 | Plain holes | Through, blind with flat and drilled bottoms, depth 0.1 to 20 times the diameter |
| D2 | Counterbore and countersink | Near an edge, and on a slanted face |
| D3 | Crossing holes | Centred, off-centre, just touching, blind ends meeting |
| D4 | Holes in curved faces | Into a cylinder, a cone, a ball and a fillet |
| D5 | Holes that break out | Through a side wall, through a fillet, a wall of 0.01 left |
| D6 | Angled holes | 5°, 30° and 80° from the face |
| D7 | Slots and keyways | Open and closed ends, on flats and shafts |
| D8 | Ring grooves | Round a shaft, inside a bore, on a face |
| D9 | Undercuts | T-slots, dovetails |
| D10 | Real threads | Outside, inside, single and multiple start, with a runout |

## E. Walls

| ID | Item | Include |
|---|---|---|
| E1 | Shell | No open face, one, two that touch, two opposite |
| E2 | Shell of a filleted part | Wall thinner than, equal to and thicker than the fillet radius |
| E3 | Shell with several thicknesses | Two and three |
| E4 | Shell with bosses and pockets | Walls that meet inside, thickness at 1%, 10% and 45% of the part |
| E5 | Draft | 0.5°, 3° and 10°. One wall, all walls, with holes and bosses on them |
| E6 | Draft with fillets | Drafted before and after the fillet |
| E7 | Offset the whole part | Outwards and inwards, until a feature closes up |
| E8 | Lips, grooves and snap hooks | On rounded rectangular rims |

## F. Fillets and chamfers

| ID | Item | Include |
|---|---|---|
| F1 | One edge | Outside and inside. Straight, circular, elliptical and freeform edges |
| F2 | Whole outlines | Smooth chains, sharp chains, every edge of the part |
| F3 | Corners | Three, four and five edges. Equal and different radii. [What they mean](protocol.md#where-edges-end-and-meet) |
| F4 | Mixed corners | Inside and outside edges meeting |
| F5 | Ends that run into something | Another fillet, a boss, a hole, a slanted wall, a wall that turns away |
| F6 | Fillets that use up a face | 90%, 100% and 110% of the width available. The last must be [refused](protocol.md#fillet-and-chamfer) |
| F7 | Fillet after fillet | On, across and beside an earlier fillet. In both orders |
| F8 | Fillets at the join of two bodies | Boss on a plate, pipe on a pipe, rib to a wall |
| F9 | Unequal chamfers | Two distances. A distance and an angle |
| F10 | Chamfer beside a fillet | At a corner, and along one chain |
| F11 | Variable fillet | Straight-line and smooth change, on open and closed chains, down to zero |
| F12 | Fillet between two faces | Faces that do not touch, a full round over a rib |
| F13 | Corner setbacks | Three edges with equal and different setbacks |
| F14 | Curvature-continuous fillets | On flat, cylindrical and freeform neighbours |

## G. Repeats

| ID | Item | Include |
|---|---|---|
| G1 | Line, grid and circle patterns | 2, 10, 100 and 1,000 copies |
| G2 | Copies that meet | Overlapping, touching, 0.001 apart |
| G3 | Copies that cross other features | Over an edge, over a fillet, over a void |
| G4 | Mirror | Across a face of the part, and across a gap |
| G5 | Pattern of a group | A boss with its hole and its fillet |
| G6 | Pattern along a curve | An arc and a spline |

## H. Files

STEP only. A script makes each problem from a clean file, so the right part is known.

| ID | Item | Include |
|---|---|---|
| H1 | Who wrote it | Each kernel's own exporter, and desktop CAD |
| H2 | Kind of file | AP203, AP214 and AP242. Millimetres, inches and metres |
| H3 | Outer edge labels | Several edges of one face marked as the outer one. The hole marked instead of the outline |
| H4 | Curves on faces | Missing, inexact, or shifted by a whole turn |
| H5 | Gaps | Edges and corners apart by 1e-6, 1e-4 and 1e-2 |
| H6 | Plain shapes as splines | Planes, cylinders and cones written as freeform faces |
| H7 | Seams | Cylinders with one, two or no seam. Whole spheres and tori |
| H8 | Tiny pieces | Very short edges, sliver faces, doubled corners |
| H9 | Assemblies | Nested placements, one part used many times, mirrored placements |
| H10 | Broken files | A missing face, a face turned inside out, a truncated file. Repair or refuse, never crash |
| H11 | Open sheets | Surfaces that are not a solid |
| H12 | Size | 100, 1,000, 10,000 and 50,000 faces |
| H13 | Names and colours | Kept after import and export |

## I. Edits

Run on imported parts, where no history exists. Each edit is also given
[past its design limit](answers.md#edits-past-the-limit). It must be refused only where no part
can result, or where the step's written meaning says to refuse. For the answer, I7, I8 and I14 take
steps out of the design or put them in. The others mostly change its dimensions.

| ID | Edit | Include |
|---|---|---|
| I1 | Move a flat face along its normal | In and out. Past a hole, a boss and another face's level |
| I2 | Move a face with fillets round it | Fillets keep their radius and follow |
| I3 | Move several faces together | A pocket's wall and floor, a whole boss |
| I4 | Resize a hole or a boss | Bigger, smaller, until it reaches an edge or a neighbour |
| I5 | Change a depth or a height | Pocket, blind hole, boss, step. Until it breaks through or goes flush |
| I6 | Resize a fillet or chamfer | R4 to R6, R4 to R1. One of a chain, all of a chain |
| I7 | Remove fillets and chamfers | One, a chain, all of them, back to sharp corners |
| I8 | Delete a feature | Hole, pocket, boss, rib, and one that crosses another feature |
| I9 | Move a feature | A hole across a face, to another face, on to an edge |
| I10 | Copy or pattern a feature | A hole with its counterbore. A pocket with its fillets |
| I11 | Tilt a face | 1° and 10°, about an edge and about its middle |
| I12 | Change wall thickness | On a shelled part with bosses |
| I13 | Resize a cone, a countersink or a groove | Diameter, angle and depth |
| I14 | Add new features | Fillet, shell, holes and joins on an imported part |
| I15 | Replace a face | With a plane, a cylinder and a freeform surface |
| I16 | Edit a freeform face | Offset it, extend it, match it to a neighbour |

## J. Difficult spots

Dials that apply to any part above. Each is set by a dimension, so one design can be made
harder without a new design.

| ID | Difficulty | Settings |
|---|---|---|
| J1 | Nearly touching | Gap of 1e-6, 1e-4, 1e-2 and 1% of `L` |
| J2 | Nearly tangent | Off by the same four amounts |
| J3 | Thin | Walls of 5%, 1% and 0.1% of `L` |
| J4 | Nearly full | A feature using 50%, 90% and 99% of the room it has |
| J5 | Size | `L` of 0.1, 1, 100, 1,000 and 10,000 |
| J6 | Far away | 1 m, 10 m and 100 m from the origin |
| J7 | Turned | Square to the axes, and turned by awkward angles |
| J8 | Seam in the way | A feature that crosses the seam of a cylinder, cone or torus |
| J9 | Poles and tips | Features at the top of a ball and the tip of a cone |
| J10 | Long and thin | One side 100 and 1,000 times another |
| J11 | Tiny change | Every dimension nudged by 1e-9 of itself |
| J12 | Different order | The same features in another order that should give the same part |
| J13 | Different outline start | The same sketch started from another corner, and run the other way |

## K. Jobs

| ID | Job | Right when |
|---|---|---|
| K1 | Import, ten edits, export, read back | Every step matches its answer |
| K2 | Build with 50 steps, then with 100 | Every tenth step matches |
| K3 | Change an early dimension and rebuild | The result matches a fresh build |
| K4 | Keep hold of an edge or a face | A fillet stays on its edge after K3. A face that was split or removed is reported as such |
| K5 | Undo and redo | The part is the same as before, face for face |
| K6 | There and back | Move a face out and back, resize and restore |
| K7 | Many small moves | 100 small moves equal one large one |
| K8 | Turn a feature off and on | The same part returns |
| K9 | Cancel | The step stops in time and the part is unchanged |

In a browser, K9 may stop the worker and restore the part from a saved copy.

K1 is in the [generated jobs](jobs.md#ten-edits) and in those on [real parts](design-edits.md). K9 is in the first of these. The [trial](trial.md) has a small form of K3 and K4.

## L. Questions about a part

| ID | Question |
|---|---|
| L1 | Volume, area, box |
| L2 | Display mesh: closed, close to the surface, no turned triangles, sensible triangle count |
| L3 | Centre of mass and moments |
| L4 | Is a point inside, outside or on the part |
| L5 | Shortest distance, clash between two parts |
| L6 | Cut by a plane: outline and area |
| L7 | What a ray hits |
| L8 | Normal and curvature at a point, wall thickness |

## M. Freeform surfaces

| ID | Item | Include |
|---|---|---|
| M1 | Trim and extend | A sheet cut by a curve, by another sheet, and carried on past its edge |
| M2 | Join sheets into a solid | Matching edges, and gaps of 1e-5 and 1e-3 |
| M3 | Thicken | Gentle and tight curves, until the inside folds |
| M4 | Fill a gap | Three, four and six sides. Touching, tangent and curvature-matched |
| M5 | Offset a surface | Both sides, until it folds |
| M6 | Smoothness between faces | Measured in position, angle and curvature |

## N. Must be refused

A kernel passes only by refusing and leaving the part unchanged. Scripts make
these cases, and [all of them exist](must-refuse.md) but N6. Each is asked of a part that is there already.

| ID | Request |
|---|---|
| N1 | A sketch that crosses itself or does not close |
| N2 | A size of zero, below zero or not a number |
| N3 | A fillet, shell or draft that cannot fit |
| N4 | A face moved right through the part |
| N5 | A selection that names nothing, or names two things where one is needed |
| N6 | A helix whose turns collide, a sweep that folds into itself |
| N7 | A cut that removes the whole part |

A request is listed here only when no reasonable reading of it gives a part. Where kernels may
fairly differ, the case is left out of the score.

## Size of a part

| Size | Steps |
|---|---|
| Small | 5 to 10 |
| Medium | 11 to 25 |
| Large | 26 to 60 |
| Very large | 61 to 150 |

Steps count after a pattern is written once. A pattern of 100 holes is one step.
