"""Write the correction values into the schematic files.

Each symbol group with a value (see :class:`~jlcpcb_corrections.resolve.SymbolGroup`)
gets it on every node: KiKit reads a reference's correction from its last unit,
and a node shared by several references holds one field for all of them.  Groups
that conflict or have no value (red, unknown) are not touched, so a hand-set value
on them survives.

An existing field keeps everything but its value text.  A missing field is added
as a copy of a hidden field of the same symbol, the LCSC field by preference, so
it takes the formatting of the KiCad version that wrote the file, ``hide``
included.  A zero correction empties a field and adds none.

Every changed file is parsed back, and compared on disk with what was read,
before any is written; each is then replaced whole through a temporary file and a
rename.  Unchanged files are not rewritten.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
import errno
import os
from pathlib import Path
import stat
import tempfile
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from ._sexpr import children, tag
from ._vendor.kikit_sexpr import Atom, ParseError, SExpr, parseSexprS
from .resolve import SymbolGroup
from .schematic import DEFAULT_LCSC_FIELDS, SchematicFile, SymbolNode

LOCK_FILES = "~*.lck"  # KiCad's lock files, one per document open in an editor
_ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r"}


class WriteError(RuntimeError):
    """An edited file does not parse back or changed on disk; no file was written."""


@dataclass
class WriteResult:
    """What a write changed, and what it could not."""

    groups: int = 0  # symbol groups in which a field was changed or added
    changed: int = 0  # existing fields given a new value
    added: int = 0  # fields added
    written: List[Path] = field(default_factory=lambda: [])
    failed: List[Tuple[Path, str]] = field(default_factory=lambda: [])  # and why
    # Groups left as they are because a node needing a new field has no hidden
    # field to copy it from.
    no_template: List[SymbolGroup] = field(default_factory=lambda: [])

    @property
    def complete(self) -> bool:
        """Return True when every value is in its file."""
        return not self.failed and not self.no_template


def write_corrections(
    groups: Iterable[SymbolGroup],
    correction_field: str,
    template_fields: Sequence[str] = DEFAULT_LCSC_FIELDS,
) -> WriteResult:
    """Give each group's nodes the group's value and write the files that change.

    The parsed trees are edited in place.  A new ``correction_field`` copies the
    first hidden field among ``template_fields`` (the LCSC fields), failing those
    any hidden field of the symbol.  Raises :class:`WriteError`, writing nothing,
    when an edited file does not parse back whole or is no longer on disk as it was
    read.
    """
    result = WriteResult()
    changed_files: Dict[SchematicFile, None] = {}  # an ordered set
    for group in groups:
        value = group.proposed
        if value is None:
            continue
        missing = [n for n in group.nodes if n.correction_property is None]
        templates = _templates(missing, template_fields) if value else {}
        if templates is None:
            result.no_template.append(group)
            continue
        text = _escaped(value)
        touched = False
        for node in group.nodes:
            prop = node.correction_property
            if prop is not None:
                if not _set_atom(prop, 2, text):
                    continue
                result.changed += 1
            elif node in templates:
                node.correction_property = _add_property(
                    node.node, templates[node], _escaped(correction_field), text
                )
                result.added += 1
            else:
                continue
            touched = True
            changed_files[node.file] = None
        if touched:
            result.groups += 1

    texts = [(f.path, str(f.tree)) for f in changed_files]
    for path, text in texts:
        _check_parses(path, text)
    _check_unchanged_on_disk(changed_files)
    for path, text in texts:
        try:
            _replace(path, text)
        except OSError as error:
            result.failed.append((path, error.strerror or str(error)))
        else:
            result.written.append(path)
    return result


def lock_files(directory: Path) -> List[Path]:
    """KiCad's lock files in ``directory``: documents open in a KiCad editor."""
    return sorted(directory.glob(LOCK_FILES))


def lock_warning(locks: Sequence[Path]) -> str:
    """The warning for writing while KiCad has the project open."""
    names = ", ".join(path.name for path in locks)
    return (
        f"warning: KiCad has the project open ({names}); writing anyway: reload "
        "the schematic in eeschema before saving it there"
    )


