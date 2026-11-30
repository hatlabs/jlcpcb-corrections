# jlcpcb-corrections

JLCPCB places each part by the EasyEDA footprint of its LCSC number, not by the KiCad footprint, so many parts need a `JLCPCB_CORRECTION` field (`X;Y;Rotation`) for KiKit to write a CPL that JLCPCB places correctly. `jlcpcb-corrections` works those values out instead of leaving them to be found by hand in JLCPCB's placement viewer. It reads a KiCad project the way KiKit does, runs each part through [jlcfootprint](https://github.com/Bouni/kicad-jlcpcb-tools/tree/main/jlcfootprint), which aligns the KiCad pads onto JLCPCB's pads and grades the fit, and turns each verdict into the correction KiKit applies. It reports the values, and can write them into the schematic's symbol fields.

## Installation

From a checkout of this repository:

```bash
uv tool install .
```

`./run install` does the same, reinstalling over an earlier version.

## Usage

The command-line options are still being built. For now:

```bash
jlcpcb-corrections --help
jlcpcb-corrections --version
```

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
