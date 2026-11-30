# Vendored components

Third-party code kept here verbatim. Nothing in this directory is edited by hand except this README, `__init__.py` and the type stub `kikit_sexpr.pyi`: a fix goes upstream, and the copy is replaced by re-vendoring. Both components are MIT-licensed, and each licence file sits beside its code, following the layout pip's vendoring uses: a vendored package holds its licence, a vendored module has a `<module>.LICENCE` next to it.

## jlcfootprint

| | |
| --- | --- |
| Source | https://github.com/z2amiller/kicad-jlcpcb-tools |
| Commit | `ca57947cf6e534d6b3b115c3fc5172b39b1e815f` (2026-11-27), the head of [Bouni/kicad-jlcpcb-tools PR 918](https://github.com/Bouni/kicad-jlcpcb-tools/pull/918), "JLC footprint check, part 4: background fetch from EasyEDA and storage" |
| Upstream path | `jlcfootprint/` |
| Here | `jlcfootprint/` |
| Licence | MIT, Copyright (c) 2022 bouni: `jlcfootprint/LICENSE`, copied from the repository root |

The package imports nothing outside itself except the standard library and, lazily inside `easyeda_client`, `requests`. Its own `README.md` describes the frames, units, statuses and the fetch, cache and resolver APIs.

The snapshot is pinned because PR 918 is unmerged and the package is not published on its own. Once the PR is merged, vendor from `https://github.com/Bouni/kicad-jlcpcb-tools` instead.

## KiKit S-expression module

| | |
| --- | --- |
| Source | https://github.com/yaqwsx/KiKit |
| Commit | `69bdc632bce90e0a269486ad542ae54cef8de1e2` (2026-08-03) |
| Upstream path | `kikit/sexpr.py` |
| Here | `kikit_sexpr.py` |
| Licence | MIT, Copyright (c) 2020 Jan Mrázek: `kikit_sexpr.LICENCE`, copied from `LICENCE` at the repository root |

The module needs only the standard library. It parses and writes KiCad's S-expression files preserving all whitespace, so an unchanged tree is written back byte for byte.

The module carries no type annotations, so `kikit_sexpr.pyi` beside it declares the names this package uses, for pyright's strict mode. It is ours, not upstream's: re-vendoring leaves it in place, and a changed API means updating it by hand.

## Updating

Re-vendoring is a deliberate step, made in its own commit:

```bash
./run vendor:jlcfootprint <commit> [repository URL]
./run vendor:kikit-sexpr <commit> [repository URL]
```

Each command clones the source into a fresh temporary directory without running any of its code, replaces the vendored copy and its licence with the files at `<commit>`, and prints the full commit id. Then:

1. Review `git diff` of the vendored files.
2. For jlcfootprint, check the package still imports nothing outside itself beyond `requests`; a new dependency must be added to `pyproject.toml` or the update stopped.
3. Record the new commit, its date and the PR or release it corresponds to in this file.
4. Run `./run test`, `./run test:py39` and `./run typecheck`.
