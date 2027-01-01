#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Packs the whole project into one small file, grin_wand.pyz.

    python grin_wand.pyz              opens the page
    python grin_wand.pyz tip          works like grin_wand.py tip

Nothing is unpacked or installed: Python runs the archive directly. Comments,
docstrings and indentation are left out of the archive, and the build stops if
that changed the program itself. The same sources give the same bytes
on the same Python version, so anyone can check a published file.
"""

import ast
import io
import pathlib
import tokenize
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
NOTICE = "# SPDX-License-Identifier: Apache-2.0\n# Shortened by build_pyz.py; see grin_wand for the readable source.\n"
MAIN = """import sys
if sys.argv[1:] in ([], ["--no-browser"]):
 import grin_wand_gui
 grin_wand_gui.main()
else:
 import grin_wand
 sys.exit(grin_wand.main())
"""


def docstrings(tree):
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                    and isinstance(first.value.value, str):
                yield node, first


def meaning(source):
    """The program as Python sees it, without docstrings."""
    tree = ast.parse(source)
    for node, _ in list(docstrings(tree)):
        node.body[:1] = [] if isinstance(node, ast.Module) else [ast.Pass()]
    return ast.dump(tree)


def shorten(source):
    lines = source.splitlines(keepends=True)
    drop, fixed, comments, depth, indent = {}, set(), {}, 0, {}
    for node, doc in docstrings(ast.parse(source)):
        for number in range(doc.lineno, doc.end_lineno + 1):
            drop[number] = ""
        ## A body needs at least one statement; a module does not.
        drop[doc.lineno] = "" if isinstance(node, ast.Module) else "pass\n"
    starts = []                     ## start lines of open f-strings (may nest)
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        name = tokenize.tok_name[token.type]
        if name == "FSTRING_START":
            starts.append(token.start[0])
        if name in ("STRING", "FSTRING_END"):
            first = token.start[0] if name == "STRING" else starts.pop()
            fixed.update(range(first + 1, token.end[0] + 1))
        elif name == "INDENT":
            depth += 1
        elif name == "DEDENT":
            depth -= 1
        elif name == "COMMENT":
            comments[token.start[0]] = token.start[1]
        if name not in ("INDENT", "DEDENT", "NL", "COMMENT"):
            indent.setdefault(token.start[0], depth)
    out = [NOTICE]
    for number, line in enumerate(lines, 1):
        if number in drop:
            if drop[number]:
                out.append(" " * indent[number] + drop[number])
            continue
        if number in comments:
            line = line[:comments[number]].rstrip() + "\n"
        if number not in fixed:
            line = line.lstrip()
            if not line:
                continue
            line = " " * indent.get(number, 0) + line
        out.append(line)
    result = "".join(out)
    if meaning(result) != meaning(source):
        raise SystemExit("shortening changed the program; nothing was written")
    return result


def main():
    files, before = {"__main__.py": MAIN}, 0
    for name in ("grin_wand.py", "grin_wand_gui.py", "LICENSE"):
        text = (HERE / name).read_text(encoding="utf-8")
        before += len(text.encode())
        files[name] = shorten(text) if name.endswith(".py") else text
    target = HERE / "grin_wand.pyz"
    with zipfile.ZipFile(target, "w") as archive:
        for name, text in files.items():
            info = zipfile.ZipInfo(name, (2027, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o644 << 16
            archive.writestr(info, text.encode(), zipfile.ZIP_DEFLATED, 9)
    print(f"{target.name}: {target.stat().st_size:,} bytes, sources: {before:,}")


if __name__ == "__main__":
    main()
