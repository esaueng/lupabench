# A kernel's own numbers

A kernel reports the volume, area and box of the part that it built. Are they true? The judge used to compare them with the
reference and take the kernel's word for the rest. Now it also works them out from the meshes of the part, and says how
accurate that is. So a report can tell a **wrong shape** from a **wrong number**.

## How it works

A mesh cuts the corners of every curved face, so its volume and area are a little off. How much is worked out in two ways:

- **From two meshes.** After the first answer the kernel is asked for the same part again, with a mesh four times as fine.
  What a mesh misses shrinks with its deflection, so the change between the two says what is still missing. This fails
  when a kernel makes both meshes equally coarse in some place.
- **From the bulges.** Where two triangles of a curved face meet, the surface rises above both. The angle between them
  says by how much. This fails when the triangles are crooked.

The estimate lies between the two. **How far they are apart is the accuracy**, with a margin for what both miss. The ledger
holds both for each part, in `comparison.own`.

- While the volume or the area is known no better than to 0.05%, the kernel is asked again, for a mesh 16 times and then 64
  times as fine.
- A part with flat faces only needs no second mesh, when the numbers are those of its mesh.
- A kernel that cannot make a finer mesh is not blamed for it. When it refuses, or gives the same coarse mesh again, the report
  counts the part as not measured and says why. If two meshes said something before a third one failed, that still holds.
- **Nor does a [job](jobs.md) fail by it.** When the kernel crashes, takes too long or says [too much](protocol.md#replay) with the finer mesh, its process and the part are gone.
  If the job has further steps, a new process gets the same requests once more, without counting their time. Its last answer has to be the same as before, number for number, with every triangle.
  If it is not, this may be another part, and the job is not judged.
  After one such failure the job asks for no finer mesh again.
- A kernel can store a flat face as a freeform one, such as the side of a loft. A finer mesh with no more flat pieces than the part has faces
  shows that they are flat, and then it counts. That does not hold for a face that is always round, such as a cylinder.
- **Before a volume or an area counts as wrong, the meshes have to prove it.** A face may rise so little that a mesh is
  allowed to leave it out. So the contradiction has to hold even if each face that looks flat hides as much as the
  deflection permits. Until that is clear, more meshes are asked for, each four times as fine as the last. The fourth is
  the end. If it stays unclear, the part is not blamed.
- **A wrong number is measured on** until it is known to 0.05% as well, so that the grade can say how wrong it is.
- One mesh that proves a number wrong is enough. Else the mesh counts that knows the number best. That is not always the finest one,
  for example when a kernel rounds.
- A mesh does have to keep to the deflection it was [asked for](protocol.md#the-body). One that gets finer in some places
  and stays far too coarse in others counts as the part it shows.

The time of a case is that of the first answer. The further ones are not counted against the kernel, and may take five
times as long as the limit for a case. What they say should not depend on how busy the machine is.

## What the report says

Every part that is not graded `right` has one of these faults:

| Fault | Meaning |
|---|---|
| `shape` | The meshes prove another shape than the reference: another volume or box, a surface in the wrong place, a missed test point |
| `number` | The meshes have the right volume, area and box. Only a number that the kernel reports is wrong |
| `mesh` | The mesh is open, inside out or folded over itself: the right volume, within an area that the kernel itself does not report |
| `undecided` | The difference is smaller than the accuracy, or the part could not be measured |

The report also counts the parts whose meshes contradict a number of the kernel, and names them. That needs no reference,
so it works for DeepCAD parts as well.

**The grade counts this evidence.** A part whose meshes prove it wrong by more than a thousandth is `wrong`, even if the kernel
reports the right numbers. By more than a quarter of that it is not `right`. **No verdict changes**, so scores, baselines
and gates are as before.

## Results

How accurately the judge knows the volume and the area of a part, measured with one kernel and Open CASCADE 7.6.3 as the reader.

### Accuracy

| Pool | Volume, half of the parts | Volume, worst | Area, half of the parts | Area, worst |
|---|---:|---:|---:|---:|
| Precision | 0.0013% | 0.008% | 0.013% | 0.05% |
| Boundary | 0.013% | 0.05% | 0.004% | 0.05% |
| Version 2 | 0.005% | 0.05% | 0.008% | 0.45% |
| Synthetic, a sample of 2,000 | under 0.0001% | 0.008% | under 0.0001% | 0.05% |

In these pools the truth is known. The estimate of the volume was never further off than two fifths of its stated accuracy. That of the
area was within it in all parts whose mesh does not fold over itself. In version 2 the area is known less well than to 0.05% only for
parts whose mesh does.

### STEP imports

Nothing says how large a part in a STEP file is. So the reader is asked for the size first, without a mesh. Then the part gets the mesh that every other case gets,
to a thousandth of its [scale](design.md#the-oracle). The reader's own numbers also have to agree with its own meshes,
because nobody else knows the answer. If they do not, the file is `reference-invalid`.

## What it found

**Meshes that fold over themselves.** Such a mesh has more area than the part, and its area gets *worse* as the mesh gets finer, because neighbouring
triangles fold over each other. The volume is right, and so are the numbers that the kernel reports. The judge accepted such meshes before.

**Numbers of a reader that nobody had checked.** On found files the reader says what is right, so its own numbers have to be proven too.
It has an integrator of its own ([`measure.hxx`](../tools/occt/measure.hxx)). That gives the right numbers for 2,000 generated parts whose
answers are known, and on the files its numbers agree with ever finer meshes.

**A time limit that decided a grade.** The finest mesh of one torus took over a minute, and the limit was one
minute. On a busy machine a planted wrong volume was missed, on an idle one it was caught. That is why a finer mesh has
more time. On some
rounded parts five minutes were not enough either, and some thin ones filled the machine. So the tests of the judge
now make a very fine mesh in another way. They take the coarsest mesh that already has hundreds of triangles on a face,
and cut each triangle in four, two to four times, with the new corners on the surface. That takes seconds, and seldom more
than one gigabyte. When the pieces do not fit together, they start from a finer mesh. When that fails too, the kernel
meshes the part as before.

**A finer mesh that takes hours.** A finer mesh had five times the limit of a case, and that limit is half an hour for found
files. For one file each finer mesh took many times as long as the one before. So a finer mesh now gets ten minutes at most.

**A mesh that kept to its deflection only one way.** On rings that are a hundredth of a millimetre thick, close to its own
precision, one mesh was very fine along the ring, and up to five times too coarse across. Such a mesh
is wrong and looks right, and the report blamed the shape instead of the number. 2 of 200 planted mistakes showed that.
The new way of making a very fine mesh does not have that fault. A kernel whose meshes have it is still
[blamed for the shape](#how-it-works).

**Meshes that never said enough.** Two finer meshes knew the volume of some cones to 0.16% only, so a volume that was 0.1%
off passed in 4 of 200 parts. That is why there is a third one.

## Checked with planted mistakes

[Planted mistakes](planted-mistakes.md) now plant wrong numbers too: a wrong volume, a wrong area, and a part of the wrong
size with the numbers of the right one. Each is caught from 0.1% on, and the report has to name the right fault. [Right
work](right-work.md) checks that no right part is blamed.

## What it does not show

- **The accuracy is an estimate and no proof.** Its margins are fitted to parts whose answers are known. A mesh that is
  wrong in the same way at every fineness deceives it.
- **A small mistake in a large part.** The meshes see a wrong volume from the accuracy in the table on. [Test
  points](design.md#grades) find smaller ones.
- **Where the mistake is.** The report names the number, not the face.
