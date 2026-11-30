"""Reading nodes of KiKit's parsed S-expressions, for the board and schematic code."""

from __future__ import annotations

from typing import List, Optional

from ._vendor.kikit_sexpr import Atom, SExpr


def tag(node: SExpr) -> Optional[str]:
    """The node's leading atom, ``footprint`` for ``(footprint …)``; None without one."""
    head = node.items[0] if node.items else None
    return head.value if isinstance(head, Atom) else None


def children(node: SExpr, name: str) -> List[SExpr]:
    """The node's ``(name …)`` children, in order."""
    return [
        child
        for child in node.items
        if isinstance(child, SExpr) and tag(child) == name
    ]
