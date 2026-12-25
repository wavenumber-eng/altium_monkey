# Altium output differences

This register lists the places where Altium Monkey's fabrication outputs
differ from what Altium writes for the same board and Altium Monkey keeps
the difference. Differences still being fixed are tracked separately and are not entries here. The outputs are Gerber, NC
drill, IPC-2581, ODB++ and SVG. Altium's side is Altium 26.10.1.6, as
captured from that build, with semantic polygon repour behavior additionally
verified against Altium 26.12.2.8. A bug report alone never decides what Altium
writes: each entry's evidence says how Altium's behaviour was established,
nearly always by a capture.

## How to read it

- **Manufacturing layers match Altium.** Copper, solder mask, paste,
  silkscreen, drill files and the board profile follow Altium's own Gerber
  and NC drill, except where an entry below says otherwise.
- **Drawing layers may differ.** Where Altium draws a mechanical or
  documentation layer wrongly (drill drawings and their tables, layer stack
  tables, dimensions, notes), Altium Monkey draws it correctly and does not
  copy the error. Each such case is listed here. TrueType font choice
  follows Altium's rule on every layer (AOD-033, AOD-048).
- **Fixes are on by default.** Where Altium Monkey fixes an Altium bug, the
  fix is the default. Where an option reproduces Altium's output, the entry
  names it in Python and Rust. Those options are for comparing with Altium's
  files, not for fabrication.
- **IPC-2581 follows Altium's Gerber.** Where Altium's own IPC-2581
  contradicts its own Gerber and NC drill, Altium Monkey follows the Gerber
  and NC drill, and its IPC-2581 writes the same items, except where an
  entry says otherwise (AOD-038, AOD-043), and the IPC-2581 known failures:
  back drills, one stack context of a rigid-flex board, output-time special
  strings. The IPC-2581 export draws its own Fab view, so of the options
  that reproduce Altium's output it takes only those its entries name.
- **ODB++ follows Altium's Gerber and the ODB++ specification.** Where Altium's
  ODB++ contradicts its own Gerber and NC drill or breaks the ODB++Design v8.1
  Update 4 specification, Altium Monkey follows the Gerber, NC drill and
  specification, as listed in the ODB++ section below (`AOD-077` through
  `AOD-090`). Because ODB++ lowers from the same shared Fab view, every
  Fab-view difference below applies identically to ODB++ even on entries
  originally tagged before ODB++ was added.
- **SVG has no Altium counterpart.** It draws the same Fab view as the other
  outputs, so every difference below that the Fab view makes applies to SVG
  too.
- **IDs are stable.** Each entry has an ID, `AOD-001` onwards. An ID is
  never reused or renumbered. The release notes and Altium Monkey's other
  documentation cite these IDs.

Each entry gives its kind:

- **Altium bug fixed:** Altium's output is wrong for the board (missing or
  extra artwork, or a file that breaks its format's specification). Altium
  Monkey writes it correctly.
- **Heal of bad source data:** the board saves data that Altium writes as an
  invalid file. Altium Monkey repairs the geometry and writes a valid file.
- **Deliberate divergence:** Altium Monkey differs on purpose, by decision,
  where Altium's output is not wrong as such or is on a drawing layer.
- **Altium quirk not mirrored:** Altium exhibits an undocumented quirk,
  edge-case artifact, or internal self-contradiction (such as Altium's
  IPC-2581 disagreeing with its own Gerber or NC drill) that Altium Monkey
  intentionally does **not** imitate.
- **Altium bug matched:** Altium's output looks wrong for the board, but
  Altium Monkey writes the same and the entry records it: on a
  manufacturing layer by the rule above, and on every layer where one rule
  decides (the font rule, AOD-033, AOD-048).

Where an entry matches a public Altium BugCrunch report or Altium Forum
thread, its **Evidence** bullet links directly to those discussions.

## Index

