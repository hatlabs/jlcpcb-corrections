# Test fixtures

| File | Origin | Licence |
| --- | --- | --- |
| `kikit_bottom_sheet.kicad_sch` | [yaqwsx/KiKit](https://github.com/yaqwsx/KiKit) at `69bdc632bce90e0a269486ad542ae54cef8de1e2`, `test/resources/assembly_project_1_KiCAD7/bottom_sheet.kicad_sch`, unchanged. A KiCad 7 sheet with one resistor whose symbol carries an `LCSC` field and two instance paths (R3 and R4). | MIT, Copyright (c) 2020 Jan Mrázek |
| `reader/` | Written for this project and saved by KiCad 10.0.8, so the files are in KiCad's own format: the schematics through `kicad-cli sch upgrade`, the board through pcbnew. The board's footprints come from KiCad's standard library with every graphic except the courtyard and the 3D model removed afterwards; Q2, J2 and R11 were flipped to the bottom by pcbnew. See the table below for what each part exercises. | MIT, as this project; the board's footprint data comes from the [KiCad footprint library](https://gitlab.com/kicad/libraries/kicad-footprints), CC-BY-SA 4.0 with its exception for designs that use the library |

## `reader/` parts

The project is named `project`. `channel.kicad_sch` is instantiated twice from the root, as sheets "Channel A" and "Channel B".

| Reference | Schematic | Board | Exercises |
| --- | --- | --- | --- |
| R1 | `LCSC` C25804, `JLCPCB_CORRECTION` `0.5;-0.25;90` | top | a correction is read |
| R2 | `JLCPCB_CORRECTION` present and empty | top | empty field means no correction |
| R3 | no `JLCPCB_CORRECTION`; `LCSC` C25804 | top, footprint `LCSC` C99999 | missing field means no correction; the LCSC number comes from the schematic |
| R4 | no `LCSC` | top | part without an LCSC number |
| R5 | `LCSC` empty, `LCSC_ALT` C4190 | top | the first non-empty LCSC field wins |
| R6 | `in_bom no` | top | excluded from BOM |
| R7 | `on_board no` | none | excluded from board |
| R8 | `dnp yes` | top, `dnp` | do not populate |
| R9 | `JLCPCB_IGNORE` `yes` | top | ignored |
| R12 | `JLCPCB_IGNORE` empty | top | an empty ignore field does not exclude |
| R13 | | top, `exclude_from_pos_files` | footprint excluded from position files |
| R14 | | none | schematic reference with no footprint |
| R10, R11 | one symbol in `channel.kicad_sch`, `JLCPCB_CORRECTION` `1;2;180`; a third instance path belongs to another project (R100) | R10 top, R11 bottom | one symbol node, two references |
| U1 | LM358 units 1 and 2, each its own symbol node with the same fields | top | only unit 1 is a part |
| Q1, Q2 | SOT-23 transistor, pin functions B, E, C | Q1 top, Q2 bottom, both at 90 degrees | bottom pads in the footprint frame |
| J1, J2 | 1x03 pin header, courtyard not symmetric about the origin | J1 top, J2 bottom | bottom courtyard in the footprint frame |
| `#PWR01`-`#PWR03`, `#FLG01` | power and flag symbols | none | excluded |
| R99 | none | top | footprint with no schematic reference |
| TP1 | none | `board_only` | not reported as missing from the schematic |
| H1 | none | `exclude_from_pos_files` | not reported as missing from the schematic |
| FID1 | none | `board_only exclude_from_pos_files` | not reported as missing from the schematic |
