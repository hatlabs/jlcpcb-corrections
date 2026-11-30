# jlcpcb-corrections

JLCPCB places each part by the EasyEDA footprint of its LCSC number, not by the KiCad footprint, so many parts need a `JLCPCB_CORRECTION` field (`X;Y;Rotation`) for KiKit to write a CPL that JLCPCB places correctly. `jlcpcb-corrections` works those values out instead of leaving them to be found by hand in JLCPCB's placement viewer. It reads a KiCad project the way KiKit does, runs each part through [jlcfootprint](https://github.com/Bouni/kicad-jlcpcb-tools/tree/main/jlcfootprint), which aligns the KiCad pads onto JLCPCB's pads and grades the fit, and turns each verdict into the correction KiKit applies. It reports the values, and can write them into the schematic's symbol fields.

## Installation

```bash
uv tool install git+https://github.com/hatlabs/jlcpcb-corrections
```

From a checkout, `./run install` installs the working tree, reinstalling over an earlier version.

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

EasyEDA's data for each LCSC number is fetched once, about one request a second, and kept in a cache file shared by every project, by default `jlcpcb-corrections/jlcfootprint-cache.db` under `$XDG_CACHE_HOME` or `~/.cache`. A first run on a board with a hundred distinct parts takes a few minutes; later runs read the cache. A part's cached data is not fetched again by itself, so after JLC revises a footprint run once with `--refresh`.

| Option | Effect |
| --- | --- |
| `--schematic PATH` | Root schematic, if not the board's name with `.kicad_sch` |
| `--field NAME` | Symbol field holding the LCSC number (default `LCSC`); give several as a comma-separated list, as in KiKit's `--field LCSC_SUB,LCSC`, or by repeating the option, to try them in order; the first non-empty one wins |
| `--corrections NAME` | Symbol field holding the correction (default `JLCPCB_CORRECTION`); a single name, not a comma-separated list as KiKit accepts, since it is the field written |
| `--cache PATH` | Cache file to use instead of the default |
| `--offline` | Use the cache only; parts it lacks are `unknown` |
| `--refresh` | Empty the whole cache file before fetching, so this run fetches every part again; every other project sharing the cache fetches its parts again on its next run too. Not with `--offline` |
| `--write` | Set the correction fields in the `.kicad_sch` files to the values printed (see below) |
| `--images DIR` | Write review images into `DIR` for the footprint and part pairs that need a look (see below) |
| `--images-all` | With `--images`, draw every pair |

The exit status is 0 when the run completes, whatever the verdicts; 1 when a file is missing or cannot be read, a reference is placed more than once, an EasyEDA request failed or fetching from EasyEDA stopped after repeated failures (the rows are still printed, and `--write` still writes the values of the parts that resolved), `--write` could not write every value (no file is written when one fails to parse back or changed on disk since the run read it; otherwise the files that can be written are), or the `--images` directory cannot be written (the rows are still printed); 2 for a usage error.

### Writing the fields

```bash
jlcpcb-corrections my-board.kicad_pcb --write > corrections.tsv
```

With `--write` the schematic files get the values the TSV shows; the TSV itself is the same as without it. Every symbol of a green or yellow part gets its value, all units of a multi-unit part included, since KiKit reads the field from the last unit. Red, unknown and conflicting parts are not touched, so a value set by hand on them stays, even one set on a bottom-side part for an older KiKit (see [KiKit version](#kikit-version)). A field that exists changes only its value text. A missing one is added as a copy of the symbol's hidden LCSC field (the first `--field` that is there and hidden, else any hidden field), so it is hidden and formatted as the KiCad version that saved the file writes fields; a symbol with no hidden field to copy is left as it is and reported. A zero correction empties the field and adds none. Nothing else in the files changes, and files without a change are not rewritten, so a second run changes nothing.

Each changed file is replaced whole through a temporary file and a rename, after every changed file has been checked to parse back. If one of them changed on disk since the run read it, say saved in eeschema meanwhile, no file is written and the run exits 1; run it again. A summary of the fields changed and added and the files written goes to stderr. KiCad lock files in the project directory produce a warning but do not stop the write: reload the schematic in eeschema before saving it there, or eeschema writes its older copy over the new values.

### Review images

```bash
jlcpcb-corrections my-board.kicad_pcb --images review > corrections.tsv
```

With `--images DIR` the tool writes one SVG per KiCad footprint and LCSC part pair, and an `index.html` listing them worst first: red, unknown, conflicting, yellow, then green pairs whose value changes. Only pairs that need a look are drawn: a value a write would change, or a yellow, red, unknown or conflicting part. `--images-all` draws every pair. Each image shows, in the KiCad footprint's frame (a bottom-side part as seen from its component side):

- the KiCad pads as outlines, pad 1 drawn bold, with the footprint origin;
- JLC's pads where JLC places them under the current value and under the new one, in two colours, or once when the value stays; JLC's pad 1, its package origin and, on a two-pad part, the pad its drawing marks `+`;
- the references, the LCSC number, the footprint, both values, the status, the fit and jlcfootprint's notes.

A pair without JLC data shows its KiCad pads and the reason. `DIR` is created if missing; files of the same name are replaced and nothing else in it is touched. The images work with or without `--write` and draw the values the TSV shows.

## KiKit version

The values for bottom-side parts are correct only with a KiKit version that applies `JLCPCB_CORRECTION` in the same frame on both board sides, so that one value per LCSC part holds on the top and on the bottom. That fix to KiKit is in progress; it negates the Y offset of bottom-side parts. With a KiKit that lacks it, bottom-side parts whose correction has a non-zero Y are placed off; X and rotation are not affected.

A value set by hand on a bottom-side part for such a KiKit therefore needs its Y negated once when moving to the fixed KiKit. The tool replaces the values of green and yellow parts but keeps those of red, unknown and conflicting parts, so those must be flipped by hand. The review images draw a red or conflicting part's JLC pads under its kept value, which shows whether that value lands.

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