def result_lines(result: WriteResult, correction_field: str) -> List[str]:
    """What the write did, and each thing it could not do."""
    files = f"files written: {len(result.written)}"
    if result.failed:
        files += f", not written: {len(result.failed)}"
    lines = [
        f"fields written: {result.changed} changed, {result.added} added, in "
        f"{result.groups} symbol groups",
        files,
    ]
    lines += [f"not written: {path}: {reason}" for path, reason in result.failed]
    lines += [
        f"not written, no hidden field to copy as {correction_field}: "
        + ", ".join(group.references)
        for group in result.no_template
    ]
    return lines


def _templates(
    nodes: Iterable[SymbolNode], names: Sequence[str]
) -> Optional[Dict[SymbolNode, SExpr]]:
    """Each node's field to copy, or None when one of them has none."""
    found: Dict[SymbolNode, SExpr] = {}
    for node in nodes:
        template = _template(node.node, names)
        if template is None:
            return None
        found[node] = template
    return found


def _template(node: SExpr, names: Sequence[str]) -> Optional[SExpr]:
    """The first hidden field named in ``names``, else the first hidden field."""
    fields = _named_fields(node)
    preferred = [p for name in names for p in fields if p.items[1] == name]
    for prop in preferred + fields:
        if _hidden(prop):
            return prop
    return None


def _hidden(prop: SExpr) -> bool:
    """Return True when KiCad hides the field, in any version's form of ``hide``.

    KiCad 9 and later write ``(hide yes)`` in the property, KiCad 8 in its
    ``effects``, KiCad 7 a bare ``hide`` in ``effects``.
    """
    for holder in [prop] + children(prop, "effects"):
        for item in holder.items[1:]:
            if isinstance(item, SExpr) and tag(item) == "hide":
                flag = item.items[1] if len(item.items) > 1 else None
                return flag is None or flag == "yes"
            if isinstance(item, Atom) and holder is not prop:
                if not item.quoted and item.value == "hide":
                    return True
    return False


def _add_property(node: SExpr, template: SExpr, name: str, text: str) -> SExpr:
    """Add a copy of ``template`` named ``name`` with ``text`` after the last field."""
    added = parseSexprS(str(template))
    _set_atom(added, 1, name)
    _set_atom(added, 2, text)
    last = max(
        i
        for i, item in enumerate(node.items)
        if isinstance(item, SExpr) and tag(item) == "property"
    )
    node.items.insert(last + 1, added)
    return added


def _set_atom(node: SExpr, index: int, text: str) -> bool:
    """Make item ``index`` the quoted string ``text``; False if it already was."""
    current = node.items[index] if len(node.items) > index else None
    if isinstance(current, Atom):
        if current.quoted and current.value == text:
            return False
        current.value, current.quoted = text, True
    else:
        node.items.insert(index, Atom(text, leadingWhitespace=" ", quoted=True))
    return True


def _escaped(value: str) -> str:
    """``value`` as it goes between quotes in a KiCad file."""
    return "".join(_ESCAPES.get(char, char) for char in value)


def _check_parses(path: Path, text: str) -> None:
    try:
        whole = str(parseSexprS(text)) == text
    except ParseError as error:
        raise WriteError(
            f"{path}: the edited file does not parse ({error}); no file written"
        ) from error
    if not whole:
        raise WriteError(
            f"{path}: the edited file does not parse whole; no file written"
        )


def _check_unchanged_on_disk(files: Iterable[SchematicFile]) -> None:
    changed = [str(f.path) for f in files if not _unchanged_on_disk(f)]
    if changed:
        raise WriteError(
            f"{', '.join(changed)}: changed on disk since being read; no file "
            "written, run again"
        )


def _unchanged_on_disk(schematic_file: SchematicFile) -> bool:
    try:
        return schematic_file.path.read_bytes() == schematic_file.source
    except OSError:
        return False


def _replace(path: Path, text: str) -> None:
    """Replace the file at ``path`` by ``text`` atomically, keeping its permissions.

    A file without write permission is refused, as an editor would refuse it,
    although the rename could replace it.
    """
    if not os.access(path, os.W_OK):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
    mode = stat.S_IMODE(path.stat().st_mode)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def _named_fields(node: SExpr) -> List[SExpr]:
    """The node's ``(property …)`` children that have a name."""
    return [
        prop
        for prop in children(node, "property")
        if len(prop.items) > 1 and isinstance(prop.items[1], Atom)
    ]
