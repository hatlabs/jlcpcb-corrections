# Acceptance: HALSPA, 2026-11-30

The check: after `jlcpcb-corrections --write`, the CPL that KiKit writes makes JLCPCB place every resolved part on its KiCad pads.

## Setup

- Board: HALSPA-hardware, copied without `.git` and without KiCad's `~*.lck` lock files. 631 placed parts with an LCSC number.
- KiKit 1.8.1+11.g70a142a: the bottom-side frame fix (`c94eb57`, "Fix JLCPCB XY correction for bottom footprints") on top of upstream master.
- `jlcpcb-corrections` at `61a52ec`, run `--offline` from a cache filled by an earlier live run.
- Fabrication files from the board's own `prepare_assembly.sh`: a 1×1 panel with rails, then `kikit fab jlcpcb --no-drc --assembly --no-autoname --schematic`.

## Procedure

1. Baseline: in one copy, run `prepare_assembly.sh` with the schematic's existing values.
2. In a second copy, run `jlcpcb-corrections HALSPA.kicad_pcb --offline --write`, then run it again.
3. Run `prepare_assembly.sh` in the second copy.
4. For both CPLs, run the residual check: a script, independent of jlcfootprint, that places JLC's EasyEDA footprint at each CPL row the way JLC's viewer does (top: `cpl + R(ρ)·F`; bottom: `cpl + R(180 − ρ)·My·F`). For each part it finds the extra turn (0, 90, 180 or 270) and the shift that best put JLC's pads on the KiCad pads of the same number. A part is `ok` when the turn is 0 and the shift is under 0.1 mm. It covers the 532 parts whose footprints JLC's viewer had requested when the fixtures were recorded.

## Result

The write changed 104 values: 30 fields changed and 31 added, in 57 symbol groups across 22 files. The second run changed nothing and printed the same TSV.

| Residual check | ok | flagged |
| --- | --- | --- |
| Baseline (existing values, fixed KiKit) | 413 | 119 |
| After the write | 487 | 45 |

74 parts went from flagged to `ok` and none the other way. Every green part in the check is `ok`; no red or yellow part became `ok`. These went from flagged to `ok`:

- connectors with origin at pin 1, on both sides, with one value per part: J115 (top) and J119 (bottom) `1.27;11.43;270`, J113 (bottom) and J117 (top) `1.22;13.97;270`, J22/J27/J51 `1.27;3.81;270`, J36/J40/J44/J45 `1.27;10.16;270`, J46 `1.27;5.08;270`, J54/J57/J59 `0;24.13;270`, J55/J56 `0;2.54;270`, J121 `1.27;1.27;270`;
- rotations only: 36 C22466373 diodes `0;0;180`, U14/U15 `0;0;180`, U16/U17/Q1/U40/U42/U43 `0;0;270`, the C118944 potentiometers `0;0;90`;
- shifted origins: D22 (top) and D23 (bottom) `0.055;0;180`, U39 `0.055;0;180`, U38 `-0.315;0;270`.

The 45 still flagged:

- 37 USON-10 (C22390021), red (`numbering`): the KiCad footprint numbers its flow-through pads 1–5 on both sides, so the tool leaves the field alone. The residual check matches pad numbers and finds a turn of 270, which agrees with JLC's viewer; these need `0;0;270` set by hand.
- 8 red LEDs (C2286), yellow: jlcfootprint aligns them by JLC's polarity mark and proposes no correction, noting that JLC's pin-1 marker sits on the other terminal. The residual check matches pad numbers, so it reports 180. See the viewer check.

Red parts outside the residual check that carry values set by hand for the old KiKit behaviour: J42 (`1.27;-2.54;270`) and J60 (`1.27;-24.13;270`), both on the bottom. The tool keeps them, and with the fixed KiKit their Y sign is wrong.

## Viewer check

The after-write panel (gerbers, BOM and CPL from step 3) was uploaded to JLCPCB as a Standard PCBA, both sides, and inspected in the Component Placements step without editing any part or adding it to the cart. JLC's BOM step left some parts unselected, and they were set to "Do not place". J42, J60 and the C492422 headers (J1, J18…) are not in the placement list and could not be checked.

- J115 (top) and J119 (bottom), both C7430406 with `1.27;11.43;270`: the 2×10 model sits on its silkscreen outline with every pin on a pad, on both sides. Before the write, J115 was displaced 22.86 mm along the header in the same viewer.
- D23 (bottom), C32677 with `0.055;0;180`: all three leads on their pads, JLC's pin-1 mark on KiCad's pad 1. Before the write, it was turned 180°.
- The C2286 red LEDs were not inspected at a zoom that shows their polarity mark, so the yellow verdict (no correction) is unconfirmed.
