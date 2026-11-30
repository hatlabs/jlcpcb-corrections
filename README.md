# jlcpcb-corrections

JLCPCB places each part by the EasyEDA footprint of its LCSC number, not by the KiCad footprint, so many parts need a `JLCPCB_CORRECTION` field (`X;Y;Rotation`) for KiKit to write a CPL that JLCPCB places correctly. `jlcpcb-corrections` works those values out instead of leaving them to be found by hand in JLCPCB's placement viewer. It reads a KiCad project the way KiKit does, runs each part through [jlcfootprint](https://github.com/Bouni/kicad-jlcpcb-tools/tree/main/jlcfootprint), which aligns the KiCad pads onto JLCPCB's pads and grades the fit, and turns each verdict into the correction KiKit applies. It reports the values, and can write them into the schematic's symbol fields.

## Installation

From a checkout of this repository:

```bash
uv tool install .
```

`./run install` does the same, reinstalling over an earlier version.

## Usage

```bash
jlcpcb-corrections my-board.kicad_pcb > corrections.tsv
```

The board's root schematic is read from the same name with `.kicad_sch`; `--schematic PATH` names another. The same parts are checked that KiKit's `kikit fab jlcpcb` puts in its BOM and CPL: placed parts with an LCSC number.

stdout carries only a TSV table, one row per checked part in natural reference order (R2 before R10):

| Column | Content |
| --- | --- |
| `Reference` | The part's reference |
| `JLCPCB_CORRECTION` | The value the field gets: the proposed correction for a green or yellow part, otherwise its current value, kept. Empty means no correction. The header carries the name given with `--corrections`. |
| `Status` | jlcfootprint's `green`, `yellow`, `red` or `unknown`, or `conflict` when parts sharing one symbol get different values |
| `Fit` | jlcfootprint's pad-fit grade, such as `fits`, `fits_larger_pads` or `count` |
| `Notes` | jlcfootprint's notes; a kept value starts with the reason, such as `kept: red` or `kept: conflict with R12` |

Progress, a summary (parts by status, how many values would change, conflicts) and the parts that are not checked go to stderr.

EasyEDA's data for each LCSC number is fetched once, about one request a second, and kept in a cache file shared by every project, by default `jlcpcb-corrections/jlcfootprint-cache.db` under `$XDG_CACHE_HOME` or `~/.cache`. A first run on a board with a hundred distinct parts takes a few minutes; later runs read the cache.

| Option | Effect |
| --- | --- |
| `--schematic PATH` | Root schematic, if not the board's name with `.kicad_sch` |
| `--field NAME` | Symbol field holding the LCSC number (default `LCSC`); repeat it to try several, the first non-empty one wins, as in KiKit |
| `--corrections NAME` | Symbol field holding the correction (default `JLCPCB_CORRECTION`) |
| `--cache PATH` | Cache file to use instead of the default |
| `--offline` | Use the cache only; parts it lacks are `unknown` |

The exit status is 0 when the run completes, whatever the verdicts; 1 when a file is missing or cannot be read, a reference is placed more than once, or fetching from EasyEDA stopped after repeated failures (the rows are still printed); 2 for a usage error.

## KiKit version

The X/Y values for bottom-side parts are correct only with a KiKit version that applies `JLCPCB_CORRECTION` in the same frame on both board sides, so that one value per LCSC part holds on the top and on the bottom. That fix to KiKit is in progress. With a KiKit release that lacks it, bottom-side parts whose correction has a non-zero X or Y can be placed off; only the X/Y part is affected, not the rotation.

## Development

```bash
uv sync --extra dev
./run test          # the test suite
./run test:py39     # the test suite under Python 3.9
./run typecheck     # pyright in strict mode over src and tests
./run help          # all commands
```

## Vendored components

Two MIT-licensed components are vendored under `src/jlcpcb_corrections/_vendor/`: the `jlcfootprint` package from kicad-jlcpcb-tools and KiKit's S-expression module. [`_vendor/README.md`](src/jlcpcb_corrections/_vendor/README.md) names the source commit of each and how to update it.

## Licence

MIT. See [LICENSE](LICENSE).