| ID | Difference | Kind | Status |
|---|---|---|---|
| [AOD-001](#aod-001) | Zero-length strokes and zero-radius arcs | Altium bug fixed | Done |
| [AOD-002](#aod-002) | Strokes one internal unit long | Altium bug fixed | Done |
| [AOD-003](#aod-003) | Zero-size apertures and strokes of no width | Altium bug fixed | Done |
| [AOD-004](#aod-004) | Gerber format and X2 attributes | Altium bug fixed | Done |
| [AOD-005](#aod-005) | Objects far from the Gerber origin | Altium bug fixed | Done |
| [AOD-006](#aod-006) | Profile arcs whose next vertex is off their circle | Heal of bad source data | Done |
| [AOD-007](#aod-007) | A board outline of one point | Deliberate divergence | Done |
| [AOD-008](#aod-008) | A pad's own mask or paste shape with no region under it | Altium bug fixed | Done |
| [AOD-009](#aod-009) | TrueType text from unhinted outlines | Deliberate divergence | Done |
| [AOD-010](#aod-010) | A face named by a Windows font alias | Not reproduced | Recorded |
| [AOD-011](#aod-011) | Code 39 'H' and 'h' | Altium bug fixed | Done |
| [AOD-012](#aod-012) | Code 128 text outside ASCII | Not reproduced | Recorded |
| [AOD-013](#aod-013) | IPC-2581: lands of slotted pads and of pads inside their hole | Not reproduced | Recorded |
| [AOD-014](#aod-014) | Back drills: the start land and its mask opening | Altium bug fixed | Done |
| [AOD-015](#aod-015) | IPC-2581: a stack that leaves rows out | Not reproduced | Recorded |
| [AOD-016](#aod-016) | IPC-2581: paste of polygon cutouts | Not reproduced | Recorded |
| [AOD-017](#aod-017) | IPC-2581: boards of several substacks | Not reproduced | Recorded |
| [AOD-018](#aod-018) | IPC-2581: arcs whose ends round onto one point | Not reproduced | Recorded |
| [AOD-019](#aod-019) | IPC-2581: expanded openings of curved shapes | Not reproduced | Recorded |
| [AOD-020](#aod-020) | IPC-2581: copies of embedded board arrays | Not reproduced | Done |
| [AOD-021](#aod-021) | IPC-2581: schema conformance | Altium bug fixed | Done |
| [AOD-022](#aod-022) | Drill tables overlap in drill drawings | Altium bug fixed | Done |
| [AOD-023](#aod-023) | A border missing from stroke drill tables | Not reproduced | Recorded |
| [AOD-024](#aod-024) | Drill Table objects Altium redraws at output | Not reproduced | Recorded, deferred |
| [AOD-025](#aod-025) | Layer stack tables Altium does not rebuild | Deliberate divergence | Recorded |
| [AOD-026](#aod-026) | Hatch ends of a layer stack table's board map | Not reproduced | Recorded |
| [AOD-027](#aod-027) | Regions saved as repeated laps | Not reproduced | Recorded |
| [AOD-028](#aod-028) | Dimension lines and a footprint's PlaneClearance rule | Altium bug fixed | Recorded |
| [AOD-029](#aod-029) | Dimension lines to holes under pads | Not reproduced | Recorded |
| [AOD-030](#aod-030) | Pad lands removed on the side a counterhole does not reach | Altium bug matched | Done |
| [AOD-031](#aod-031) | IPC-2581: copper layers past Mid-Layer 30 | Not reproduced | Recorded |
| [AOD-032](#aod-032) | IPC-2581: shelved polygons | Not reproduced | Recorded |
| [AOD-033](#aod-033) | TrueType text draws the installed font before the board's copy | Altium bug matched | Done |
| [AOD-034](#aod-034) | Embedded fonts copied out of a font collection | Heal of bad source data | Done |
| [AOD-035](#aod-035) | IPC-2581: holes of vias with no hole size | Not reproduced | Done |
| [AOD-036](#aod-036) | Region spikes and slivers within 100 nm | Altium bug fixed | Done |
| [AOD-037](#aod-037) | Drill guides: pad slots that save no length | Altium bug fixed | Done |
| [AOD-038](#aod-038) | IPC-2581: slots the NC drill drills nowhere | Not reproduced | Done |
| [AOD-039](#aod-039) | NC drill: slots as long as their hole is wide | Deliberate divergence | Done |
| [AOD-040](#aod-040) | Panels whose embedded board is missing | Deliberate divergence | Done |
| [AOD-041](#aod-041) | IPC-2581: step repeat counts | Altium bug fixed | Done |
| [AOD-042](#aod-042) | Keepout Text | Deliberate divergence | Done |
| [AOD-043](#aod-043) | Arrays nested in an embedded panel | Altium bug matched | Done |
| [AOD-044](#aod-044) | IPC-2581: plane layers that hold no copper | Altium bug fixed | Done |
| [AOD-045](#aod-045) | IPC-2581: Multi-Layer keepout regions written as copper | Altium bug fixed | Done |
| [AOD-046](#aod-046) | Differential pair rule scopes | Altium bug matched | Done |
| [AOD-047](#aod-047) | IPC-2581: drill layers of a span with two drill pairs | Altium bug fixed | Done |
| [AOD-048](#aod-048) | TrueType fonts Altium replaces with its default font | Altium bug matched | Done |
| [AOD-049](#aod-049) | TrueType fonts the machine does not have | Deliberate divergence | Recorded |
| [AOD-050](#aod-050) | Drill guides and drawings of counterhole pairs | Not reproduced | Recorded |
| [AOD-051](#aod-051) | Drill drawings: symbols of holes the NC drill does not drill | Not reproduced | Recorded |
| [AOD-052](#aod-052) | Boards whose embedded font payload is cut short | Altium bug fixed | Done |
| [AOD-053](#aod-053) | A substitution font other than Arial | Deliberate divergence | Done |
| [AOD-054](#aod-054) | Fonts registered earlier in the same Altium session | Not reproduced | Recorded |
| [AOD-055](#aod-055) | NC drill: where some board-edge rout paths start | Not reproduced | Recorded |
| [AOD-056](#aod-056) | Rule scopes refused by policy | Not reproduced | Recorded |
| [AOD-057](#aod-057) | Rule scopes outside the evaluated subset | Not reproduced | Recorded |
| [AOD-058](#aod-058) | IPC-2581: lands for pads of zero or negative size | Altium bug fixed | Done |
| [AOD-071](#aod-071) | IPC-2581: board cutouts on the board's outline | Altium bug fixed | Done |
| [AOD-072](#aod-072) | IPC-2581: mask Texts no substack's film draws | Altium bug fixed | Done |
| [AOD-073](#aod-073) | IPC-2581: package pins turned on the board | Altium bug fixed | Done |
| [AOD-074](#aod-074) | TrueType Texts of no height | Altium bug fixed | Done |
| [AOD-059](#aod-059) | Regions whose sides cross | Altium bug fixed | Done |
| [AOD-060](#aod-060) | NC drill: the board-edge rout of arcs whose vertices are off their saved angles | Altium bug fixed | Done |
| [AOD-061](#aod-061) | NC drill: chords of board-edge rout arcs | Not reproduced | Recorded |
| [AOD-062](#aod-062) | Empty inner copper films of a panel | Altium bug fixed | Done |
| [AOD-063](#aod-063) | Coordinates past the 32-bit range | Altium bug fixed | Done |
| [AOD-064](#aod-064) | IPC-2581: custom pad openings a contraction cuts apart | Not reproduced | Recorded |
| [AOD-065](#aod-065) | IPC-2581: pads of a raw Circle, Arc or RoundRect shape | Not reproduced | Recorded |
| [AOD-066](#aod-066) | IPC-2581: renamed component designators | Not reproduced | Recorded |
| [AOD-067](#aod-067) | IPC-2581: heights of parts whose bodies have no model | Not reproduced | Recorded |
| [AOD-068](#aod-068) | `.Application_BuildNumber` names the writing application | Deliberate divergence | Done |
| [AOD-069](#aod-069) | A part saved without Designator or Comment Texts | Not reproduced | Recorded |
| [AOD-070](#aod-070) | Pick and Place: the file line, rotations and some centres' last place | Not reproduced | Recorded |
| [AOD-075](#aod-075) | IPC-2581: custom pads' percent paste openings | Not reproduced | Recorded |
| [AOD-076](#aod-076) | Custom pad bodies whose arcs disagree with their vertices | Heal of bad source data | Done |
| [AOD-077](#aod-077) | ODB++: space-separated attributes in ROUT feature files | Altium bug fixed | Done |
| [AOD-078](#aod-078) | ODB++: panel STEP-REPEAT rotation truncated to integer degrees | Altium bug fixed | Done |
| [AOD-079](#aod-079) | ODB++: mirrored or flipped embedded board arrays | Altium bug fixed | Done |
| [AOD-080](#aod-080) | ODB++: metric UNITS=MM scaling errors | Altium bug fixed | Done |
| [AOD-081](#aod-081) | ODB++: microscopic arcs quantizing into 360-degree circles | Altium bug fixed | Done |
| [AOD-082](#aod-082) | ODB++: interior board cutouts omitted from profile and wrong rout cutter compensation | Altium bug fixed | Done |
| [AOD-083](#aod-083) | ODB++: self-intersecting surfaces, inverted TrueType boxes and coarse chorded arcs | Altium bug fixed | Done |
| [AOD-084](#aod-084) | ODB++: bottom component mirror flag, shared packages and TOP pin rotation | Altium bug fixed | Done |
| [AOD-085](#aod-085) | ODB++: backdrill, microvia and counterhole layer metadata | Altium bug fixed | Done |
| [AOD-086](#aod-086) | ODB++: dropped inner layers, 32-layer cap, missing coverlays and corrupt zones layer IDs | Altium bug fixed | Done |
| [AOD-087](#aod-087) | ODB++: omitted eda/data on componentless boards, illegal net characters and dropped inner net-ties | Altium bug fixed | Done |
| [AOD-088](#aod-088) | ODB++: undeclared user attributes, duplicate attributes, layer-name collisions and missing matrix/symbol metadata | Altium bug fixed | Done |
| [AOD-089](#aod-089) | ODB++: deep unpacked paths hitting Windows MAX_PATH and case-collision hazards | Deliberate divergence | Done |
| [AOD-090](#aod-090) | ODB++: counterclockwise island contours in rigid-flex zones files | Altium bug fixed | Done |
| [AOD-091](#aod-091) | Legacy `PolygonConnect` rules omitting `AIRGAPWIDTH` | Deliberate divergence (legacy fidelity) | Done |
| [AOD-092](#aod-092) | True layer-to-layer Z-axis via delay (`--via-mode true-z`) | Deliberate divergence (opt-in physics) | Done |

## Strokes and apertures

<a id="aod-001"></a>
### AOD-001: Zero-length strokes and zero-radius arcs

- **Kind:** Altium bug fixed.
- **Outputs:** Gerber, IPC-2581, ODB++ and SVG. Every layer, manufacturing and
  drawing: copper, solder mask, paste, silkscreen and mechanical.
- **Altium writes:** nothing in its Gerber for a stroke that is zero long in
  internal units: the default stroke font's i and j dots, zero-length tracks,
  and zero-radius arcs and circles. A stroke one internal unit long is kept
  (AOD-002). Its IPC-2581 also leaves out the tracks, arcs and circles, but
  keeps the text dots, as lines with equal ends.
- **Altium Monkey writes:** every such stroke, as the disk of its width:
  - in Gerber, a flash of a circle aperture on solder mask, paste and legend
    films; on copper, where only pads are flashed (Ucamco Gerber Layer
    Format Specification 2026.05, section 6.4), a small circular region of
    two half-turn arcs with `.AperFunction` `Conductor` (`NonConductor` for
    a text's dot);
  - in IPC-2581, a circle feature;
  - in ODB++, a round `P` feature (`r<diameter>` symbol);
  - in SVG, a circle.
- **To get Altium's output:** `degenerate_strokes="omit"`.
  - Gerber: Python `fab.to_gerbers(degenerate_strokes="omit")`, Rust
    `GerberOptions::default().with_degenerate_strokes(DrawOrOmit::Omit)`;
    the Gerber view leaves all three kinds out.
  - IPC-2581 (Python): `fab.to_ipc2581(degenerate_strokes="omit")`. The
    tracks and arcs are left out and the text dots kept, as Altium's
    IPC-2581 does.
- **Evidence:** [BugCrunch #1345](https://bugcrunch.live.altium.com/#/bug/1345) (2012, still open, 45 votes; duplicates
  [BugCrunch #2055](https://bugcrunch.live.altium.com/#/bug/2055), [BugCrunch #6200](https://bugcrunch.live.altium.com/#/bug/6200) and [BugCrunch #10802](https://bugcrunch.live.altium.com/#/bug/10802)). [BugCrunch #6200](https://bugcrunch.live.altium.com/#/bug/6200) reports the dots still missing in Altium
  Designer 14.3 and 15.1, after the 14.2 release notes (item #1655) claimed a
  fix. Forum threads [190484](https://forum.live.altium.com/#/posts/190484) and [202465](https://forum.live.altium.com/#/posts/202465). Captured in Altium 26.10.1.6.
- **Status:** done.

<a id="aod-002"></a>
### AOD-002: Strokes one internal unit long

- **Kind:** Altium bug fixed.
- **Outputs:** Gerber and IPC-2581 (SVG draws the same disk). Every layer.
- **Altium writes:** a track one internal unit long (2.54 nm) as a draw from
  a point to itself on its 100 nm Gerber grid, and a circle of radius one
  unit as a full-turn arc with `I-0J0`. Its IPC-2581 writes the i and j dots
  as lines with equal ends. CAM tools warn of zero-length draws when they
  load such files.
- **Altium Monkey writes:** any stroke whose centreline lies within 100 nm of
  one point as the disk of its width, in every format, by one rule. No
  feature of no length is written.
- **To get Altium's output:** none: no option writes a feature of no length.
- **Evidence:** [forum thread 205440](https://forum.live.altium.com/#/posts/205440). Captured in Altium 26.10.1.6.
- **Status:** done.

<a id="aod-003"></a>
### AOD-003: Zero-size apertures and strokes of no width

- **Kind:** Altium bug fixed.
- **Outputs:** Gerber, IPC-2581 and SVG. Every layer.
- **Altium writes:** zero-size apertures, which some CAM tools turn into
  unexpected shapes, as reported against earlier builds. Altium fixed some
  of these cases in Altium Designer 16.1, and 26.10.1.6 leaves zero-length
  strokes out (AOD-001). Altium 26.10.1.6 still writes a stroke that has a
  length but no width: in Gerber as a draw with a zero-size aperture
  (`%ADD16C,0.0000*%`), in IPC-2581 as a line of no width
  (`lineWidth="0"`). Such a track covers no copper.
- **Altium Monkey writes:** never a zero-size aperture. A circle or rectangle
  that rounds to nothing on the output grid is not written. In IPC-2581 a
  stroke with no length and no width is not written, and is reported
  (`ipc2581_dot_without_width`); the Gerber and SVG views state a stroke
  with no length as its disk. A stroke with a length and no width is left
  out of every output, with an info diagnostic.
- **To get Altium's output:** none.
- **Evidence:** a 7.62 mm track of no width on Top Layer, captured in Altium
  26.10.1.6. [BugCrunch #4384](https://bugcrunch.live.altium.com/#/bug/4384) ([BugCrunch #2313](https://bugcrunch.live.altium.com/#/bug/2313) merged into it); forum threads [205440](https://forum.live.altium.com/#/posts/205440)
  and [188262](https://forum.live.altium.com/#/posts/188262), and [54883](https://forum.live.altium.com/#/posts/54883) (2005: a zero-size line aperture traced to a
  designator drawn with a stroke of no width). The 16.1 fixes: items #8940
  and #9469 of the Altium Designer 16.1 release notes (2 May 2016), forum
  thread [216312](https://forum.live.altium.com/#/posts/216312).
- **Status:** done.

<a id="aod-039"></a>
### AOD-039: NC drill: slots as long as their hole is wide

- **Kind:** deliberate divergence.
- **Outputs:** NC drill. The drill files (manufacturing).
- **Altium writes:** a pad slot whose length equals its hole size in the
  `-SlotHoles` file, as a rout of no length: the tool goes down and comes up
  at one point.
- **Altium Monkey writes:** a hit of the same tool at that point, in the
  `-RoundHoles` file. The hole is the same, and so are the hole count and
  the image.
- **To get Altium's output:** none. A rout of no length is a feature of no
  length, which Altium Monkey never writes (the rule of AOD-001).
- **Evidence:** captured in Altium 26.10.1.6.
- **Status:** done.

## Gerber files

<a id="aod-004"></a>
### AOD-004: Gerber format and X2 attributes

- **Kind:** Altium bug fixed. Altium's form is deprecated, and as
  fabrication data it lacks a mandatory attribute.
- **Outputs:** every Gerber file. The image is the same either way.
- **Altium writes:** in its Gerber Files output (its separate Gerber X2
  output was not compared):
  - `%FSLAX44Y44*%`: four decimals of a millimetre, a 100 nm grid, which
    the specification deprecates as low resolution (Ucamco 2026.05, section
    8.2.1.3);
  - the deprecated `G71*` unit command after `%MOMM*%` (section 8.1.1);
  - as `G04 #@!` comments, only `.GenerationSoftware`, `.SameCoordinates`
    and `.FilePolarity`. There is no `.FileFunction`, which fabrication
    data must have (section 6.2), no `.CreationDate`, and no
    `.AperFunction`, `.N`, `.P` or `.C` on objects.
- **Altium Monkey writes,** by default:
  - `%FSLAX46Y46*%`: six decimals of a millimetre, a 1 nm grid, with no
    `G70` or `G71`;
  - Gerber X2 attributes: `.FileFunction` for every layer, `.FilePolarity`,
    `.SameCoordinates` (one GUID per output set), `.GenerationSoftware` and
    `.CreationDate` in each header, and `.AperFunction`, `.N`, `.P` and
    `.C` on objects.
- **To get Altium's output:**
  - plain Gerber with no attributes: Python `x2_attributes=False`, Rust
    `GerberOptions::x2_attributes = false`, or `fab --x1` in the
    Crunchers;
  - Altium's grid: Python `decimal_digits=4`, Rust
    `GerberFormat::decimal_digits = 4`. Four decimals are deprecated; use
    them for comparisons only.
  - Altium Monkey never writes `G71`.
- **Evidence:** all 5,741 Altium 26.10.1.6 Gerber files compared, from 176
  boards, have `FSLAX44Y44`, `MOMM` and `G71`, and none has
  `.FileFunction`. Ucamco 2026.05, sections 6.2, 8.1.1 and 8.2.1.3. Forum
  thread [262948](https://forum.live.altium.com/#/posts/262948) on Ucamco's deprecations; [forum thread 258321](https://forum.live.altium.com/#/posts/258321) (Altium
  Designer 23.10) quotes the same header. Four decimals of a millimetre is
  the Gerber Setup's metric default ([forum thread 71078](https://forum.live.altium.com/#/posts/71078)).
- **Status:** done.

<a id="aod-036"></a>
### AOD-036: Region spikes and slivers within 100 nm

- **Kind:** Altium bug fixed. Altium's file breaks the Gerber
  specification.
- **Outputs:** Gerber. Every layer with regions, copper, solder mask,
  paste, silkscreen and mechanical.
- **Altium writes:** a region as saved, on its 100 nm grid. A ring that goes
  out and comes back along one line, a spike out of an edge or a hole that
  is a sliver, is written with its way out and its way back. Where the two
  ways are less than 100 nm apart they land on the same grid points: the
  contour holds zero-length segments and coincident segments that are not
  horizontal or vertical, which the specification does not allow (Ucamco
  2026.05, section 4.10.3). A strict reader refuses such a file.
- **Altium Monkey writes:** each region contour without what covers less
  than 100 nm across: a point within 100 nm of the one before it is left
  out, as is one where the ring turns straight back, until none is left. A
  spike or sliver narrower than 100 nm is not written, and the rest of the
  region is. The image is the same within 100 nm, and every cut-in is
  horizontal.
- **To get Altium's output:** none: no option writes a contour the
  specification does not allow.
- **Evidence:** captured in Altium 26.10.1.6, on a board with a spike and
  a sliver hole one internal unit wide and a hole edge that runs back and
  forth through points a few nanometres apart. [Forum thread 200829](https://forum.live.altium.com/#/posts/200829) (2013)
  and [forum thread 66214](https://forum.live.altium.com/#/posts/66214) (2007) report related bow-tie and whisker
  artifacts in Altium's Gerber output.
- **Status:** done.

<a id="aod-059"></a>
### AOD-059: Regions whose sides cross

- **Kind:** Altium bug fixed. Altium's file breaks the Gerber
  specification.
- **Outputs:** Gerber. Every layer with regions.
- **Altium writes:** a region whose sides cross each other (a figure eight,
  a teardrop whose two lobes turn opposite ways) as one contour of its
  saved points, crossing itself, and each hole as a clear region after it.
  Every lobe is filled, also where the lobes' signed areas cancel. The
  specification does not allow a contour that crosses itself (Ucamco
  2026.05, section 4.10.3), so what a reader fills there is not defined.
- **Altium Monkey writes:** the region cut at each crossing into the loops
  it makes, each loop its own contour: a loop the region's outline winds
  about is copper, filled by non-zero winding as the Fab view fills an
  outline, and a hole is cut from its loop by a horizontal cut-in. The
  image is Altium's, and every contour is simple. A region whose saved
  points enclose no signed area (equal lobes) has no turn: its start
  follows its saved order, as Altium's IPC-2581 writes it, not Altium's
  contour maker.
- **To get Altium's output:** none: no option writes a contour the
  specification does not allow.
- **Evidence:** captured in Altium 26.10.1.6, on a board with figure eights
  of equal lobes and of lobes whose signed areas cancel, a bow tie whose
  lobes meet at one point, a figure eight with a square hole in one lobe,
  and two 40-point teardrop regions copied from a real board, whose lobes
  cancel. [BugCrunch #10937](https://bugcrunch.live.altium.com/#/bug/10937) (AD 19.0.14), [BugCrunch #8375](https://bugcrunch.live.altium.com/#/bug/8375) (AD 17.1.6), and
  forum threads [66214](https://forum.live.altium.com/#/posts/66214) (2007) and [199744](https://forum.live.altium.com/#/posts/199744) (2013) report self-intersecting
  polygons and fills breaking Gerber viewers.
- **Status:** done.

<a id="aod-005"></a>
### AOD-005: Objects far from the Gerber origin

- **Kind:** Altium bug fixed.
- **Outputs:** Gerber. Seen on drawing layers: mechanical drawings several
  metres from the board.
- **Altium writes:** the coordinates of an object more than 2^31 internal
  units (5454.6 mm) from the output origin wrapped modulo 2^32 units
  (10909.2 mm). Such drawings land on the far side of the frame, spread
  across +/-5.45 m.
- **Altium Monkey writes:** the Fab view keeps every object where it is,
  and SVG and IPC-2581 draw it there. A Gerber coordinate is a 32-bit
  integer (Ucamco 2026.05, section 3.4.1), so at six decimals no file holds
  a point beyond +/-2147.483647 mm. Each object beyond that is left out of
  its Gerber and named by a `gerber_coordinate_out_of_range` error with its
  extent, which the Crunchers' `fab` report lists. Everything else is drawn.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6 on a board with mechanical
  drawings several metres from its origin. Wrapping Altium Monkey's stroke
  ends modulo 2^32 units of the output frame matches about 97% of Altium's
  stroke ends on each of three layers. [Forum thread 69149](https://forum.live.altium.com/#/posts/69149) (2008) reports a
  related effect: objects beyond the format's extent written as garbage
  with no error. AOD-063 records the same wrapping on a second board.
- **Status:** done.

<a id="aod-006"></a>
### AOD-006: Profile arcs whose next vertex is off their circle

- **Kind:** heal of bad source data.
- **Outputs:** the board profile in Gerber, IPC-2581 and SVG
  (manufacturing).
- **Altium writes:** where a saved board outline arc's next vertex is off
  the arc's circle (seen in an outline imported from KiCad), one `G02` or
  `G03` from the arc's vertex to the next vertex, with `I` and `J` to the
  saved centre. The arc's two ends then lie at different distances from its
  centre: 0.3 mm at the start and 0.5 mm at the end on one board. The
  Gerber specification requires both ends of an arc on its circle, up to
  rounding (Ucamco 2026.05, section 4.7.2.2), so CAM tools may read such a
  file either way. Its IPC-2581 profile draws the same arc. An arc of almost
  no sweep is a straight line in its Gerber and a curve to the next vertex
  in its IPC-2581.
- **Altium Monkey writes:** the arc on its saved radius from its vertex to
  the next vertex's angle, then a straight line to that vertex. Every arc's
  ends are on its circle, and the outline stays closed. An arc of almost no
  sweep is a straight line in every output.
- **To get Altium's output:** none (deliberate):
  reproducing Altium's arc would write a Gerber that breaks the
  specification.
- **Evidence:** of 87,007 arcs in Altium 26.10.1.6's Gerbers of 384
  boards, 18 arcs in 13 files end more than 3 units of the last digit off
  their circle; Altium Monkey's files of those boards have none. Ucamco
  2026.05, section 4.7.2.2. No BugCrunch or forum report found.
- **Status:** done.

<a id="aod-076"></a>
### AOD-076: Custom pad bodies whose arcs disagree with their vertices

- **Kind:** heal of bad source data.
- **Outputs:** the copper and pad master layers in Gerber, IPC-2581 and SVG
  (manufacturing).
- **Altium writes:** a custom pad body's arc in its copper Gerber as one
  `G02` or `G03` from the arc's vertex to the next vertex about its saved
  centre, whatever the saved angles say. Where they disagree with the
  vertices the arc is not one a reader can draw, or it turns another way: a
  whole turn saved at a corner has its ends 10 and 70 mil from its centre, an
  arc of no sweep 10 and 61 mil, and an arc whose angles call for a quarter
  turn is written as a half circle into the body. Its IPC-2581 copper writes
  the same arcs, the half circle turned out of the body. Its own solder mask
  and paste openings, in Gerber and IPC-2581, read the body by its saved
  angles: each arc from its start angle's point to its end angle's, a whole
  turn as a circle, an arc of no sweep as its one point, then a straight edge
  to the next vertex.
- **Altium Monkey writes:** the body as Altium's openings read it, in every
  output, its copper included.
- **To get Altium's output:** none, deliberate: Altium's copper would write
  arcs that break the Gerber specification (as AOD-006) and a body its own
  openings do not cover.
- **Evidence:** captured in Altium 26.10.1.6: a board of custom pads with a
  whole-turn arc, an arc of no sweep and an arc whose angles disagree with
  its ends, beside a control. Its solder mask and paste Gerbers match Altium
  Monkey's; its copper, pad master, ODB++ and IPC-2581 copper write the
  saved arcs. No Altium forum or BugCrunch report found.
- **Status:** done.

<a id="aod-007"></a>
### AOD-007: A board outline of one point

- **Kind:** deliberate divergence.
- **Outputs:** the board profile in Gerber, IPC-2581 and SVG
  (manufacturing).
- **Altium writes:** for an outline whose saved vertices leave one point, a
  10 mil (0.254 mm) square centred on that point. Its Gerber profile traces
  the square with a 1 mil line, and its IPC-2581 profile is the same square.
- **Altium Monkey writes:** no profile, and the error `profile_missing`
  for the board. The square is not a board edge. An outline whose rows all
  lie at one point is not this case: Altium and Altium Monkey take the
  board's extent.
- **To get Altium's output:** none (deliberate).
- **Evidence:** captured in Altium 26.10.1.6. No BugCrunch or forum report
  found.
- **Status:** done.

<a id="aod-055"></a>
### AOD-055: NC drill: where some board-edge rout paths start

- **Kind:** not reproduced.
- **Outputs:** NC drill. The board-edge rout file, `-BoardEdgeRout.TXT`
  (manufacturing).
- **Altium writes:** each rout path from its first chord of the corner after
  the path's lowest run. Of several equally low edges it does not always
  take the leftmost, and where the lowest point is on an arc it starts
  elsewhere. On one board it routs the cutouts in another order, its
  central circle first.
- **Altium Monkey writes:** each path from the point after the end of its
  lowest run, the leftmost-starting of equally low runs, with the cutouts in
  their saved order. Each path, its direction and the number of paths are
  Altium's; where some paths start, and that board's cutout order, differ.
- **To get Altium's output:** none yet: Altium's rule for ties and arcs is
  not known.
- **Evidence:** captured in Altium 26.10.1.6: of 320 paths on 246 boards
  with Altium rout references, 298 start where Altium starts them.
- **Status:** recorded.

<a id="aod-060"></a>
### AOD-060: NC drill: the board-edge rout of arcs whose vertices are off their saved angles

- **Kind:** Altium bug fixed.
- **Outputs:** NC drill. The board-edge rout file, `-BoardEdgeRout.TXT`
  (manufacturing).
- **Altium writes:** a rout round an outline in which each arc runs between
  the points of its saved angles, entered from the end nearer the previous
  point, and a straight line joins the next vertex. Its own profile film
  and IPC-2581 draw each arc from its vertex to the next vertex instead.
  Where an arc's vertices are off its saved angles, the two differ. An arc
  whose vertex lies 10 degrees past its start angle is routed from the
  start angle, up to 0.19 mm from the profile. A corner arc whose next
  vertex is its own point (which the profile film draws as a whole circle)
  is routed as a straight line from the previous vertex to the arc's far
  angle: the rout cuts up to 2.43 mm into the board.
- **Altium Monkey writes:** the rout round the board shape, the profile as
  its profile film draws it, offset by the tool radius. A whole circle the
  profile film draws for an arc whose next vertex is its own point is not
  board shape and is not routed.
- **To get Altium's output:** none (deliberate): the rout follows the board
  shape because Altium's rout would cut away board.
- **Evidence:** captured in Altium 26.10.1.6, on a board whose outline arcs
  start and end away from their saved angles. Each point of Altium's rout
  lies on the offset of the arcs taken from their saved angles. No
  BugCrunch or forum report found.
- **Status:** done.

<a id="aod-061"></a>
### AOD-061: NC drill: chords of board-edge rout arcs

- **Kind:** not reproduced. Altium's chords are a valid rout within its
  own tolerance, not wrong for the board, and the rule that spaces them is
  not known.
- **Outputs:** NC drill. The board-edge rout file, `-BoardEdgeRout.TXT`
  (manufacturing).
- **Altium writes:** each arc of a rout path as straight chords: steps of
  about 0.2 radians on the 2.54 mm radius of the tool path round a corner,
  5 degrees on a 15.24 mm radius, the last step shorter. The chords lie up
  to 12.7 um inside the arc on the small radius. Where a chorded arc meets
  a straight edge at a shallow angle (an inside corner of a cutout), its
  last chord ends up to 46 um along the edge past the true intersection.
- **Altium Monkey writes:** the path's arcs as chords within 10 nm of the
  exact offset of the board shape.
- **To get Altium's output:** none: Altium's rule for its chord steps is
  not known.
- **Evidence:** captured in Altium 26.10.1.6, on a rigid-flex board with a
  flex region in a board cutout: every point of Altium's rout lies within
  12.8 um of Altium Monkey's path, but for the last chord end of each
  inside corner, 45.9 um along the edge.
- **Status:** recorded.

<a id="aod-040"></a>
### AOD-040: Panels whose embedded board is missing

- **Kind:** deliberate divergence.
- **Outputs:** Gerber, NC drill, IPC-2581 and SVG, every layer.
- **Altium writes:** no output files for a panel when the child board of
  one of its embedded board arrays is missing or cannot be read, for
  example an array that names no file. Output generation stops on an error
  dialog for each such array, and the status report lists no files.
- **Altium Monkey writes:** the panel's own artwork and every copy of each
  child board it can read, with one error, `embedded_board_child_missing`,
  for each array whose child is missing. The error names the array's record
  and the paths tried. Altium Monkey does not refuse a whole board for one
  missing part.
- **To get Altium's output:** treat the error as a refusal and write
  nothing.
- **Evidence:** captured in Altium 26.10.1.6, on panels whose embedded
  board arrays name no file ("embedded board missing ... file name "" at
  (0mil, 0mil)").
- **Status:** done.

<a id="aod-062"></a>
### AOD-062: Empty inner copper films of a panel

- **Kind:** Altium bug fixed.
- **Outputs:** Gerber, inner signal and plane files.
- **Altium writes:** for a panel that draws a readable child board, an
  empty film for every other inner signal and plane layer of its OutJob's
  plot set, as it writes every other disabled mechanical layer: of
  Mid-Layer 1 to 126 and Internal Plane 1 to 16, each layer the panel and
  its children use, then, of the unused layers in a row, the second, the
  fourth and so on. A two-layer panel gets `.G2`, `.G4`, ..., `.G126` and
  `.GP2`, ..., `.GP16`: 71 empty files that read as a 128-layer board. A
  board that is not a panel, with the same OutJob, gets only the inner
  layers of its stack.
- **Altium Monkey writes:** the inner signal and plane films of the layers
  the panel and its children use, numbered as Altium numbers them, and
  none for an unused layer.
- **To get Altium's output:** none.
- **Evidence:** captured in Altium 26.10.1.6 on panels of embedded board
  arrays, with one and with several readable children of two and four
  layers and a rigid-flex child, on Altium's own example panel of a
  four-layer board (whose OutJob plots Mid-Layer 1 to 30: `.G4` to `.G30`
  after the used `.G1` and `.G2`), and on the plain boards of the same
  OutJob. Panels whose child is missing are written by Altium not at all
  ([AOD-040](#aod-040)). [BugCrunch #17236](https://bugcrunch.live.altium.com/#/bug/17236) (2021, reproduced by Altium,
  archived) and [BugCrunch #26819](https://bugcrunch.live.altium.com/#/bug/26819) (AD 25.8.1, "Excess gerber files of
  panelized PCB after reducing the layer count") report empty internal
  layer films from a board with an embedded board array; forum thread
  [184488](https://forum.live.altium.com/#/posts/184488) (2011) reports empty inner
  films delaying board makers.
- **Status:** done.

<a id="aod-063"></a>
### AOD-063: Coordinates past the 32-bit range

- **Kind:** Altium bug fixed.
- **Outputs:** Gerber; the layers that draw artwork that far out. The case
  captured is a mechanical layer.
- **Altium writes:** a coordinate that lies past the 32-bit range of
  Altium's internal units (about 5.45 m from the origin) wrapped by 2^32
  units, 10909.2 mm, so the artwork lands on the far side of the origin:
  an arc whose start lies at -7055.0742 mm is drawn from 3854.1428 mm.
- **Altium Monkey writes:** the true coordinates, where the file's number
  format holds them. A Gerber coordinate is a 32-bit integer, so at Altium's
  four decimals (millimetres) every such point is written; at six, a point
  past 2147.48 mm is not, and the artwork carries a
  `gerber_coordinate_out_of_range` error instead.
- **To get Altium's output:** none.
- **Evidence:** captured in Altium 26.10.1.6 on a board whose Mechanical 1
  arcs of negative radius (radii of 1.5 to 2.5 m) reach past that range:
  the wrapped arcs' ends and centres differ from the true ones by exactly
  2^32 units, and the same board's arcs within the range are drawn where
  they lie. It is AOD-005's wrapping, seen on arcs of negative radius.
- **Status:** done.

<a id="aod-043"></a>
### AOD-043: Arrays nested in an embedded panel

- **Kind:** Altium bug matched.
- **Outputs:** Gerber, NC drill, IPC-2581 and SVG. Every layer of a panel
  whose embedded board has embedded board arrays of its own.
- **Altium writes:** in its Gerber and NC drill, one level of embedded
  boards: the inner board's own arrays are left out, with no warning. Users
  report this as a bug ([BugCrunch #26295](https://bugcrunch.live.altium.com/#/bug/26295), Altium Designer 25.8.1: "the
  'lower level' boards are not included"; [forum thread 258707](https://forum.live.altium.com/#/posts/258707), Altium
  Designer 24.3; [forum thread 190918](https://forum.live.altium.com/#/posts/190918), 2012) and ask for nesting as a
  feature ([BugCrunch idea #18174](https://bugcrunch.live.altium.com/#/idea/18174)).
  Its IPC-2581 writes the inner board's own arrays as `StepRepeat`s of its
  `Step`, so it holds the boards two levels down.
- **Altium Monkey writes:** the same. Its Gerber, NC drill and SVG draw one
  level of embedded boards and report `embedded_board_nested_not_drawn` (an
  info) for each inner board with arrays of its own; its IPC-2581 writes
  every level, as Altium's does. Where its IPC-2581 places the copies two
  levels down is not checked yet: on the panels captured, some of their
  lands sit elsewhere than Altium's. Drawing nested panels in every output
  is a future feature.
- **To get Altium's output:** this is Altium's output.
- **Evidence:** captured in Altium 26.10.1.6.
- **Status:** done: one level in Gerber, NC drill and
  SVG, every level in IPC-2581. Where the IPC-2581 places the copies two
  levels down is unverified.

## Pads, solder mask and paste

<a id="aod-008"></a>
### AOD-008: A pad's own mask or paste shape with no region under it

- **Kind:** Altium bug fixed.
- **Outputs:** Gerber, IPC-2581 and SVG. Solder mask and paste
  (manufacturing).
- **Altium writes:** a pad that keeps its own shape on a paste or solder
  mask layer loses its automatic opening there. Altium's Gerber and IPC-2581
  then draw only the regions on that layer that the PCB editor saves for the
  shapes it draws. With no region under the pad they draw nothing there, so
  simple per-layer shapes (round, rectangle, rounded rectangle, octagonal),
  custom shapes with no primitives and zero-size shapes all lose their
  stencil or mask opening.
- **Altium Monkey writes:** the automatic opening is removed, and a region
  over the pad is drawn as Altium draws it, whoever owns the region. With no
  region over the pad:
  - a simple shape with a size is drawn at its size and offset, turned with
    the pad (`mask_shape_drawn`);
  - any other shape gives the pad its own opening by its rule or manual
    expansion (`mask_shape_opens_pad`).

  Each warning names the pad. Altium never draws such a shape, so the
  offset of a bottom pad's shape (not mirrored) has no Altium reference.
- **To get Altium's output:** Python
  `board.fab(mask_shapes_without_region="omit")`, Rust
  `FabContext::default().with_mask_shapes_without_region(DrawOrOmit::Omit)`.
  Every output of that `Fab` then draws nothing there.
- **Evidence:** [forum thread 255764](https://forum.live.altium.com/#/posts/255764) (Altium Designer 23.6: "a round shape
  on a square pad ... appears in the pcb design but is not generated
  correctly in the gerber output"). Captured in Altium 26.10.1.6. No
  BugCrunch item found.
- **Status:** done.

<a id="aod-014"></a>
### AOD-014: Back drills: the start land and its mask opening

- **Kind:** Altium bug fixed.
- **Outputs:** Gerber, IPC-2581 and SVG. Copper and solder mask
  (manufacturing).
- **Altium writes:** in its Gerber, no land of a back-drilled via on the
  face the back drill starts from, and no solder mask opening there; the
  board maker plates the hole through that land before drilling the stub
  out, so the land is missing from the artwork. Its IPC-2581 differs from
  its own Gerber: it keeps a land of the back drill's own diameter, not the
  via's, with its solder mask opening, and writes the back drill as a hole
  of platingStatus `VIA` from a layer it names `[BD] Top Layer` to the stop
  layer. Its NC drill drills the hole non-plated under
  `BackDrill : Top Layer to Layer 1`.
- **Altium Monkey writes,** in every output: the via's own land on the face
  the back drill starts from, with the via's own solder mask opening there;
  and no land on the inner layers the back drill passes, short of its stop
  layer. A land the designer removed (unused pad removal) stays removed. Its
  Gerber, NC drill and SVG write the back drill as a non-plated hole of its
  drill pair. Its IPC-2581 export does not write back-drill holes yet, a
  known failure: it writes one hole per via, the via's own.
- **To get Altium's output:** Python
  `board.fab(backdrill_start_lands="omit")`, Rust
  `FabContext::default().with_backdrill_start_lands(DrawOrOmit::Omit)`.
  Every output of that `Fab` then draws no land and no mask opening on the
  start face, as Altium's Gerber does. Altium's IPC-2581 land of the back
  drill's size and its `VIA` hole are not reproduced.
- **Evidence:** [BugCrunch #20902](https://bugcrunch.live.altium.com/#/bug/20902), "Backdrill Begining Pad and Soldermask
  Missing" (New Unsorted, reported in Altium Designer 23.3 and 23.4, still
  reported in Altium Designer 25), and [BugCrunch #20907](https://bugcrunch.live.altium.com/#/bug/20907); [forum thread 247742](https://forum.live.altium.com/#/posts/247742),
  "BackDrilling Removing Start Pad" (2021 to 2024: "Without the pad the via
  cannot be plated"; one user saw the land come back at the back drill's
  diameter instead of the via's, as Altium's IPC-2581 draws it). Captured
  in Altium 26.10.1.6.
- **Status:** done.

<a id="aod-030"></a>
### AOD-030: Pad lands removed on the side a counterhole does not reach

- **Kind:** Altium bug matched.
- **Outputs:** Gerber, IPC-2581 and SVG. Copper and pad masters
  (manufacturing).
- **Altium writes:** no land for a pad on any copper layer where a
  counterbore or countersink of the pad, drilled from either side, is at
  least as wide as the pad's land on that layer. A counterhole drilled from
  the top therefore removes the pad's bottom land as well, though the
  counterhole never reaches the bottom copper: a 50 mil top counterbore
  10 mil deep removes a 35 mil pad's bottom land, and a 60 mil one removes
  the 50 mil bottom land of a pad whose 80 mil top land it keeps. The
  plated hole is left with no land on that side. The solder mask and paste
  openings stay.
- **Altium Monkey writes:** the same. Both Fab views leave out each land a
  counterhole of the pad is at least as wide as, with the info
  `pad_land_inside_counterhole`, because copper follows Altium's Gerber. A
  rectangular land with unequal sides is judged by its larger side, which
  no capture covers yet.
- **To get Altium's output:** this is Altium's output.
- **Evidence:** captured in Altium 26.10.1.6 on a board with counterbores
  and countersinks as wide as, wider than and narrower than their pads'
  lands, from either side. No BugCrunch or forum report found.
- **Status:** done.

<a id="aod-046"></a>
### AOD-046: Differential pair rule scopes

- **Kind:** Altium bug matched.
- **Outputs:** Gerber, IPC-2581 and SVG. Planes, solder mask and paste
  (manufacturing).
- **Altium writes,** as captured: a PlaneClearance rule scoped
  `InDifferentialPairClass`, `InDifferentialPair` or `InAnyDifferentialPair`
  for the vias on a differential pair's nets, free or a component's, and for
  none of the through-hole pads on them, free or a component's; a
  PlaneConnect rule and a SolderMaskExpansion rule so scoped for none of the
  vias, free or a component's, and none of the pads, surface or through; and
  a PasteMaskExpansion rule so scoped for none of the pads. Each such object
  takes the next rule, while an `InNet` rule inserted the same way applies.
  Other rule kinds on pads and vias are not captured. Users report the
  rules' reach changing with the session: [BugCrunch #19126](https://bugcrunch.live.altium.com/#/bug/19126) (Altium Designer
  22.7.1, merged into [BugCrunch #17736](https://bugcrunch.live.altium.com/#/bug/17736)) and [forum thread 249742](https://forum.live.altium.com/#/posts/249742) (versions 20, 21 and
  22) find a differential pair PlaneClearance rule missing from vias until
  they are selected, in the Gerber too.
- **Altium Monkey writes** the same as Altium's outputs from a freshly
  loaded board for the captured kinds. For the others it gives a pad or via
  no differential pair, as in every captured kind but a via's plane
  clearance, and warns (`differential_pair_reach_unshown`).
- **To get Altium's output:** this is Altium's output.
- **Evidence:** captured in Altium 26.10.1.6 (PlaneClearance by
  differential pair class on free vias, a component's vias, free and
  component through pads; PlaneConnect and SolderMaskExpansion by
  differential pair class on free and component vias and through pads, with
  an `InNet` SolderMaskExpansion rule as a positive control;
  SolderMaskExpansion and PasteMaskExpansion on free and component surface
  pads; single-ended controls); [BugCrunch #19126](https://bugcrunch.live.altium.com/#/bug/19126) and [forum thread 249742](https://forum.live.altium.com/#/posts/249742).
- **Status:** done.

<a id="aod-056"></a>
### AOD-056: Rule scopes refused by policy

- **Kind:** not reproduced: Altium's rule is known for some of these
  scopes, but none is implemented yet.
- **Outputs:** Gerber, IPC-2581, ODB++, SVG, DRC, and semantic polygon repour,
  wherever a design rule decides the output (planes, solder mask, paste,
  clearance, and polygon pours).
- **Altium writes:** by its query language: an empty name such as `InNet('')`
  matches every netted object, and a free pad's pad classes and `IsFree` on a
  region without a cutout-kind fact are evaluated. (Absent net/component class
  names, absent or duplicate `IsNamedPolygon` names, and `IsFree` on regions
  with known board-cutout state now evaluate as Altium does.)
- **Altium Monkey writes:** the remaining unimplemented cases are refused. The
  rule is passed over with a `rule_scope_unevaluated` warning, and the next
  rule in priority decides. The output differs where the refused rule would
  have won.
- **To get Altium's output:** none yet: give the rule a scope that names
  what the board has.
- **Evidence:** observed in Altium 26.10.1.6's query-scope handling; not captured.
  No decision keeps these refusals; they stay until the scopes are
  implemented.
- **Status:** recorded.

<a id="aod-057"></a>
### AOD-057: Rule scopes outside the evaluated subset

- **Kind:** not reproduced.
- **Outputs:** Gerber, IPC-2581, ODB++, SVG, DRC, and semantic polygon repour,
  wherever a design rule decides the output (planes, solder mask, paste,
  clearance, and polygon pours).
- **Altium writes:** by every scope its query language evaluates, such as
  `Between`, a bare `ViaSize` as a whole scope, and query functions or
  numeric/property fields outside the evaluated subset (`ViaSize`, `HoleSize`,
  `Width`, `PadXSize_*`, `PadYSize_*`, `PadShape_*`, `Pad_CornerRadius_*`,
  `WithinRoom`, `TouchesRoom`, `Like`, and `PadIsPlated` are evaluated).
- **Altium Monkey writes:** such a rule is passed over with a
  `rule_scope_unevaluated` warning, and the next rule in priority decides.
  The output differs where the passed-over rule would have applied.
- **To get Altium's output:** none yet.
- **Evidence:** the scopes Altium Monkey evaluates are checked against
  Altium 26.10.1.6 captures, among them the via size, hole size and pad
  class scopes of plane, solder mask and paste rules; these are not
  evaluated yet.
- **Status:** recorded.

## Text and barcodes

<a id="aod-009"></a>
### AOD-009: TrueType text from unhinted outlines

- **Kind:** deliberate divergence.
- **Outputs:** Gerber, IPC-2581 and SVG. Every layer with TrueType text,
  copper included (manufacturing and drawing).
- **Altium writes:** TrueType text from the hinted glyph outlines Windows
  GDI gives it: the outline after the font's hinting program has run, its
  points on whole pixels of a cell 2,160 pixels high, its curves flattened
  by GDI, and GDI's own simulated bold and italic for a face that lacks
  them.
- **Altium Monkey writes:** the font's unhinted design outline at the same
  size, flattened, emboldened and slanted by Altium Monkey. It follows every
  rule Altium uses to choose, place, size, clean and fill a glyph, GDI's
  simulated italic included (a face without italic is sheared by 87/256
  about each glyph's baseline, its advances kept, its black box the slanted
  outline's), but not GDI's hinting, its whole-pixel points or its
  emboldening of near-parallel edges. The differences that remain:
  - hinting moves some glyphs: up to 73 um on a 300 mil Arial X, 45 um on
    100 mil Arial Bold Italic;
  - simulated bold where two edges are within about a degree of parallel:
    up to 74 um;
  - very large text, where a GDI pixel is large: 2.4 mm on a copper text
    2.76 m high, whose pixel is 1.28 mm;
  - simulated bold italic: GDI's slant of an emboldened glyph is not
    exactly 87/256, under one pixel across the em (whole-pixel detail; a
    1,000 mil bold italic line is within 32 um, where drawing it upright
    had been 2 mm off);
  - a style a family's faces lack when Altium has registered two or more
    of the board's faces of that family (a board whose first record of the
    family is named with its style): Altium Monkey draws the face Windows'
    font mapper chooses in replays (nearest in weight, then in italic),
    which no capture has checked yet;
  - inverted (knockout) text: a corner Altium's knockout leaves open beside
    a glyph, up to 222 um; one inverted framed text differs by up to 1.2 mm,
    the cause not localized;
  - barcode captions, sized on unhinted ink: about 3 um wider on a 120 mil
    caption;
  - frame word wrap: a TrueType line fits its frame while its unhinted ink
    passes the width by up to two GDI pixels (a fitted tolerance), so a
    line near the width can wrap differently;
  - an advance a font's hinting program moves can be a pixel off (Verdana's
    i, l and Z); a simulated-bold advance, where the face's head flags let
    hinting change advances, is taken from the design advance, where GDI
    takes the hinted glyph's.

  On copper, hinting moves 27 of 1,688 TrueType texts on signal and plane
  layers by more than 1 mil, nearly all of them large display text. None of
  the texts inside a pour or on a plane moves by half its board's smallest
  clearance rule.
- **To get Altium's output:** none (deliberate). This holds
  on every layer, copper included. The TrueType interpreters that could give
  hinting follow GDI on most glyphs but move some much further from it.
- **Evidence:** Altium 26.10.1.6 captures.
- **Status:** done.

<a id="aod-010"></a>
### AOD-010: A face named by a Windows font alias

- **Kind:** not reproduced.
- **Outputs:** Gerber, IPC-2581 and SVG. Layers with TrueType text (seen on
  silkscreen).
- **Altium writes:** a text whose face is a Windows FontSubstitutes alias
  (Helvetica, Times) in the face the board embeds under that name, except
  where Windows' font mapper prefers the alias's own substitute. Replays
  show Arial for Helvetica unless the embedded face has the requested
  weight, proportional pitch and a serif style other than cove, and Times
  New Roman for Times when the embedded face's serif style is cove.
- **Altium Monkey writes:** the board's embedded face.
- **To get Altium's output:** none, not reproduced: the font mapper's rule
  is not known in general.
- **Evidence:** Altium 26.10.1.6 captures.
- **Status:** recorded.

<a id="aod-011"></a>
### AOD-011: Code 39 'H' and 'h'

- **Kind:** Altium bug fixed.
- **Outputs:** Gerber, IPC-2581 and SVG. Any layer with Code 39 barcode
  text (manufacturing or drawing).
- **Altium writes:** full-ASCII Code 39 from a table that holds ('H', "H ")
  where ('h', "+H") belongs, appending every entry that matches. 'H' becomes
  "HH " and 'h' is dropped, so the bars encode other data than the text:
  "MECH" draws as "MECHH ", 40 bars over 103 modules where the standard
  gives 77.
- **Altium Monkey writes:** ISO/IEC 16388 full-ASCII Code 39: 'H' is the
  symbol H and 'h' is "+H", always.
- **To get Altium's output:** none: Altium's table is not a user option.
  Saved barcode widths still count Altium's own encoding.
- **Evidence:** ISO/IEC 16388. Captured in Altium 26.10.1.6. No BugCrunch or
  forum report found.
- **Status:** done.

<a id="aod-012"></a>
### AOD-012: Code 128 text outside ASCII

- **Kind:** not reproduced.
- **Outputs:** Gerber, IPC-2581 and SVG. Any layer with Code 128 barcode
  text.
- **Altium writes:** nothing: its encoder does not advance past a character
  that no Code 128 set holds, so it never finishes encoding the text.
- **Altium Monkey writes:** no bars: its encoder refuses such text.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** Altium's Code 128 encoder does not advance past such a
  character, so capture does not finish.
- **Status:** recorded.

<a id="aod-034"></a>
### AOD-034: Embedded fonts copied out of a font collection

- **Kind:** heal of bad source data.
- **Outputs:** Gerber, IPC-2581 and SVG. Every layer with TrueType text in
  such a font, copper included (manufacturing and drawing).
- **Altium writes:** a board can embed one face of a TrueType collection
  (a `.ttc` file, such as Microsoft YaHei UI, SimSun and NSimSun, MS Gothic,
  Yu Gothic UI or Microsoft JhengHei UI) as Windows gives it to Altium: the
  bytes start at that face's table directory, but every table offset is
  still counted from the start of the collection, so each table lies early
  by the face's offset in the collection. Windows refuses to register such a
  copy, so Altium draws the text in the installed face of that name, or, on
  a machine without it, in the face Windows substitutes.
- **Altium Monkey writes:** the same, by Altium's font rule
  ([Fonts](fonts.md)): the copy is never registered, and the installed face
  of its name draws. Where the installed fonts Altium Monkey judges include
  that face but this machine has no file of it (the standard Windows fonts
  on Linux and macOS), it draws the board's copy healed instead: it finds
  where the copy's tables really are, takes that shift only where every
  table but `head` then has the checksum the copy records, and moves every
  table offset back by it. The font report says so
  (`font_embedded_copy_used`, with the shift). A copy whose shift is not
  confirmed is not guessed at: it is not used, with a warning
  (`font_embedded_copy_unreadable`).
- **To get Altium's output:** this is Altium's output on a machine with the
  installed face. Run on Windows with the font installed.
- **Evidence:** captured in Altium 26.10.1.6 on boards that embed such
  copies, and on a test board embedding copies of two faces of an installed
  collection. A replay of Windows' font registration refuses each copy as
  saved and takes it healed. On ten real boards captured for each such font,
  drawing the healed copy and drawing the installed face give the same
  verdict against Altium's output on every layer.
- **Status:** done.

<a id="aod-049"></a>
### AOD-049: TrueType fonts the machine does not have

- **Kind:** deliberate divergence.
- **Outputs:** Gerber, IPC-2581 and SVG. Every layer with TrueType text or a
  barcode caption, copper included (manufacturing and drawing).
- **Altium writes:** TrueType text from the font installed on the Windows
  machine that makes the output.
- **Altium Monkey writes:** the same font choice ([Fonts](fonts.md),
  AOD-033, AOD-048), but where this machine has no file of the font Altium
  draws (the standard Windows fonts on Linux and macOS, or a font missing
  from a Windows machine), it draws a stand-in: Altium
  Monkey runs on Linux and macOS, and Windows' fonts cannot ship with it.
  - Arial, Times New Roman and Courier New: Arimo, Tinos and Cousine, open
    fonts with the same character widths, drawn at the Windows font's size.
    Every character is placed where Altium places it; the letter shapes
    differ.
  - Another font the board embeds: the board's own copy of it.
  - Any other font: Arimo, Tinos or Cousine by the font's kind (sans serif,
    serif, monospaced), drawn at the Windows font's size. Character widths
    and shapes differ, with a warning (`font_stand_in_approximate`); a
    symbol or East Asian font's characters may be missing.
- **To get Altium's output:** run on Windows with the font installed, or name
  the font's file: Python `board.fab(fonts={"files": [...]})`, Rust
  `FabContext::default().with_fonts(...)` (`FabFontOptions::files`), or
  Altium Cruncher's `fab` configuration
  (`fonts.files`) or `--font-file`.
- **Evidence:** the stand-ins measured against Windows 11's fonts. Tinos and
  Cousine have Times New Roman's and Courier New's units per em, line
  metrics and the advance of every ASCII and Latin-1 character in all four
  styles. Arimo has Arial's advances (one character of Arimo Bold, the micro
  sign, differs) but taller line metrics, so it is drawn at Arial's: at its
  own, its text is 22% too small.
- **Status:** recorded.

<a id="aod-052"></a>
### AOD-052: Boards whose embedded font payload is cut short

- **Kind:** Altium bug fixed.
- **Outputs:** Gerber, NC drill, IPC-2581 and SVG. Every layer.
- **Altium writes:** nothing. A board whose embedded font record holds a
  compressed payload cut short (deflate data that ends before its final
  block, or a stream without its checksum trailer) stops Altium responding
  when it opens the board: no dialog and no output.
- **Altium Monkey writes:** every output. Loading the board's embedded fonts
  ends at that record, as at every payload Altium cannot inflate, so that
  record and every later one count as not embedded: each such font is
  replaced with Arial unless it is installed (AOD-048). The font report
  warns `font_embedded_fonts_end` where a font the texts use loses its
  record.
- **To get Altium's output:** treat the warning as a refusal and write
  nothing.
- **Evidence:** captured in Altium 26.10.1.6: on such a board Altium did not
  respond within 360 s.
- **Status:** done.

<a id="aod-053"></a>
### AOD-053: A substitution font other than Arial

- **Kind:** deliberate divergence.
- **Outputs:** Gerber, IPC-2581 and SVG, wherever Altium replaces a font
  (AOD-048).
- **Altium writes:** the font its PCB Editor preferences name as the
  Substitution font (page True Type Fonts), Arial by default. Under its
  advanced setting `PCB.Text.TTFontSaving` it replaces no font (not
  captured).
- **Altium Monkey writes:** Arial, always; there is no
  option.
- **To get Altium's output:** keep Altium's default Substitution font, with
  the advanced setting off.
- **Evidence:** Altium's preferences page, the warning dialog quoted in
  AOD-048, [BugCrunch #23278](https://bugcrunch.live.altium.com/#/bug/23278) (AD 24.4, `TTFontSaving` and Arial
  substitution), and [forum thread 217442](https://forum.live.altium.com/#/posts/217442).
- **Status:** done.

<a id="aod-054"></a>
### AOD-054: Fonts registered earlier in the same Altium session

- **Kind:** not reproduced.
- **Outputs:** Gerber, IPC-2581 and SVG, wherever TrueType text or a
  barcode caption is drawn.
- **Altium writes:** text by the font cache it keeps for the whole session,
  so a board opened after others meets the fonts they registered and can be
  drawn differently. A panel's embedded boards share the panel's cache (not
  captured).
- **Altium Monkey writes:** every board as the first one opened in a
  session, and each embedded board with its own cache.
- **To get Altium's output:** compare with outputs Altium writes in a fresh
  session, from the board opened first.
- **Evidence:** not captured.
- **Status:** recorded.

<a id="aod-042"></a>
### AOD-042: Keepout Text

- **Kind:** deliberate divergence.
- **Outputs:** Gerber, IPC-2581 and SVG. Copper, overlay and mechanical
  layers.
- **Altium writes:** a keepout Text on its layer as it writes any Text: a
  TrueType or stroke keepout Text on Top Layer or Bottom Layer is copper in
  its Gerber and IPC-2581, free or a component's. Its Gerber writes no
  keepout track, arc, fill or region off the Keep-Out layer; its IPC-2581
  writes Multi-Layer keepout regions as copper (AOD-045).
- **Altium Monkey writes,** by default: no keepout Text on any layer but the
  Keep-Out layer, with a `keepout_text_not_manufactured` info. A keepout
  restricts routing and is not manufactured, as for keepout tracks, arcs,
  fills and regions. On the Keep-Out layer every primitive is drawn, keepout
  Texts included.
- **To get Altium's output:** Python `board.fab(keepout_texts="draw")`,
  Rust `FabContext::default().with_keepout_texts(DrawOrOmit::Draw)`, for
  every output of that `Fab`.
- **Evidence:** captured in Altium 26.10.1.6. No BugCrunch or forum report
  covers keepout Text. Since Altium Designer 17.1, Place > Keepout offers
  every object but Text ([forum thread 230400](https://forum.live.altium.com/#/posts/230400)), so a keepout Text comes from
  older files, paste or the API. Altium has fixed other keepouts written as
  copper as bugs: keepout regions on Top and Bottom Layer in its IPC-2581
  ([BugCrunch #20905](https://bugcrunch.live.altium.com/#/bug/20905), fixed in Altium Designer 25.8.1) and single-layer
  keepouts in its 3D PDF (Altium Designer 18.0.3 release notes, item
  #16714).
- **Status:** done.

## IPC-2581 against Altium's own Gerber

In each entry below, Altium's IPC-2581 contradicts its own Gerber and NC
drill for the same board. Altium Monkey follows the Gerber and NC drill,
which carry the manufacturing intent, and its IPC-2581 writes the same items,
except where an entry says otherwise. None has an
option to reproduce Altium's IPC-2581 but AOD-021, whose negative standoffs
one output profile writes as saved.
Where a BugCrunch or forum report covers the same behaviour, often in
Altium's ODB++, the entry cites it.

<a id="aod-013"></a>
### AOD-013: IPC-2581: lands of slotted pads and of pads inside their hole

- **Kind:** not reproduced.
- **Outputs:** IPC-2581. Copper and solder mask (manufacturing).
- **Altium writes:** in IPC-2581, a pad that is neither round nor
  rectangular as the PCB editor's contour of the pad, which takes in the
  part of its hole that runs past the copper, on both copper layers and
  both solder masks:
  - a 60 x 160 mil rounded rectangle with a 40 mil slot 120 mil long across
    it becomes a 42-point cross reaching 30 mil past each long side;
  - an octagon or rounded rectangle 1.0 mm across in a 2.8 mm round hole,
    plated or not, becomes a 24-point polygon 2.824 mm across, the 24-gon
    about the hole, its solder mask opening the same polygon with no
    expansion. A round or rectangular pad in the same hole keeps its
    1.0 mm land, and an octagon larger than its hole its own outline.

  Its Gerber flashes each pad's own shape, the rounded rectangle or the
  octagon, and its NC drill routes the slot or drills the hole.
- **Altium Monkey writes:** each land as the pad's own shape on its layer,
  as Altium's Gerber flashes it. The slot or hole is a hole.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6.
- **Status:** recorded.

<a id="aod-015"></a>
### AOD-015: IPC-2581: a stack that leaves rows out

- **Kind:** not reproduced.
- **Outputs:** IPC-2581. Solder mask and copper (manufacturing).
- **Altium writes:** in IPC-2581:
  - no solder mask the board's saved stack does not list, though its Gerber
    writes that mask with the pads' openings (overlays and pastes that
    stand in are declared);
  - pad and via lands on a copper layer the stack leaves out, which its
    Gerber leaves bare.
- **Altium Monkey writes,** in every output: the standing-in mask with its
  pad openings, and no land on a left-out copper layer.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6.
- **Status:** recorded.

<a id="aod-016"></a>
### AOD-016: IPC-2581: paste of polygon cutouts

- **Kind:** not reproduced.
- **Outputs:** IPC-2581. Paste (manufacturing).
- **Altium writes:** in IPC-2581, paste for a polygon cutout region that
  saves its own mask modes. Its Gerber opens solder mask for such a region
  and no paste.
- **Altium Monkey writes,** in every output: no paste for a region that is
  not copper (info `region_not_copper_opens_no_paste`), and its solder mask
  opening by its own mode.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6. [BugCrunch #27220](https://bugcrunch.live.altium.com/#/bug/27220) (New
  Unsorted, Altium Designer 26.3) reports the same in Altium's ODB++: paste
  over board cutouts where its Gerber has none, which Altium reproduced
  and traced to the Paste Mask Expansion set on the cutout regions; see also
  [BugCrunch #23149](https://bugcrunch.live.altium.com/#/bug/23149) and [forum thread 258873](https://forum.live.altium.com/#/posts/258873) (AD 23.9.2, polygon cutout
  solder/paste mask openings in ODB++).
- **Status:** recorded.

<a id="aod-017"></a>
### AOD-017: IPC-2581: boards of several substacks

- **Kind:** not reproduced.
- **Outputs:** IPC-2581. Copper and solder mask (manufacturing), on
  rigid-flex boards and on panels whose child boards are rigid-flex.
- **Altium writes:** in IPC-2581:
  - a via opened on both solder masks where its board region's substack
    lists no mask on either face, though its Gerber opens it on no film;
  - each pad and via with a land on every copper layer of its span,
    whatever board region it lies in, where its Gerber draws lands only on
    the layers of the region's substack.
- **Altium Monkey writes,** in Gerber and SVG: no opening for a via on a
  face that lists no mask, and lands only on the region's layers. Its
  IPC-2581 writes every mask and paste film's openings on the one solder
  mask or paste layer, as Altium's does, but it writes one stack context of
  the board, the one with the most layers, and leaves the layers of the
  others out with a warning (`ipc2581_layer_context_not_written`): a known
  failure.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6. [Forum thread 254245](https://forum.live.altium.com/#/posts/254245)
  (Altium Designer 22.6.1) reports rigid-flex multi-substack boards
  exporting as a single stackup in IPC-2581.
- **Status:** recorded.

<a id="aod-018"></a>
### AOD-018: IPC-2581: arcs whose ends round onto one point

- **Kind:** not reproduced.
- **Outputs:** IPC-2581. Any layer.
- **Altium writes:** in IPC-2581, an arc under a quarter turn whose rounded
  ends fall on one nanometre point with its start equal to its end, which
  reads as a full circle: a 10 mil wide arc of almost no sweep becomes a
  circle 5.3 mm across. Its Gerber flashes a dot of the arc's width at its
  start.
- **Altium Monkey writes:** the dot, in every output.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6. [Forum thread 259877](https://forum.live.altium.com/#/posts/259877)
  (Altium Designer 24.7) and [BugCrunch #20152](https://bugcrunch.live.altium.com/#/bug/20152) (Altium Designer 22.10.1)
  report the same effect in Altium's ODB++: a degenerate arc written as a
  full circle.
- **Status:** recorded.

<a id="aod-019"></a>
### AOD-019: IPC-2581: expanded openings of curved shapes

- **Kind:** not reproduced.
- **Outputs:** IPC-2581. Solder mask and paste (manufacturing). The
  difference is within fabrication tolerance.
- **Altium writes:** in IPC-2581, the expanded opening of a region or a
  custom pad as the PCB editor's polygon, two chords per quarter turn
  circumscribing each arc: up to 8.4 um outside the curve at a 4 mil
  expansion, 4.5 um at 2 mil. Its Gerber draws the arcs finely.
- **Altium Monkey writes:** the true offset curve.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6.
- **Status:** recorded.

<a id="aod-064"></a>
### AOD-064: IPC-2581: custom pad openings a contraction cuts apart

- **Kind:** not reproduced.
- **Outputs:** IPC-2581. Solder mask and paste (manufacturing).
- **Altium writes:** where a custom pad's negative solder mask or paste
  expansion cuts its body into pieces, its Gerber opens every piece, each
  the body shrunk by the expansion; its IPC-2581 writes one piece per pad,
  as a coarse polygon, and leaves the others out.
- **Altium Monkey writes:** every piece, as Altium's Gerber opens them, in
  every output.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6 on two custom pads whose body
  is two squares joined by a 10 mil neck, with a Manual -8 mil mask and
  paste expansion: the Gerber opens both squares of each pad, the IPC-2581
  one. No Altium forum or BugCrunch report of it was found.
- **Status:** recorded.

<a id="aod-065"></a>
### AOD-065: IPC-2581: pads of a raw Circle, Arc or RoundRect shape

- **Kind:** not reproduced.
- **Outputs:** IPC-2581. Copper, solder mask and paste (manufacturing).
- **Altium writes:** for a pad saved with the raw shape Circle or Arc
  (TShape 4 or 5), its Gerber flashes a thermal relief (aperture macro
  primitive 7: the pad's X size as the outer diameter, that less twice the
  PlaneConnect air gap as the inner one, four gaps of the PlaneConnect
  conductor width at 45 degrees), and its IPC-2581 writes no land, mask or
  paste opening at all. For a through-hole pad saved with the raw shape
  RoundRect (TShape 7), its Gerber draws nothing and its IPC-2581 writes a
  16-sided polygon about the size of the hole on both copper and both
  solder mask layers.
- **Altium Monkey writes:** what Altium's Gerber draws, in every output:
  the thermal flash as four pieces of copper, mask and paste, and nothing
  for the raw RoundRect pad.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6 on two boards of such pads,
  the second with PlaneConnect and PolygonConnect rules unlike the defaults
  and turned and stretched pads. No Altium forum or BugCrunch report of it
  was found.
- **Status:** recorded.

<a id="aod-066"></a>
### AOD-066: IPC-2581: renamed component designators

- **Kind:** not reproduced.
- **Outputs:** IPC-2581. Assembly (components).
- **Altium writes:** a designator its IPC-2581 already holds under another
  name: four parts all named `Designator1` are written `Designator1`,
  `Designator`, `Designator2` and `Designator3`, in record order, each
  component's pins' `PinRef`s naming it. A designator of one space is
  written `1>`. Forum users report the same rule on designators ending in a
  letter: `U1A` is written `U1A1`, or the first free number after it.
- **Altium Monkey writes:** each designator as the Fab view states it; a
  name the file already holds takes `_2`, `_3` and so on.
- **To get Altium's output:** none: the renaming rule is not known in full.
- **Evidence:** captured in Altium 26.10.1.6, on boards of four or five
  parts that all list `Designator1`, and on one whose designator is a space.
  Forum threads [230236](https://forum.live.altium.com/#/posts/230236) (2018) and [218326](https://forum.live.altium.com/#/posts/218326) report the letter-suffix renaming.
  No BugCrunch item found.
- **Status:** recorded.

<a id="aod-067"></a>
### AOD-067: IPC-2581: heights of parts whose bodies have no model

- **Kind:** not reproduced.
- **Outputs:** IPC-2581. Assembly (components and packages).
- **Altium writes:** a component and package `height` of 25.4 mm, and a
  `standoff` of 0, for a part whose 3D bodies are extrusions without a
  model, whatever their saved overall height and standoff and whatever the
  part's saved HEIGHT. A part whose body has a 3D model gets that body's
  overall height, and a part with no body its saved HEIGHT. Its ODB++
  writes the saved HEIGHT for every part.
- **Altium Monkey writes:** in IPC-2581, the tallest body's overall height
  and the lowest body's standoff for any part with a body, modelled or not.
- **To get Altium's output:** none: why an extrusion reads 25.4 mm is not
  known.
- **Evidence:** captured in Altium 26.10.1.6, on two boards whose parts
  carry extruded bodies of 20 to 70 mil and saved HEIGHTs of 20 to 80 mil
  (one saves none), and on five real-world boards whose bodies are modelled.
  No forum thread or BugCrunch item found.
- **Status:** recorded.

<a id="aod-068"></a>
### AOD-068: `.Application_BuildNumber` names the writing application

- **Kind:** deliberate divergence.
- **Outputs:** Gerber, IPC-2581 and SVG, on every layer a
  `.Application_BuildNumber` Text is drawn.
- **Altium writes:** its own build, such as `26.10.1.6`, the build of the
  application writing the file.
- **Altium Monkey writes:** what the caller gives as the application build
  (Python `board.fab(build_number=...)`, Rust
  `FabContext::default().with_build_number(...)`). Altium
  Cruncher gives its own version in every command that draws a board
  (`fab`, `pcb-svg`, `toon` and `dr` in Python; `fab`, `dr` and
  `pcb-copper-svg` in its native build), so a file says which tool wrote it;
  a project parameter named `Application_BuildNumber` comes first. With no
  build given, the Text is drawn as written, with an info diagnostic.
- **To get Altium's output:** give Altium's build as the application build;
  a project parameter of that name does it for every output.
- **Evidence:** captured in Altium 26.10.1.6 (the build written on each
  layer of a synthetic board with the Text on every output-time layer);
  [BugCrunch idea #21886](https://bugcrunch.live.altium.com/#/idea/21886) confirms that Altium updates `.Application_BuildNumber`
  to the build writing the file.
- **Status:** done.

<a id="aod-069"></a>
### AOD-069: A part saved without Designator or Comment Texts

- **Kind:** not reproduced.
- **Outputs:** Gerber, IPC-2581 and SVG. Top Overlay (manufacturing), and
  the part's name in the IPC-2581, Pick and Place and BOM.
- **Altium writes:** for a component the board saves without its Designator
  and Comment Texts, Texts of its own when it loads the board:
  `Designator1` and `Comment`, drawn at the board origin on Top Overlay,
  and the part named `Designator1` in its other outputs.
- **Altium Monkey writes:** the board as saved: no Text for such a part.
  Only a file Altium did not write saves a part without its Texts; Altium
  saves a placed part with both. `PcbDocBuilder.add_component_texts` gives
  a part its Texts as Altium saves them.
- **To get Altium's output:** none, not reproduced: the Fab view does not
  synthesize Altium's load-time Texts.
- **Evidence:** captured in Altium 26.10.1.6, on synthetic boards whose
  builder-authored parts have no Texts, and in Altium's resave of such a
  board (the Texts it creates).
- **Status:** recorded.

<a id="aod-020"></a>
### AOD-020: IPC-2581: copies of embedded board arrays

- **Kind:** not reproduced.
- **Outputs:** IPC-2581. Every layer of a panel.
- **Altium writes:** each distinct board as a `Step` and each array as a
  `StepRepeat` of its child's step, but:
  - a rotated or mirrored array anchored at the child outline's lower-left
    is placed by its anchor offset not turned with the copy, so every copy
    moves by the same amount, where its Gerber and NC drill turn the
    offset;
  - an array at an angle that is not a multiple of 90 degrees is written as
    an axis-aligned grid of the turned pitch, so the copies after the first
    leave the array's rows and columns;
  - a later array of the same child loses the layers that the first array
    leaves out;
  - `dx` and `dy` may be negative, which the schema does not allow.
- **Altium Monkey writes:** steps and step repeats with each copy where
  Altium's Gerber and NC drill place it. Copies on an axis-aligned grid are
  one `StepRepeat` from the lowest, leftmost copy, so `dx` and `dy` are not
  negative; other copies are one row each. Each set of left-out layers gets
  its own step. Its `nx` and `ny` count the copies, as IPC-2581 defines
  them (AOD-041). The copies of an array whose angle IPC-2581's `angleType`
  cannot hold (112.5 degrees, say) are written as copies in the parent's
  step (`ipc2581_array_written_as_copies`), so the document stays
  schema-valid.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6.
- **Status:** done.

<a id="aod-041"></a>
### AOD-041: IPC-2581: step repeat counts

- **Kind:** Altium bug fixed.
- **Outputs:** IPC-2581. Every layer of a panel.
- **Altium writes:** a `StepRepeat`'s `nx` and `ny` as the copies in each
  direction less one: 0 and 0 for one copy, 1 and 2 for an array of 2 by 3.
  IPC-2581 defines them as the number of steps in each direction, the first
  included, so a viewer that follows the standard drops the last column and
  row. Altium's own ODB++ of the same panel writes the counts (`NX=2`,
  `NY=3` for 2 by 3).
- **Altium Monkey writes:** `nx` and `ny` as the number of copies in each
  direction, the first included: 1 and 1 for one copy, 2 and 3 for 2 by 3.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** IPC-2581C, `StepRepeat`; [BugCrunch #17754](https://bugcrunch.live.altium.com/#/bug/17754) (Altium Designer
  21.9.2: "3x12 exports as 2x11", viewers drop the last row and column) and
  its duplicate [BugCrunch #21861](https://bugcrunch.live.altium.com/#/bug/21861) (Altium Designer 23.9.2), and [forum thread 246436](https://forum.live.altium.com/#/posts/246436)
  (AD 21.3.1/21.6.1). Captured in Altium 26.10.1.6.
- **Status:** done.

<a id="aod-044"></a>
### AOD-044: IPC-2581: plane layers that hold no copper

- **Kind:** Altium bug fixed.
- **Outputs:** IPC-2581. Every internal plane layer.
- **Altium writes** each plane layer with `layerFunction="PLANE"` and
  `polarity="POSITIVE"`, so what it holds is copper. Yet it holds only the
  plane layer's own primitives, its split lines, arcs and fills, and none of
  the plane's copper, antipads or thermal reliefs. A tool that reads the file
  as declared finds the planes blank. Users report exactly that: Altium
  Designer 24.5.2's IPC-2581 negative planes "come as blank" in HyperLynx and
  ANSYS, while Xpedition's import correctly ([forum thread 259468](https://forum.live.altium.com/#/posts/259468), never
  answered). Altium's own Gerber of the same board draws the full plane film.
- **Altium Monkey writes** each plane layer's copper as positive areas, with
  every antipad and relief cut: the same copper its Gerber plane film shows.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6 (a ten-plane board's IPC-2581:
  each GND plane is 6.8 KB of 8 arcs, 4 lines and 2 polygons); forum thread
  [259468](https://forum.live.altium.com/#/posts/259468).
- **Status:** done.

<a id="aod-045"></a>
### AOD-045: IPC-2581: Multi-Layer keepout regions written as copper

- **Kind:** Altium bug fixed.
- **Outputs:** IPC-2581. Copper (manufacturing).
- **Altium writes:** in IPC-2581, each keepout region on the Multi-Layer as
  a net-less copper contour on every copper layer, with keepout
  restrictions 1 and 7 alike. A keepout region on Top Layer is written as
  nothing, and so is a Multi-Layer polygon cutout region on its own. Its Gerber of the same
  board draws nothing for any of them: a keepout restricts routing and is
  not manufactured. A fabricator that builds from the IPC-2581 gets copper
  where the design has none. Users reported the same for keepouts on
  electrical layers ([BugCrunch #20905](https://bugcrunch.live.altium.com/#/bug/20905), reported in Altium Designer 23.4.1;
  a later comment finds it still in 24.3.1, "a VERY serious bug
  that produces incorrect manufacturing data"; [forum thread 258916](https://forum.live.altium.com/#/posts/258916), Altium
  Designer 24.3.1). Altium's fix in Altium Designer 25.8.1
  covers keepout regions on the Top and Bottom layers only, and a comment on
  the report adds polygon cutout regions on a plane layer.
- **Altium Monkey writes** no copper for a keepout region, on any layer, in
  every output, as Altium's Gerber shows it.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6 (Multi-Layer keepouts with
  restrictions 1 and 7, alone and on the outline of a Multi-Layer polygon
  cutout, one across the board's edge; a Top Layer keepout; a Multi-Layer
  polygon cutout alone); [BugCrunch #20905](https://bugcrunch.live.altium.com/#/bug/20905) and [forum thread 258916](https://forum.live.altium.com/#/posts/258916). Forum
  thread [230055](https://forum.live.altium.com/#/posts/230055) (2018) reports a viewer showing a top-side keepout of
  Altium's IPC-2581 as copper on the top layer.
- **Status:** done.

<a id="aod-047"></a>
### AOD-047: IPC-2581: drill layers of a span with two drill pairs

- **Kind:** Altium bug fixed.
- **Outputs:** IPC-2581. Drill (manufacturing).
- **Altium writes:** in IPC-2581, a drill layer for each drill pair, each
  holding every hole of the pair's span, whatever the via's own drill pair
  type. Where one span has two pairs, a regular one and a microvia one, each
  of its holes is listed in both layers: a mechanically drilled via also
  under the microvia layer (`Drill Guide ([uVia] Top Layer - Mid-Layer 1)`)
  and a microvia also under the regular one. A span has two pairs when the
  board saves both, or when a via saves the regular type on a span whose
  only pair is a microvia pair, for which Altium makes a regular pair (the
  other direction, a microvia on a span with only a regular pair, is not
  captured). Its NC drill and
  Gerber drill guides of the same board drill each hole once, in the pair
  of its span and its own type.
- **Altium Monkey writes** each hole once: in IPC-2581 in its padstack,
  with its span, and in its NC drill and Gerber drill films in the pair of
  its span and the type its via saves, as Altium's NC drill and Gerber do.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6 (a regular and a microvia
  pair on one span, a via of each type; a microvia-only span with a via of
  each type; vias saving the regular type on microvia-only spans).
  [BugCrunch #11078](https://bugcrunch.live.altium.com/#/bug/11078) (Altium Designer 19.0.14, fixed) reports the NC drill of
  such a board dropping the regular vias.
- **Status:** done.

<a id="aod-021"></a>
### AOD-021: IPC-2581: schema conformance

- **Kind:** Altium bug fixed.
- **Outputs:** IPC-2581, the whole document.
- **Altium writes:** documents that do not validate against the IPC-2581B
  schema: negative component standoffs, negative step-repeat spacing
  (AOD-020), a literal `No Net`, and net names with characters the schema's
  `qualifiedNameType` does not allow, such as `/` and `.`.
- **Altium Monkey writes,** by default, documents valid against the
  IPC-2581B schema (V3.0): a standoff below zero is written as 0, the
  no-net attribute is left out, and a net name the schema does not allow is
  written by a schema-safe identifier.
- **To get Altium's output:** Python
  `fab.to_ipc2581(negative_standoffs="as_saved")` writes a negative
  standoff as saved, as Altium does; such a document may fail the schema. Nothing else has an option. Rust has no IPC-2581 writer yet.
- **Evidence:** the IPC-2581B schema (V3.0). [BugCrunch #6553](https://bugcrunch.live.altium.com/#/bug/6553) (Altium
  Designer 16.0.8) reported the same class: layer names written as saved,
  spaces included, against the schema's qualified names; [BugCrunch #21317](https://bugcrunch.live.altium.com/#/bug/21317)
  (Altium Designer 23.3.1) reports the ODB++ counterpart for special
  characters in net names.
- **Status:** done.

<a id="aod-031"></a>
### AOD-031: IPC-2581: copper layers past Mid-Layer 30

- **Kind:** not reproduced.
- **Outputs:** IPC-2581. Copper (manufacturing).
- **Altium writes:** in IPC-2581 of a board with more than 32 signal
  layers, the features of Mid-Layer 31 and every layer after it all under
  the one layer feature of Mid-Layer 30. Its Gerber writes each layer's own
  file.
- **Altium Monkey writes,** in every output: each copper layer's own
  features.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6.
- **Status:** recorded.

<a id="aod-032"></a>
### AOD-032: IPC-2581: shelved polygons

- **Kind:** not reproduced.
- **Outputs:** IPC-2581. Copper (manufacturing).
- **Altium writes:** in IPC-2581, a shelved Top Layer polygon's saved
  region, which its Gerber does not draw, and no region for a shelved
  Multi-Layer polygon, which its Gerber draws on Top and Bottom Layer.
- **Altium Monkey writes,** in every output: what Altium's Gerber draws.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6.
- **Status:** recorded.

<a id="aod-035"></a>
### AOD-035: IPC-2581: holes of vias with no hole size

- **Kind:** not reproduced.
- **Outputs:** IPC-2581 (manufacturing: drill).
- **Altium writes:** for a via that saves no hole size, a `Hole` of
  diameter 0 in its IPC-2581. Its NC drill drills no such via, and its
  copper still flashes the via's lands.
- **Altium Monkey writes:** no hole for such a via in any output, as
  Altium's NC drill does. The via's lands are drawn.
- **To get Altium's output:** none, not reproduced: Altium's IPC-2581
  contradicts its own NC drill.
- **Evidence:** captured in Altium 26.10.1.6, on a board with vias with no
  hole beside one with a hole, and on boards that place such vias as copper
  dots. No BugCrunch or forum report found.
- **Status:** done.

<a id="aod-038"></a>
### AOD-038: IPC-2581: slots the NC drill drills nowhere

- **Kind:** not reproduced.
- **Outputs:** IPC-2581 (manufacturing: drill).
- **Altium writes:** in its IPC-2581, a slot hole for a pad slot that saves
  no length, and for a slot that lies within another hole of its drill
  pair. Its NC drill drills neither: a slot needs a length above zero to
  have a hole, and a hole within another hole is drilled once, by the other.
  Its IPC-2581 leaves out round holes within other holes, as its NC drill
  does.
- **Altium Monkey writes:** no hole for a pad slot that saves no length, in
  any output; the pad's lands are drawn. Its NC drill drills nowhere a hole
  that lies within another hole of its drill pair. Its IPC-2581 still
  writes such holes, round ones included, where Altium's leaves the round
  ones out; its drill drawings mark them (AOD-051).
- **To get Altium's output:** none, not reproduced: Altium's IPC-2581
  contradicts its own NC drill.
- **Evidence:** captured in Altium 26.10.1.6, on a board with slots of no
  length and holes inside other holes. No BugCrunch or forum report found.
- **Status:** done for slots of no length and for the NC
  drill. That the IPC-2581 export still writes holes within holes is a
  known failure.

<a id="aod-058"></a>
### AOD-058: IPC-2581: lands for pads of zero or negative size

- **Kind:** Altium bug fixed.
- **Outputs:** IPC-2581. Copper (manufacturing).
- **Altium writes:** in its IPC-2581, a land on Top Layer and Bottom Layer
  for each through-hole pad whose land is saved with a negative size, at
  the absolute size, in a standard primitive named by the negative size: a
  -59.06 mil round land (`CIRCLE_-590552`) as a 1.5 mm circle, a -39.37 mil
  square as a 1.0 mm square, a -40 mil round plated land as a 1.016 mm
  circle. A land saved with a zero side is written as a shape of no area: a
  -196.85 x 0 mil land as a 5 x 0 mm oval, a 60 x 0 mil surface pad as a
  1.524 x 0 mm rectangle. Its Gerber draws no land for any of these pads,
  nor for a pad of 0 x 0.
- **Altium Monkey writes:** no land for a pad whose land has a zero or
  negative width or height, in every output, with an info, as Altium's
  Gerber draws none. The pad's hole is drilled.
- **To get Altium's output:** none.
- **Evidence:** captured in Altium 26.10.1.6, on a board with through-hole
  and surface pads saved with negative, zero and flat lands. Forum thread
  [207290](https://forum.live.altium.com/#/posts/207290) (2014) reports board makers unable to import Altium's IPC-2581
  for a feature of negative size (`RECTANGLE_-300000X-300000`, written then
  as `RectCenter width="-0.762"`), Altium ticket #4361; 26.10.1.6 writes
  the absolute size instead. No BugCrunch item found.
- **Status:** done.

<a id="aod-071"></a>
### AOD-071: IPC-2581: board cutouts on the board's outline

- **Kind:** Altium bug fixed.
- **Outputs:** IPC-2581. The board profile.
- **Altium writes:** the `Profile` `Polygon` as the board's saved outline,
  row for row, and as its `Cutout`s only the holes of the board region it
  rebuilds. A board cutout that touches or crosses the outline gives no
  `Cutout`, and the outline keeps no notch for it, so the file describes a
  board without that cutout. A cutout that lies outside the board gives
  none either. Altium's Gerber profile (`.GM`) of the same board draws
  every cutout, and its PCB editor draws the outline with each notch.
- **Altium Monkey writes:** a cutout touching or crossing the outline
  (within 100 nm) as a notch of the `Profile` `Polygon`: the outline less
  the cutout, its arcs as chords within 10 nm, in whole nanometres. A cutout
  that cuts no board is left out, as Altium leaves it out; every other
  cutout is a `Cutout` as saved. Gerber and SVG draw the profile as saved.
- **To get Altium's output:** the IPC-2581 option `edge_cutouts="drop"`
  (`FabIpc2581Options`, Python and Rust); for a view, Python
  `fab.view(edge_cutouts="drop")`, Rust
  `ViewOptions::default().with_edge_cutouts(FabEdgeCutouts::Drop)`. It
  leaves out both a cutout on the outline and one outside the board.
- **Evidence:** captured in Altium 26.10.1.6: a real board saving 16
  cutouts, 3 of them on its outline, writes 13 `Cutout`s and its `.GM`
  fills all 16; a board whose one cutout lies outside it writes none.
  [BugCrunch #27118](https://bugcrunch.live.altium.com/#/bug/27118) (open, 2026; AD 26.3): footprints with a board cutout
  placed on the board's edge break Altium's ODB++, Gerber and Draftsman
  outputs, while the PCB editor shows the outline with the notch; it lists
  [BugCrunch #22932](https://bugcrunch.live.altium.com/#/bug/22932) (the Draftsman board outline of such footprints) as related. No
  forum thread on IPC-2581 notches was found.
- **Status:** done in the Fab view's `profile()`; the IPC-2581
  writer takes it when it reads the view.

<a id="aod-072"></a>
### AOD-072: IPC-2581: mask Texts no substack's film draws

- **Kind:** Altium bug fixed.
- **Outputs:** IPC-2581. Solder mask (manufacturing), on boards of several
  substacks whose mask films are numbered.
- **Altium writes:** in IPC-2581, the openings of solder mask Texts that no
  substack's mask film draws on the Bottom Solder layer, and none on Top
  Solder. Its Gerber draws them on no film.
- **Altium Monkey writes:** each mask and paste film's openings on the film's
  layer, as the films draw them in Gerber; a mask Text no film draws is in
  no output.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6: a board of several substacks with
  153 such Texts on each face writes them on Bottom Solder only in its
  IPC-2581, and on no film in its Gerber.
- **Status:** done in the IPC-2581 writer on the Fab view.

<a id="aod-073"></a>
### AOD-073: IPC-2581: package pins turned on the board

- **Kind:** Altium bug fixed.
- **Outputs:** IPC-2581. A package's `Pin` shapes (assembly); the padstacks'
  lands are unchanged.
- **Altium writes:** each package pin as a `RectCenter` of its pad's extent
  on the board, square to the board, with no `Xform`: a pad turned on the
  board by an angle that is not a quarter turn is written larger than it is
  (a 4 mm square pad at 45 degrees as 5.656859 mm), and the package's pin
  shapes depend on how the component is turned.
- **Altium Monkey writes:** a pin's own rectangle in the package's frame: its
  sides as a `RectCenter` at its centre, and its turn in the pin's `Xform`,
  to a thousandth of a degree.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6: three boards with pads turned
  45 degrees on the board, in components turned 45, 90 and 180 degrees, each
  pin written as its pad's extent square to the board.
- **Status:** done in the IPC-2581 writer on the Fab view.

<a id="aod-074"></a>
### AOD-074: TrueType Texts of no height

- **Kind:** Altium bug fixed.
- **Outputs:** Gerber, IPC-2581 and SVG. Every layer a Text is drawn on.
- **Altium writes:** a stroke Text of no height nowhere in its Gerber, and a
  TrueType Text of no height as its glyphs about 4 um tall at its place (a
  three-character Text on Top Overlay as three regions under 4 um across).
  Its IPC-2581 writes features for both.
- **Altium Monkey writes:** neither, in any output, with the info
  `degenerate_geometry_skipped`, as a stroke Text of no stroke width is left
  out (AOD-003).
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6: a board of Texts of no height
  on Top Overlay and Top Layer, stroke and TrueType, beside their controls.
  [BugCrunch #22010](https://bugcrunch.live.altium.com/#/bug/22010) (2023, open): Texts of no height are shown in the PCB
  editor, Draftsman and 3D PDF, and not generated in the Gerber.
- **Status:** done in the Fab view.

<a id="aod-075"></a>
### AOD-075: IPC-2581: custom pads' percent paste openings

- **Kind:** not reproduced.
- **Outputs:** IPC-2581. Paste (manufacturing).
- **Altium writes:** for a custom pad under a PasteMaskExpansion rule saved
  with a percentage, its Gerber opens the body moved by the distance Altium
  gives a round land of the body's area (8.82 mil at -40% and 4.62 mil at
  +25% for an 80 x 80 mil L body of 4800 square mils); its IPC-2581 moves the
  body by another distance (8.98 and 4.99 mil).
- **Altium Monkey writes:** the Gerber's opening, in every output.
- **To get Altium's output:** none, not reproduced.
- **Evidence:** captured in Altium 26.10.1.6 on a board of percent paste
  rules on each land shape: its Gerber and IPC-2581 agree on every other
  land. No Altium forum or BugCrunch report of it was found.
- **Status:** recorded.

## Drawing layers

<a id="aod-022"></a>
### AOD-022: Drill tables overlap in drill drawings

- **Kind:** Altium bug fixed.
- **Outputs:** Gerber and SVG. The drill drawings, `.GD1` to `.GD<n>`
  (drawing).
- **Altium writes:** for a TrueType `.Legend` text on the drill drawing
  layer, the PCB editor's Drill Table of every drill pair, each built from
  the same origin, in every drill pair's drawing. The tables overlap, and a
  later table's cleared cells erase an earlier one's text.
- **Altium Monkey writes:** in each drill pair's drawing, only its own
  pair's table, laid out as Altium lays out each table, with its lowest,
  leftmost ink on the text.
- **To get Altium's output:** none (deliberate): drill drawings are
  documentation layers, where Altium's bugs are fixed and not copied.
- **Evidence:** [BugCrunch #4600](https://bugcrunch.live.altium.com/#/bug/4600) (2014, "All Drill Tables overlap in Gerber
  Output"), [BugCrunch #5698](https://bugcrunch.live.altium.com/#/bug/5698) (Altium Designer 15), and [BugCrunch #8939](https://bugcrunch.live.altium.com/#/bug/8939) and [BugCrunch #9023](https://bugcrunch.live.altium.com/#/bug/9023) (Altium Designer
  18, "All layer pairs (separate tables)"), and forum threads [248563](https://forum.live.altium.com/#/posts/248563)
  (AD 21.7.1) and [257874](https://forum.live.altium.com/#/posts/257874) (AD 24.0.1). Captured in Altium 26.10.1.6, and on
  one board in 25.8.1.
- **Status:** done.

<a id="aod-023"></a>
### AOD-023: A border missing from stroke drill tables

- **Kind:** not reproduced.
- **Outputs:** Gerber and SVG. The drill drawings (drawing).
- **Altium writes:** for a stroke `.Legend`, in some drill drawings, its
  tables without the border between the Physical Length and Rout Path
  Length columns. Other drawings of the same board, and other boards, keep
  it.
- **Altium Monkey writes:** the full border.
- **To get Altium's output:** none, not reproduced: no rule found.
- **Evidence:** captured in Altium 26.10.1.6.
- **Status:** recorded.

<a id="aod-024"></a>
### AOD-024: Drill Table objects Altium redraws at output

- **Kind:** not reproduced.
- **Outputs:** Gerber and SVG. The drill drawings (drawing).
- **Altium writes:** a Drill Table object drawn again from its settings in
  each drill pair's drawing: that pair's rows (its holes, grouped by the
  table's columns), its column widths fitted to the current cell text
  (template names, units), its top ink, like its left ink, at the table's
  saved corner, and its rows sized by the ink height of GDI's hinted text.
  On boards with one drill pair, its table is 0.108 mm lower at the bottom
  and 0.152 mm at the top than the tracks and texts the board saves with
  it, and 0.119 mm narrower in all. On boards with several pairs, each
  pair's drawing holds its own table, and a saved table that is stale
  differs in its cell text and column widths by millimetres.
- **Altium Monkey writes:** the table's saved tracks and texts, in every
  drill pair's drawing: the rows and columns of the pair and the moment the
  board last generated it.
- **To get Altium's output:** none. Drawing each pair's own table is
  deferred: the drill table is a drawing aid, and the
  Altium Monkey API gives what is needed to build a table of one's own.
- **Evidence:** captured in Altium 26.10.1.6, on boards with one and with
  several drill pairs.
- **Status:** recorded, deferred.

<a id="aod-025"></a>
### AOD-025: Layer stack tables Altium does not rebuild

- **Kind:** deliberate divergence.
- **Outputs:** Gerber, IPC-2581 and SVG. The table's layer (drawing).
- **Altium writes:** each layer stack table rebuilt from the board's
  current stack when it loads the board, with two exceptions, which draw
  their saved members (so a table saved with none draws nothing):
  - a table that Altium's store of the board's unions passes over when it
    loads the board, which depends on how the unions are stored, not on the
    table;
  - a table whose saved far corner equals its near corner.
- **Altium Monkey writes:** every table rebuilt by Altium's rules.
- **To get Altium's output:** none, deliberate. On a board Altium saved, a
  skipped table's saved members are its last rebuild, so the difference
  shows mainly on boards written by other tools.
- **Evidence:** Altium 26.10.1.6 captures, and Altium's own save of such a
  board.
- **Status:** recorded.

<a id="aod-026"></a>
### AOD-026: Hatch ends of a layer stack table's board map

- **Kind:** not reproduced.
- **Outputs:** Gerber, IPC-2581 and SVG. The table's layer (drawing).
- **Altium writes:** a board map's 1 mil hatch lines ending 0.5 to 0.8 mil
  (13 to 20 um) past the edge of their board region.
- **Altium Monkey writes:** each hatch line cut at the region's edge.
- **To get Altium's output:** none, not reproduced: the rule behind the
  distance is not found.
- **Evidence:** captured in Altium 26.10.1.6.
- **Status:** recorded.

<a id="aod-027"></a>
### AOD-027: Regions saved as repeated laps

- **Kind:** not reproduced.
- **Outputs:** Gerber. Mechanical layers (drawing).
- **Altium writes:** nothing for some regions whose contour is saved as two
  laps of the same vertices: on some layers every one, on others some of
  them. It writes single-lap regions, and smaller sets of two-lap regions,
  as saved. No rule by kind, turning, shape-based form or count was found.
  Every loss seen is on a mechanical layer; on silkscreen such regions are
  written.
- **Altium Monkey writes:** every region, each contour of several laps as
  one lap, filled by nonzero winding, as Altium fills those it writes.
- **To get Altium's output:** none, not reproduced: no rule found.
- **Evidence:** captured in Altium 26.10.1.6.
- **Status:** recorded.

<a id="aod-028"></a>
### AOD-028: Dimension lines and a footprint's PlaneClearance rule

- **Kind:** Altium bug fixed.
- **Outputs:** Gerber and SVG. Dimensions on mechanical layers (drawing).
- **Altium writes:** a dimension's extension lines to a pad stopping as for
  the board-wide PlaneClearance rule, even where a rule scoped by the pad's
  footprint applies. On one board, 390 mil non-plated mounting holes take a
  100 mil footprint rule over the board-wide 20 mil: its plane films void
  them by 100 mil, but its dimensions stop as for 20 mil, 225 mil short.
- **Altium Monkey writes:** the hole grown by the rule that applies to the
  pad, as the plane films do: the lines stop 305 mil short.
- **To get Altium's output:** none (deliberate, drawing layer).
- **Evidence:** captured in Altium 26.10.1.6.
- **Status:** recorded.

<a id="aod-029"></a>
### AOD-029: Dimension lines to holes under pads

- **Kind:** not reproduced.
- **Outputs:** Gerber and SVG. Dimensions on mechanical layers (drawing).
- **Altium writes:** on one board, extension lines to 126 mil non-plated
  holes under 122 mil pads stopping at the pick gap plus half the hole, 73
  mil from the pad centre, as the dimensions' saved bounds also hold.
- **Altium Monkey writes:** the general rule, the pick gap plus half the pad
  grown by its 3 mil solder mask rule: 74 mil, 26 um further out. Altium
  follows that rule itself on boards built the same way.
- **To get Altium's output:** none, not reproduced: the cause on that board
  is not found.
- **Evidence:** captured in Altium 26.10.1.6.
- **Status:** recorded.

<a id="aod-037"></a>
### AOD-037: Drill guides: pad slots that save no length

- **Kind:** Altium bug fixed.
- **Outputs:** Gerber and SVG. The drill guides, `.GG1` to `.GG<n>`
  (drawing).
- **Altium writes:** a cross of the hole size over a pad whose slot saves a
  length of zero, though its NC drill and its drill drawing give that pad
  no hole: a slot needs a length above zero to have a hole.
- **Altium Monkey writes:** no hole for such a pad, so no cross. Its lands
  are drawn.
- **To get Altium's output:** none (deliberate, drawing layer): the guide
  marks only holes that are drilled.
- **Evidence:** captured in Altium 26.10.1.6. No BugCrunch or forum report
  found.
- **Status:** done.

<a id="aod-050"></a>
### AOD-050: Drill guides and drawings of counterhole pairs

- **Kind:** not reproduced.
- **Outputs:** Gerber and SVG. The drill guides and drill drawings
  (drawing).
- **Altium writes:** a drill guide and a drill drawing for each side's
  counterhole pair: on a two-layer board, `.GG2` and `.GD2` for the top
  counterholes and `.GG3` and `.GD3` for the bottom ones. Its Top Layer to
  Bottom Layer guide and drawing hold only the through holes.
- **Altium Monkey writes:** both sides' counterholes on the one Top Layer to
  Bottom Layer guide and drawing, each crossed and marked as a round hole of
  its diameter, and no film of the counterhole pairs. Its NC drill writes
  each side's counterholes in a file of their own, as Altium's does.
- **To get Altium's output:** none yet.
- **Evidence:** captured in Altium 26.10.1.6, on boards with counterholes
  from both sides.
- **Status:** recorded.

<a id="aod-051"></a>
### AOD-051: Drill drawings: symbols of holes the NC drill does not drill

- **Kind:** not reproduced.
- **Outputs:** Gerber and SVG. The drill drawings (drawing).
- **Altium writes:** no symbol for a hole its NC drill leaves out, a hole
  within another hole of its drill pair (AOD-038), and its symbol classes
  numbered over the holes it drills. On a board whose vias save no hole
  size, the drilled holes' classes take places as though those vias were a
  class of their own (likely; the board saves no symbol table).
- **Altium Monkey writes:** a symbol for every hole of the Fab view, the
  holes within others included, with its classes numbered over all of them;
  a via with no hole takes no class. Symbols and their places then differ.
- **To get Altium's output:** none yet: Altium's classification rule is not
  known.
- **Evidence:** captured in Altium 26.10.1.6, on boards with holes inside
  other holes and with vias that save no hole size.
- **Status:** recorded.

## Pick and Place and BOM

<a id="aod-070"></a>
### AOD-070: Pick and Place: the file line, rotations and some centres' last place

- **Kind:** not reproduced.
- **Outputs:** Pick and Place (Python `Fab.to_pnp`).
- **Altium writes:** on the header's second line, the full path of the file
  it writes; each rotation as the board saves it, to nine places
  (`247.499992371`); and each centre (less the board origin) to four places
  of a millimetre, which on a few parts is one in the last place from the
  centre of the box of the part's saved pad anchors (`17.6737` where that
  centre is 17.67375561 mm).
- **Altium Monkey writes:** the file's name on that line, because an output
  is made in memory before the folder it is written to is known; each
  rotation to 0.001 degree, because the Fab view states a rotation in
  millidegrees (`FabComponent.rotation`); and each centre rounded from the
  view's centre (`FabComponent.center`, whole nanometres, the centre of the
  box of the pad anchors), half away from zero. Of the centre cells, 6 of
  2,056 differ on the twelve boards below, 49 of 4,728 on a 2,364-part
  board and none of 398 on a 199-part one, each by 0.0001 mm; 6 rotations
  differ, each within 0.0005 degree. On each of five boards measured, one
  shift of a few nanometres of the anchors' box centre fits every centre
  Altium writes, so a centre near half of the last place rounds the other
  way. What moves Altium's centre is not known: rounding the exact centre,
  flooring it, rounding the board origin to Altium's unit and
  single-precision anchors each fail on other rows. A centre in mils
  (`units="mil"`) is written to 0.001 mil; Altium's Imperial Pick and Place
  file is not captured yet.
- **To get Altium's output:** none.
- **Evidence:** Altium 26.10.1.6's Pick Place CSVs of four synthetic
  boards (one a panel of embedded board arrays) and eight real-world boards,
  two of them under a variant, compared against `Fab.to_pnp`: every other
  cell is Altium's, characters outside
  Windows-1252 written by Windows' best fit as Altium writes them. Users
  ask Altium to leave the absolute path out of its file headers, Pick and
  Place's included ([forum thread 243977](https://forum.live.altium.com/#/posts/243977); [BugCrunch #5517](https://bugcrunch.live.altium.com/#/bug/5517)). Altium writes a
  rotation with the system's decimal separator whatever the Pick and Place
  Separator setting ([BugCrunch #15331](https://bugcrunch.live.altium.com/#/bug/15331)); Altium Monkey writes `.`, as the
  reference captures do. A rotation saved as 360 is written `360`, as
  Altium writes it (forum threads [65401](https://forum.live.altium.com/#/posts/65401) and [66396](https://forum.live.altium.com/#/posts/66396); 56 such rows on three
  more real-world boards' captures). No public forum or BugCrunch report of Pick and Place centre rounding was
  found.
- **Status:** recorded.

## ODB++

In each entry below, Altium's ODB++ output contradicts its own Gerber and
NC drill or breaks the Siemens ODB++Design v8.1 Update 4 specification. Altium
Monkey lowers ODB++ from the Fab view to follow the Gerber, NC drill and
specification.

<a id="aod-077"></a>
### AOD-077: ODB++: space-separated attributes in ROUT feature files

- **Kind:** Altium bug fixed.
- **Outputs:** ODB++. `rout` layers (manufacturing).
- **Altium writes:** space-separated attribute assignments on `rout` feature
  records (`;0=2 1=1`), which breaks the ODB++ specification's
  comma-separated attribute syntax and causes Genesis, Valor NPI and CAM350
  parsers to reject or misread the attributes.
- **Altium Monkey writes:** comma-separated attribute assignments (`;0=2,1=1`)
  on every `rout` feature record, matching the ODB++
  specification.
- **To get Altium's output:** none (Altium's syntax violates the
  specification).
- **Evidence:** captured in Altium 26.10.1.6 across all 22 `ROUT`-layer boards
  in a 533-board ODB++ reference corpus.
  [BugCrunch #23774](https://bugcrunch.live.altium.com/#/bug/23774).
- **Status:** done.

<a id="aod-078"></a>
### AOD-078: ODB++: panel STEP-REPEAT rotation truncated to integer degrees

- **Kind:** Altium bug fixed.
- **Outputs:** ODB++. `steps/<panel>/stephdr` `STEP-REPEAT` records
  (manufacturing).
- **Altium writes:** `STEP-REPEAT` `ANGLE` truncated to integer degrees (for
  example, a 37.5 degree embedded board array placement written as
  `ANGLE=323`), misaligning non-orthogonal panelized boards.
- **Altium Monkey writes:** exact floating-point clockwise `ANGLE` values,
  decomposing each rotated placement (`ANGLE != 0`) into single-instance
  `NX=1, NY=1` `STEP-REPEAT` records so array pitch axes cannot skew under
  rotation.
- **To get Altium's output:** none (Altium's integer truncation misplaces
  rotated child boards).
- **Evidence:** captured in Altium 26.10.1.6 across 15 `STEP-REPEAT` panel
  boards in the 533-board ODB++ reference corpus, including a 37.5 degree
  rotated panel array written with `ANGLE=323`.
  [BugCrunch #26375](https://bugcrunch.live.altium.com/#/bug/26375) and
  [BugCrunch #26348](https://bugcrunch.live.altium.com/#/bug/26348).
- **Status:** done.

<a id="aod-079"></a>
### AOD-079: ODB++: mirrored or flipped embedded board arrays

- **Kind:** Altium bug fixed.
- **Outputs:** ODB++. `steps/<panel>/stephdr` `STEP-REPEAT` records and
  `attrlist` (manufacturing).
- **Altium writes:** `MIRROR=NO` on mirrored embedded boards in a panel and
  marks the flip only via an undeclared `_board_flipped=1` custom attribute,
  which standard ODB++ CAM tools ignore.
- **Altium Monkey writes:** `FLIP=YES` with `MIRROR=NO` when the child board's
  layer buildup is provably symmetric in layer types, polarities and
  mechanical layer pairs; otherwise emits a dedicated flipped child step or
  flattens safely with a diagnostic.
- **To get Altium's output:** none (Altium's output fails to flip the
  panelized child board in compliant CAM viewers).
- **Evidence:** captured in Altium 26.10.1.6 on mirrored embedded board
  panels. [BugCrunch #28048](https://bugcrunch.live.altium.com/#/bug/28048) and
  [BugCrunch #14380](https://bugcrunch.live.altium.com/#/bug/14380).
- **Status:** done.

<a id="aod-080"></a>
### AOD-080: ODB++: metric UNITS=MM scaling errors

- **Kind:** Altium bug fixed.
- **Outputs:** ODB++. All unit-bearing files under `UNITS=MM` (manufacturing).
- **Altium writes:** under metric export, Altium fails to convert
  `STEP-REPEAT` coordinates consistently and corrupts pad and symbol scales
  across mixed unit domains. (Altium's default reference captures emit
  `UNITS=INCH` on all 533 valid boards.)
- **Altium Monkey writes:** every numeric field from exact integer nanometres
  through explicit per-field ODB++ unit-domain converters
  (`INCH_MM` for coordinates, `.layer_dielectric` and `.comp_height`;
  `MIL_MICRON` for standard symbols, drill `tools` and backdrill depths;
  `OZ_MICRON` for `.copper_weight`; `MIL_MM` for `tools` `THICKNESS`; literal
  `0.002` for `cadnet` SMD pads), producing 7-decimal `INCH` and 6-decimal
  `MM` outputs with zero scale drift.
- **To get Altium's output:** none (metric scale corruption breaks
  manufacturing geometry).
- **Evidence:** [BugCrunch #20828](https://bugcrunch.live.altium.com/#/bug/20828),
  [BugCrunch #14489](https://bugcrunch.live.altium.com/#/bug/14489) and
  [forum thread 251412](https://forum.live.altium.com/#/posts/251412);
  corroborated against the ODB++ unit-domain tables and all 533
  `UNITS=INCH` captures in Altium 26.10.1.6.
- **Status:** done.

<a id="aod-081"></a>
### AOD-081: ODB++: microscopic arcs quantizing into 360-degree circles

- **Kind:** Altium bug fixed.
- **Outputs:** ODB++. Copper, solder mask, paste, silkscreen, profile and
  document `features` (manufacturing and drawing).
- **Altium writes:** an `A` arc record whose quantized start and end
  coordinates coincide for a microscopic sweep; because ODB++ defines
  `start == end` on an `A` record as a full 360-degree circle, this turns a
  tiny arc into a full circle that can short copper. (The same underlying
  defect appears in Altium's IPC-2581; see AOD-018.)
- **Altium Monkey writes:** a sweep-aware post-quantization arc guard: tiny
  sweeps whose quantized endpoints coincide downgrade to an `L` chord (or
  dot); genuine full or near-360-degree arcs remain 360-degree `A` records
  (and split into at least three `OC` segments in `S` surfaces and `profile`);
  huge-radius flat arcs whose quantized centre violates arc equidistance
  downgrade cleanly to `L` chords.
- **To get Altium's output:** none (Altium's output creates unintended
  360-degree copper shorts).
- **Evidence:** captured in Altium 26.10.1.6 on tiny-sweep arcs (same board
  class as AOD-018).
  [BugCrunch #20152](https://bugcrunch.live.altium.com/#/bug/20152) and
  [forum thread 259877](https://forum.live.altium.com/#/posts/259877).
- **Status:** done.

<a id="aod-082"></a>
### AOD-082: ODB++: interior board cutouts omitted from profile and wrong rout cutter compensation

- **Kind:** Altium bug fixed.
- **Outputs:** ODB++. `steps/<step>/profile` and `rout` layers
  (manufacturing).
- **Altium writes:** omits interior board cutouts from `steps/<step>/profile`
  and walks cutout chains clockwise with `.comp=left` in `rout`, placing
  cutter compensation into the PCB material instead of inside the waste
  cutout.
- **Altium Monkey writes:** strictly interior cutouts as CCW `H` holes inside
  `steps/<step>/profile` (with edge-touching notches folded into the outer `I`
  contour) and lowers `rout` cutout paths from `FabView` `profile().cutouts`
  with cutter compensation inside the waste cutout (`CW` with `.comp=right` or
  `CCW` with `.comp=left`).
- **To get Altium's output:** none (Altium's `rout` compensation mills into
  the board).
- **Evidence:** captured in Altium 26.10.1.6 on boards with interior board
  cutouts and `ROUT` layers.
  [BugCrunch #18963](https://bugcrunch.live.altium.com/#/bug/18963).
- **Status:** done.

<a id="aod-083"></a>
### AOD-083: ODB++: self-intersecting surfaces, inverted TrueType boxes and coarse chorded arcs

- **Kind:** Altium bug fixed.
- **Outputs:** ODB++. Copper, keepout, silkscreen, profile and document
  `features` (manufacturing and drawing).
- **Altium writes:** self-intersecting copper and keepout `S` surfaces,
  inverted TrueType text knockout boxes, and coarsely chorded polygon
  approximations for curved profile and region arcs.
- **Altium Monkey writes:** simple, non-self-crossing `S` surfaces with CW
  islands and CCW holes derived from the `FabView` `geometry="plotted"`
  boundary, and exact `OC` arc segments (with full circles split into at least
  three `OC` segments per the ODB++ specification).
- **To get Altium's output:** none (self-intersecting surfaces violate ODB++
  surface rules).
- **Evidence:** captured in Altium 26.10.1.6 on boards with curved outlines,
  custom regions and inverted TrueType text.
  [BugCrunch #14477](https://bugcrunch.live.altium.com/#/bug/14477),
  [BugCrunch #16840](https://bugcrunch.live.altium.com/#/bug/16840),
  [BugCrunch #24069](https://bugcrunch.live.altium.com/#/bug/24069),
  [BugCrunch #17687](https://bugcrunch.live.altium.com/#/bug/17687) and
  [forum thread 264404](https://forum.live.altium.com/#/posts/264404).
- **Status:** done.

<a id="aod-084"></a>
### AOD-084: ODB++: bottom component mirror flag, shared packages and TOP pin rotation

- **Kind:** Altium bug fixed.
- **Outputs:** ODB++. `comp_+_top`, `comp_+_bot` and `eda/data` `PKG` records
  (manufacturing and assembly).
- **Altium writes:** shares a single un-mirrored (top-view) `PKG` definition
  in `eda/data` across top and bottom placements, yet writes `mirror=N` on
  100% of bottom `CMP` records (7,662 of 7,662 components across all 92
  `comp_+_bot` boards in the 533-board corpus; zero `M` flags) and 100% of
  bottom `TOP` records (21,793 of 21,793 toeprint records; zero `M` flags),
  even though the emitted `TOP` coordinates follow the X-mirrored transform
  `M_x * R_cw(rot)` (equivalently `R_ccw(rot) * M_x`, verified to under
  1e-14 in on rotated asymmetric bottom parts, while `R_cw(rot) * M_x` fails).
  Altium also writes each pad's absolute board rotation into `TOP` `rot`
  rather than the component's `CMP` `rot` (for example, a 0-degree component
  whose pads are rotated 270 degrees has `TOP rot=270`, and a 90-degree
  component can emit `TOP rot=180` or mixed pad rotations).
- **Altium Monkey writes:** `mirror=M` on bottom-side `CMP` and `TOP` records
  in `comp_+_bot` (with `mirror=N` on `comp_+_top`) against the shared
  top-view `PKG` definition in `eda/data`, while locking every `TOP (x, y)`
  center to its exact board copper pad center — avoiding Altium's
  contradictory un-mirrored `PKG` plus `mirror=N` combination.
- **To get Altium's output:** none (Altium's `mirror=N` contradicts its own
  un-mirrored `PKG` and mirrored `TOP` coordinates).
- **Evidence:** captured in Altium 26.10.1.6 across all 92 boards with
  `comp_+_bot` in the 533-board ODB++ reference corpus (7,662 bottom
  `CMP` records and 21,793 bottom `TOP` records, all with `mirror=N` and `TOP`
  coordinates matching `M_x * R_cw(rot)` against shared un-mirrored `PKG`
  definitions), triangulated against the ODB++ specification
  (pp. 112-114, 152-153) and KiCad 10.0.8 ODB++ exports (which emit separate
  pre-mirrored bottom `PKG` records with `mirror=M` and `R_cw(rot)`).
  [BugCrunch #27857](https://bugcrunch.live.altium.com/#/bug/27857).
- **Status:** done.

<a id="aod-085"></a>
### AOD-085: ODB++: backdrill, microvia and counterhole layer metadata

- **Kind:** Altium bug fixed.
- **Outputs:** ODB++. `matrix/matrix`, drill `attrlist`, `tools` and
  `features` (manufacturing).
- **Altium writes:** backdrill layers with a zero-length span
  (`START_NAME=END_NAME=TOP_LAYER`) and missing stop-layer, stub-length and
  direction attributes; microvia drill layers with non-standard
  `ADD_TYPE=MICRO_VIA`; and counterhole drill layers mislabeled with
  `.drill=via`.
- **Altium Monkey writes:** real non-zero backdrill spans
  (`START_NAME != END_NAME`) with `ADD_TYPE=BACKDRILL`,
  `.drill_layer_direction`, `.backdrill_max_depth` and
  `.backdrill_max_stub_drill`; spec-compliant laser/microvia typing
  (`.via_type=Laser`, `tools TYPE2=LASER`); and counterhole layers with
  `ADD_TYPE=DUAL_DIAMETER` and accurate `.drill` classification.
- **To get Altium's output:** none (Altium's drill metadata omits required
  backdrill stop and stub facts and uses non-standard subtypes).
- **Evidence:** captured in Altium 26.10.1.6 across 10 backdrill boards, 5
  counterhole boards, 4 microvia boards and 24 blind/buried-via boards in the
  533-board ODB++ reference corpus.
  [BugCrunch #20902](https://bugcrunch.live.altium.com/#/bug/20902).
- **Status:** done.

<a id="aod-086"></a>
### AOD-086: ODB++: dropped inner layers, 32-layer cap, missing coverlays and corrupt zones layer IDs

- **Kind:** Altium bug fixed.
- **Outputs:** ODB++. `matrix/matrix`, copper, dielectric and coverlay layers
  and `steps/<step>/zones` (manufacturing).
- **Altium writes:** drops empty inner copper and dielectric layers, drops
  copper layers past Mid-Layer 30 (the corpus maximum observed in Altium's
  ODB++ output is 32 copper layers; see also AOD-031 for IPC-2581), omits
  coverlay layers from the matrix, and writes inconsistent `zones` `LYR` layer
  identifiers on rigid-flex substacks.
- **Altium Monkey writes:** every physical stackup layer without a 32-layer
  cap (when `unconnected_inner_lands="draw"`), coverlay layers using
  `TYPE=SOLDER_MASK` with `ADD_TYPE=COVERLAY`, and `steps/<step>/zones` `LYR`
  lists referencing the exact `ID=<uid>` values declared in `matrix/matrix`.
- **To get Altium's output:** none (dropping physical stackup layers and
  corrupting zone IDs misrepresents the board stackup).
- **Evidence:** captured in Altium 26.10.1.6 across the 533-board ODB++
  reference corpus, including 24 rigid-flex and cavity `zones` boards and a
  32-copper-layer board.
  [BugCrunch #21141](https://bugcrunch.live.altium.com/#/bug/21141) and
  [BugCrunch #26412](https://bugcrunch.live.altium.com/#/bug/26412).
- **Status:** done.

<a id="aod-087"></a>
### AOD-087: ODB++: omitted eda/data on componentless boards, illegal net characters and dropped inner net-ties

- **Kind:** Altium bug fixed.
- **Outputs:** ODB++. `steps/<step>/eda/data` and `steps/<step>/eda/shortf`
  (manufacturing and netlist).
- **Altium writes:** omits `eda/data` completely on boards that have copper
  and nets but no components (only 262 of 533 corpus boards contain
  `eda/data`), emits unescaped spaces and semicolons in net names that break
  ODB++ tokenization, and drops inner-layer net-tie shorts.
- **Altium Monkey writes:** `eda/data` whenever any net or feature exists on
  the board, sanitizes net and entity names to the ODB++ allowed
  character set, and records net-tie bridges in `eda/shortf`
  (`SRTF <net_uids>` with bridging `FID` references).
- **To get Altium's output:** none (omitting `eda/data` or emitting illegal
  token delimiters breaks netlist import).
- **Evidence:** captured in Altium 26.10.1.6 across the 533-board ODB++
  reference corpus (262 boards with `eda/data`, 271 componentless boards
  without it).
  [BugCrunch #23479](https://bugcrunch.live.altium.com/#/bug/23479),
  [BugCrunch #21317](https://bugcrunch.live.altium.com/#/bug/21317),
  [BugCrunch #25583](https://bugcrunch.live.altium.com/#/bug/25583),
  [BugCrunch #28192](https://bugcrunch.live.altium.com/#/bug/28192) and
  [forum thread 266021](https://forum.live.altium.com/#/posts/266021).
- **Status:** done.

<a id="aod-088"></a>
### AOD-088: ODB++: undeclared user attributes, duplicate attributes, layer-name collisions and missing matrix/symbol metadata

- **Kind:** Altium bug fixed.
- **Outputs:** ODB++. `misc/userattr`, `matrix/matrix`, `layers/*/attrlist`
  and `symbols/*/attrlist` (manufacturing).
- **Altium writes:** undeclared custom attributes (such as `_board_material`),
  duplicate attribute lines (such as repeated `.drc_trace_keepout_lyr`),
  colliding layer names, `.layer_dielectric` copied from an adjacent
  dielectric onto copper layers and `.layer_hdi_type` on mismatched layers,
  and omits `symbols/*/attrlist` and `matrix/matrix` `FORM` fields.
- **Altium Monkey writes:** declarations in `misc/userattr` for every custom
  user attribute, deduplicated layer `attrlist` files with attributes placed
  only on their applicable layer types, `symbols/<name>/attrlist` for every
  custom symbol, explicit `TYPE`, `ADD_TYPE` and `FORM` fields in
  `matrix/matrix`, and deterministic collision-free layer names.
- **To get Altium's output:** none (Altium's metadata omissions and collisions
  violate the ODB++ specification).
- **Evidence:** captured in Altium 26.10.1.6 across the 533-board ODB++
  reference corpus, including 30 boards with custom `symbols/` directories and
  multi-layer stackup `attrlist` files.
- **Status:** done.

<a id="aod-089"></a>
### AOD-089: ODB++: deep unpacked paths hitting Windows MAX_PATH and case-collision hazards

- **Kind:** deliberate divergence.
- **Outputs:** ODB++. Archive container and entity directory names.
- **Altium writes:** long unpacked folder trees with mixed-case or verbose
  entity names that can exceed the Windows `MAX_PATH` limit when extracted.
- **Altium Monkey writes:** a deterministic POSIX `ustar` `.tgz` archive by
  default (`archive="tgz"`, with `archive="zip"` and `archive="directory"`
  opt-ins), compact lowercase ASCII entity names of at most 64 characters
  (`[a-z0-9_.+-]`), and validates every relative path segment in directory mode
  against traversal, Windows reserved device names and NTFS case-insensitive
  collisions.
- **To get Altium's output:** select `archive="directory"` for an unpacked
  directory tree; entity-name length and safety guards remain active.
- **Evidence:** [BugCrunch #22918](https://bugcrunch.live.altium.com/#/bug/22918)
  and ODB++ entity naming rules.
- **Status:** done.

<a id="aod-090"></a>
### AOD-090: ODB++: counterclockwise island contours in rigid-flex zones files

- **Kind:** Altium bug fixed.
- **Outputs:** ODB++. `steps/<step>/zones` (manufacturing).
- **Altium writes:** counterclockwise (`CCW`) `I` island contours inside
  `steps/<step>/zones`, violating the ODB++ surface polygon
  winding rule (pp. 39, 144) that requires clockwise islands and
  counterclockwise holes.
- **Altium Monkey writes:** strictly clockwise (`CW`) `I` islands and
  counterclockwise (`CCW`) `H` holes in `steps/<step>/zones` (matching the
  winding rules used in `profile` and `S` surface features).
- **To get Altium's output:** none (counterclockwise islands violate the
  ODB++ specification).
- **Evidence:** captured in Altium 26.10.1.6 across the 24 rigid-flex and
  cavity boards with `steps/<step>/zones` files in the 533-board ODB++
  reference corpus.
- **Status:** done.

<a id="aod-091"></a>
### AOD-091: Legacy `PolygonConnect` rules omitting `AIRGAPWIDTH`

- **Kind:** deliberate divergence (legacy-board fidelity).
- **Outputs:** Semantic polygon repour (`repour_board` / `fab` repour).
- **Altium writes:** Altium 26.10.1.6 defaults an absent `AIRGAPWIDTH` key
  in a `PolygonConnect` rule to 10 mil when repouring. Earlier releases
  (before `AIRGAPWIDTH` was saved in `PolygonConnect`) used the board's
  polygon `Clearance` rule for the thermal relief air gap, and saved
  legacy `.PcbDoc` copper reflects that clearance.
- **Altium Monkey writes:** When a winning `PolygonConnect` rule selects
  `Relief` and explicitly stores an `AIRGAPWIDTH` (or per-object
  `THPAD.AIRGAPWIDTH` / `SMDPAD.AIRGAPWIDTH` / `VIA.AIRGAPWIDTH`), Altium
  Monkey uses that exact value directly without consulting `Clearance`.
  When a legacy `PolygonConnect` rule omits `AIRGAPWIDTH` altogether, Altium
  Monkey resolves the thermal relief air gap from the dominant polygon
  `Clearance` rule (falling back to 10 mil only when no `Clearance` rule
  applies), matching the saved legacy pour copper.
- **To get Altium 26's output:** set an explicit `AIRGAPWIDTH=10mil` on the
  `PolygonConnect` rule.
- **Evidence:** Verified across saved legacy boards and Altium 26.10.1.6
  rule-loading behavior.
- **Status:** done.

<a id="aod-092"></a>
### AOD-092: True layer-to-layer Z-axis via delay (`--via-mode true-z`)

- **Kind:** deliberate divergence (opt-in physics).
- **Outputs:** 3D Z-stack timing (`altium_monkey.timing`, `acr timing` / `x3 timing`)
  and `Length` / `MatchedLengths` PCB DRC (`altium_monkey.drc`, `acr drc` / `x3 drc`).
- **Altium writes:** When a via's `PropagationDelay` is unset (`0`), Altium
  Designer's **delay-unit** tuning (`USEDELAYUNITS=TRUE`) contributes **`0.0 ps`**
  for that via (it does not synthesize Z-axis propagation delay from the layer
  stackup), whereas its **length-unit** tuning (`USEDELAYUNITS=FALSE`) counts
  the connected-layer Z span (`|Zmid(max_connected) - Zmid(min_connected)|`)
  when copper connects on two or more layers, falls back to the full drill
  barrel span (`StartLayer` through `EndLayer`) when only one layer connects,
  and contributes `0` for unconnected, backdrill, or stitching vias. In
  delay-unit DRC without manual per-via `PropagationDelay` annotation, inner-
  vs. outer-layer Z-axis via flight time is omitted completely and can mask
  intra-pair Z-axis skew between legs transitioning different layer spans.
  Altium's pin-pair delay calculator also assigns `0.0 ps` (while still
  counting Euclidean distance in length mode) to direct pad-to-via and
  via-to-via transition links.
- **Altium Monkey writes:** Under `--via-mode true-z` (`ViaTimingMode.TRUE_Z` /
  `ViaTimingMode::TrueZ`, the default for `timing`), Altium Monkey integrates
  vertical travel strictly between the entry and exit copper mid-planes across
  every intervening dielectric ply using per-ply slowness integration
  (`sum(dz_k * sqrt(er_k)) / c_0`, assigning uncovered copper-antipad thickness
  the local slowness average), matching Allegro-style Z-axis via timing
  even when `Via.PropagationDelay == 0` (and retaining physical transition-link
  delay on direct pad-to-via and via-to-via hops), and reports any unused
  plated barrel outside `[min_connected_z, max_connected_z]` as a resonant
  quarter-wave stub (`f_qtr`). Passing `--back-annotate-vias -o <out.PcbDoc>`
  writes each routed signal via's computed true-Z delay back into `Vias6`
  `PropagationDelay` so Altium Designer's own delay-unit DRC and length tuning
  see the exact layer-to-layer via flight time.
- **To get Altium's output:** Use `--via-mode altium` (`ViaTimingMode.ALTIUM` /
  `ViaTimingMode::Altium`), which is the default for `drc` (`Length` and
  `MatchedLengths`) so delay-unit and length-unit DRC match Altium Designer out
  of the box, or use `--via-mode compare` in `timing` to view both side by side.
- **Evidence:** Verified against Altium Designer 26.12.2.8 `Length` and
  `MatchedLengths` Batch DRC (`USEDELAYUNITS=TRUE` and `USEDELAYUNITS=FALSE`)
  and multi-layer xSignal timing captures. For full mathematical derivations,
  proportional back-annotation scaling details, and primary references, see the
  [3D Z-Stack Timing & Via-Stub Deep Dive](zstack_timing.md).
- **Status:** done.

## Intended Behavior Matches

These behaviors intentionally match Altium Designer and are documented here
because they are easy to mistake for bugs or divergences.

- **`+` in PCB text is never an operator.** Altium
  26.10.1.6 draws `'Holes ' + .Hole_Count` as `'Holes ' + 14`, and Altium
  Monkey draws it the same way. Earlier Altium Monkey releases joined `+`
  expressions. See "Special strings in text" in [PcbDoc](pcbdoc.md).
- **IPC-2581 contours of overlapping glyphs, knockouts and 2D barcode
  modules.** Altium's IPC-2581 writes the overlapping glyphs of one Text as
  one contour and merges a 2D barcode's dark modules; Altium Monkey writes
  each glyph's and each module's own contour. The ink is the
  same.
- **Modern Altium polygon repour engine and pad-hole clearances.** Under
  default settings in Altium 26.12.2.8, polygon repour uses the CPU
  solid/hatched engine (the optional GPU and true-arc pour modes are off by
  default). For Multi-Layer through-hole pads, drill holes clear strictly by
  the `Hole`-to-`Poly` clearance matrix entry (including explicit `0`
  overrides and inner layers where pad copper is removed or eclipsed by the
  drill hole), whereas foreign vias retain `max(Hole-Poly, Via-Poly)`.
  Altium Monkey's semantic repour follows the same rules.

<a id="aod-033"></a>
### AOD-033: TrueType text draws the installed font before the board's copy

- **Kind:** Altium bug matched.
- **Outputs:** Gerber, IPC-2581, ODB++ and SVG. Every layer with TrueType text or a
  barcode caption, copper included (manufacturing and drawing).
- **Altium writes:** a TrueType text in the font installed on the machine
  that makes the output, whenever an installed TrueType face of the text's
  family has the full name the board saves for its embedded font: Altium
  then does not register the board's copy. Where the installed font is
  another version than the copy, or another face under the same name, the
  output follows the installed font and differs from machine to machine.
  The board's copy is drawn only where no installed face has its name.
  Altium resolves the fonts when it writes the outputs, so Altium's own
  Gerbers of an older board, written on a newer machine, change the same
  way.
- **Altium Monkey writes:** the same. It registers the board's embedded
  fonts as Altium does, against the installed fonts it judges: the standard
  Windows fonts on every platform, plus this machine's installed fonts on
  Windows and the font files and folders the caller names
  ([Fonts](fonts.md)). Earlier
  Altium Monkey releases drew the board's embedded copy first; boards whose
  embedded font names differ from the installed ones then differed from
  Altium's output. Where this machine has no file of the installed font,
  Altium Monkey draws a stand-in or the board's copy (AOD-049). An opt-in
  policy, not Altium's, draws the board's embedded fonts first, for output
  that depends only on the board: Python
  `board.fab(fonts={"policy": "embedded_first"})`, Rust
  `FabContext::default().with_fonts(...)` (`FabFontOptions::policy`),
  Altium Cruncher `--embedded-fonts-first`.
- **To get Altium's output:** this is Altium's output, on a machine with the
  same fonts installed.
- **Evidence:** captured in Altium 26.10.1.6: a board embedding another face
  under an installed face's full name draws the installed face. A replay of
  Windows' font registration shows the board's face would be drawn if it
  were registered.
- **Status:** done.

<a id="aod-048"></a>
### AOD-048: TrueType fonts Altium replaces with its default font

- **Kind:** Altium bug matched.
- **Outputs:** Gerber, IPC-2581, ODB++ and SVG. Every layer with TrueType text or
  a barcode caption (manufacturing and drawing).
- **Altium writes:** Arial, its PCB preferences' default substitution font,
  in the text's style, in place of a TrueType font its font check does not
  find, with a Warning dialog when the document opens ("True Type Font
  [Tahoma Italic] was not found amongst the system fonts && wasn't embedded
  when this document was created. The font will be replaced with the Font
  [Arial] defined in the PCB System Preferences dialog."). The check finds a
  font in the board's embedded fonts by its own rules, or in the installed
  fonts when a TrueType face of the family has the text's bold and italic
  or the family has one face. So Altium replaces fonts Windows could draw:
  an installed family without the style (Tahoma italic, Franklin Gothic
  Medium bold), an installed CFF (OpenType PostScript) font the board does
  not embed, and a family the board embeds only in another style's record
  (Myriad Pro italic with only Myriad Pro Bold embedded, without a dialog).
  What is installed is the machine's that makes the output.
- **Altium Monkey writes:** the same, with the warning `font_replaced`, once
  per font and style in the board's font report, naming the font and style,
  the reason, the font drawn and what to do. The installed fonts it judges
  are the standard Windows fonts on every platform, plus this machine's
  installed fonts on Windows and the font files and folders the caller names
  ([Fonts](fonts.md)). A font the designer had installed and these lack is
  replaced, as Altium replaces it on a machine without it.
- **To get Altium's output:** this is Altium's output, on a machine with the
  same fonts installed.
- **Evidence:** captured in Altium 26.10.1.6: a synthetic board with
  Tahoma and Franklin Gothic Medium in all four styles, an installed CFF
  font not embedded, and Myriad Pro italic with only its Bold face embedded
  raised the dialog for each replaced font (none for Myriad Pro), and
  Altium's Gerber drew each such text in Arial in its style; Altium
  Monkey's ink of every text lies within 10 um of it. [Forum thread 233361](https://forum.live.altium.com/#/posts/233361)
  (AD 19.0.14): a
  bold "Franklin Gothic Book" text replaced with Arial though the family is
  installed; see also [BugCrunch #23278](https://bugcrunch.live.altium.com/#/bug/23278) (AD 24.4) and [forum thread 217442](https://forum.live.altium.com/#/posts/217442).
- **Status:** done.
