# The designs, and how their answers are settled

[`designs`](../designs) holds real parts, written as [designs](design-format.md): what they are for, named dimensions, steps, and edits. Every
kernel gets the same questions from them. The first 20 are written by hand.

```sh
python3 -B tools/settle.py designs/*.json --check                 # are the answers still those of the designs? Without a kernel
python3 -B tools/settle.py designs/*.json --cases cache/designs   # a suite for `lupabench run`. Without a kernel
python3 -B tools/settle.py designs/clevis.json --write --cli target/release/lupabench --adapter ONE --adapter OTHER    # settle a design
```

The suite has a case for each part, before and after every edit, and one more for each edit that can be done [by faces](design-format.md#direct-edits).
No case is held out: anyone can see these designs, and kernels may be fixed with them.

## The first 20

| Design | Family | What is in it | Steps | Dimensions | Edits | By faces |
|---|---|---|---:|---:|---:|---:|
| [shelf-bracket](../designs/shelf-bracket.json) | folded-bracket | a bent sheet with round bends, a slot | 5 | 11 | 6 | 5 |
| [jar-lid](../designs/jar-lid.json) | bottle-cap | a shell with a rounded rim, three lugs under it, 24 grips around it | 7 | 13 | 6 | 3 |
| [spur-gear](../designs/spur-gear.json) | spur-gear | 24 teeth, a recessed web, a bore with a key | 7 | 17 | 6 | 4 |
| [welding-neck-flange](../designs/welding-neck-flange.json) | pipe-flange | a hollow cone on a plate, a fillet at its foot, bolt holes on a circle | 7 | 17 | 6 | 4 |
| [clevis](../designs/clevis.json) | clevis | a fork with round ends, a hole through both ears, a hollow shank | 8 | 13 | 6 | 5 |
| [three-belt-pulley](../designs/three-belt-pulley.json) | belt-pulley | three V-grooves, a web between two recesses with rounded corners | 12 | 20 | 8 | 6 |
| [cabinet-hinge](../designs/cabinet-hinge.json) | hinge | three knuckles rolled from a sheet, sunk screw holes | 13 | 16 | 8 | 3 |
| [chain-sprocket](../designs/chain-sprocket.json) | chain-sprocket | 21 teeth with bevelled tips, a hub with a fillet at its foot | 13 | 20 | 7 | 5 |
| [cell-holder](../designs/cell-holder.json) | battery-holder | round troughs side by side, thin slits, walls cut through | 14 | 24 | 7 | 5 |
| [pump-piston](../designs/pump-piston.json) | piston | a shell with bosses inside, ring grooves, crossing bores in the crown | 14 | 19 | 7 | 5 |
| [board-cooler](../designs/board-cooler.json) | heat-sink | 17 thin fins cut across, a long thin hole | 15 | 24 | 7 | 4 |
| [pillow-block](../designs/pillow-block.json) | bearing-block | a round-topped block on a foot, a stepped bore with a groove, fillets that meet | 15 | 25 | 7 | 6 |
| [tapped-plate](../designs/tapped-plate.json) | fixture-plate | a grid of 40 stepped holes, open slots, a pocket with round corners | 15 | 23 | 7 | 6 |
| [cabinet-door](../designs/cabinet-door.json) | louvre-panel | a folded sheet, rows of louvres, a window with a frame | 26 | 38 | 7 | 4 |
| [crane-beam](../designs/crane-beam.json) | beam-with-gussets | a beam of 900 mm with small bevels and holes, gussets, slots in a thin web | 29 | 37 | 7 | 4 |
| [supply-tray](../designs/supply-tray.json) | chassis-tray | a deep shell with a rim, vents in two walls, posts, clips and a fan hole | 33 | 45 | 7 | 4 |
| [three-way-valve](../designs/three-way-valve.json) | valve-body | a tee of pipes around a ball, three flanges, a neck, fillets where pipes meet flanges | 34 | 48 | 8 | 5 |
| [frame-node](../designs/frame-node.json) | tube-frame-joint | six tubes in one point, two of them slanted, split clamps with screws | 35 | 35 | 7 | 4 |
| [press-manifold](../designs/press-manifold.json) | hydraulic-manifold | a block full of stepped bores that cross inside | 68 | 68 | 8 | 4 |
| [reducer-half](../designs/reducer-half.json) | gearbox-housing | a rounded shell, six half-round seats with grooves, ribs, mirrored feet and bolts | 69 | 74 | 8 | 4 |

There are five small designs, eight of medium size, five large and two very large ([sizes](test-parts.md#size-of-a-part)). "By faces" is how many of the edits have both forms.

## When an answer is settled

An answer is the volume, the area, the box and a few [test points](answers.md#test-points) of a part. It is settled when all of this holds:

1. **Two kernels that share no code make the same part.** Their volumes, areas and boxes differ by less than a millionth, and the judge compares the shapes at the strict limits.
   Two versions of a kernel count as one. The tool goes by the name that an adapter gives, so whoever settles has to know that no kernel is a copy of another.
   If one of them has a face whose mesh is coarser than asked for, they are compared again with finer meshes, up to twice.
2. **The [recipe checker](recipe-checker.md) supports it.** The compiled history has the steps of the design, every step changes the part, no place is left undecided, and both kernels
   have every test point on the right side, also those that are added for the mistakes below.
3. **Planted mistakes are caught.** One step is left out, one dimension is off by a tenth, the edit is not done, or another one is done. There are 60 to 230 of these for each design.
   For each, a test point must show that it is another part, and the judge must call it `wrong`. It gets these parts from a real kernel, by its adapter. A part that this kernel cannot make goes to the next one, and only a mistake that asks for the impossible may be refused. Without a step, a later one can name an edge that is not there, and then no kernel makes the part. So all that needs the missing step is left out as well. In all there were 2,345. In 54 of them the mistake asks for the impossible, and the kernel refused it. The judge called the other 2,291 wrong.

**The two forms of an edit must ask for the same part.** The edit by faces is judged against the answer from the changed design. If a kernel makes another part from it and none makes the right one, the design is not settled.
If all of them refuse, it is.

There is one way around that: something other than a kernel has shown that the two forms ask for the same part, such as elementary geometry. `--same-forms clevis--no-oil` says so, and the answer keeps it as `forms`. Then a kernel that makes another part is wrong.
Name every edit for which it was shown, whatever the kernels make of it. If two kernels that share no code make another part and none makes the right one, that is not enough, and somebody has to look.

A kernel that fails is never a reason to change a design. If fewer than two make the part, it has no answer yet, and the tool says so.

[What an answer rests on](evidence.md) says what stays settled when one of the kernels is left out.

A test point is at least 1/100,000 of the diagonal from the surface, and the judge asks for a mesh four times finer than the closest one. If a mistake is too small even for that, or changes nothing, the design is not settled.
Only a dimension that is off gets another chance. A tenth of a slit of 0.1 mm cannot be seen in a part of 300 mm, but that slit is there and has a right answer. So if no point shows a tenth, the dimension is off by a half, or twice as large, and the tool names it when it settles the design.
That is how two dimensions without any effect were found in the valve.

**Test points come from the recipe checker and never from a kernel.** Each step has three pairs of its own, one point inside and one outside, spread over what the step makes. If a mistake gets past all of
them, a point is added that shows it. If the finished part has nothing where the mistake is, such as a hole that an edit fills, the point comes from the wrong part.

**Edits in a row have answers too.** A [plan](trial.md#the-plan-of-a-design) in `designs/jobs` names three edits that follow each other, and an early dimension that changes. The parts after two edits and after all three, and the
one with the early change, are settled in the same way. That makes 220 answers with the 160 above. [Rows of ten edits](design-edits.md) have 200 more, in `designs/edits`. When a design gets a new part, the tool settles only that one, and every older answer that has no test point to tell it from the new part.

## What an answer looks like

`designs/answers/clevis.json` has the parts of `designs/clevis.json`:

```json
{"format": "lupabench.answers/1", "design": "clevis", "parts": {
  "clevis--no-oil": {
    "volume": 35925.596, "area": 11595.381, "bbox": {"max": [15.0, 15.0, 43.0], "min": [-15.0, -15.0, -34.0]}, "shells": 1, "clearance": 0.04395,
    "history": "the digest of the compiled history", "evidence": "agreed",
    "kernels": {
      "springrep 2.6.1": {"volume": 35925.596, "area": 11595.381, "bbox": {"min": [-15.0, -15.0, -34.0], "max": [15.0, 15.0, 43.0]}},
      "OCCT 8.0.2": {"volume": 35925.596, "area": 11595.381, "bbox": {"min": [-15.0, -15.0, -34.0], "max": [15.0, 15.0, 43.0]}}},
    "points": {"body": [[[-15.04396, 0.0, -8.0], false], [[-14.95604, 0.0, -8.0], true]]},
    "by_faces": {"history": "the digest of the edit by faces"},
    "digest": "that of everything above"}}}
```

`kernels` has the volume, area and box of the two kernels on whose agreement the answer rests. It is evidence and no score: it does not say what any other kernel makes of the part, or which kernel can do the edit by faces.

On every change, CI checks without a kernel that every answer is as it was settled, that it still belongs to its design, that the history has the design's steps, that the numbers are those of two kernels, that the checker decides the whole part, that every test point is on its side, and that they tell each part from all others of the same design.
If a design, the compiler or a rule changes a part, the check fails until that design is settled again.

## Writing one

- **Start from what the part does.** Say it in `purpose`, and in brackets what the design leaves out of the real thing.
- **Give every dimension room.** Its limits should allow a tenth more or less, or one more or less of a count. Otherwise no mistake can be planted in it.
- **Put nothing exactly on the edge of what a step can do**, such as a fillet that just uses up a face, or a round face that just touches a wall. Kernels differ there by a rounding error, and the checker does not decide it.
- **Name an edge or a face by a point in its middle**, written in dimensions, so that it still names the same one after every edit.
- **Look at pictures of it.** A person has seen each of these 20. The numbers cannot say that a part looks like no real one.
- **Let the checker run first.** It needs no kernel, and it finds cuts in empty air and steps that do nothing: `python3 -B tools/recipe.py designs/clevis.json`. A large design takes up to ten minutes.

How it is tested: `tests/settle.py`, with the toy kernel under two names. It covers kernels that disagree, one that gives the right numbers and another shape, and two with the same mistake.
