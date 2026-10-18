"""Regenerate ``translations/dependency_manager_en.ts`` from the ``tr()`` calls in the plugin.

Usage (from the repository root)::

    python tools/update_translations.py

Qt's ``pylupdate6`` does the same job; this script only exists so that no Qt
tooling is needed to refresh the English source file. The output is a normal
Qt Linguist ``.ts`` file: translators copy it to ``dependency_manager_<lang>.ts``,
fill in the ``<translation>`` elements (keeping ``{placeholders}`` intact) and
compile it with ``lrelease`` to ``dependency_manager_<lang>.qm``.
"""

from __future__ import annotations

import ast
import pathlib
import sys
from xml.sax.saxutils import escape

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "dependency_manager"
OUTPUT = ROOT / "translations" / "dependency_manager_en.ts"
CONTEXT = "DependencyManager"
SKIP = {"_selftest.py"}


class TrCallCollector(ast.NodeVisitor):
    def __init__(self, filename: str):
        self.filename = filename
        self.found: list[tuple[str, int, str, str | None]] = []

    def visit_Call(self, node: ast.Call) -> None:  # noqa: N802
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
        if name == "tr" and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            comment: str | None = None
            if len(node.args) > 1 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
                comment = node.args[1].value
            for keyword in node.keywords:
                if keyword.arg == "disambiguation" and isinstance(keyword.value, ast.Constant):
                    comment = keyword.value.value
            self.found.append((self.filename, node.lineno, node.args[0].value, comment))
        self.generic_visit(node)


def collect() -> dict[tuple[str, str | None], list[tuple[str, int]]]:
    messages: dict[tuple[str, str | None], list[tuple[str, int]]] = {}
    for path in sorted(PACKAGE.glob("*.py")):
        if path.name in SKIP:
            continue
        collector = TrCallCollector(path.name)
        collector.visit(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        for filename, line, source, comment in collector.found:
            messages.setdefault((source, comment), []).append((filename, line))
    return messages


def render(messages: dict[tuple[str, str | None], list[tuple[str, int]]]) -> str:
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        "<!DOCTYPE TS>",
        '<TS version="2.1" language="en_US" sourcelanguage="en_US">',
        "<context>",
        f"    <name>{CONTEXT}</name>",
    ]
    for (source, comment), locations in sorted(messages.items(), key=lambda item: item[1][0]):
        lines.append("    <message>")
        for filename, line in locations:
            lines.append(f'        <location filename="../dependency_manager/{filename}" line="{line}"/>')
        lines.append(f"        <source>{escape(source)}</source>")
        if comment:
            lines.append(f"        <comment>{escape(comment)}</comment>")
        lines.append('        <translation type="unfinished"></translation>')
        lines.append("    </message>")
    lines += ["</context>", "</TS>", ""]
    return "\n".join(lines)


def main() -> int:
    messages = collect()
    if not messages:
        print("no tr() calls found", file=sys.stderr)
        return 1
    OUTPUT.parent.mkdir(exist_ok=True)
    OUTPUT.write_text(render(messages), encoding="utf-8", newline="\n")
    print(f"wrote {OUTPUT.relative_to(ROOT)} with {len(messages)} messages")
    return 0


if __name__ == "__main__":
    sys.exit(main())
