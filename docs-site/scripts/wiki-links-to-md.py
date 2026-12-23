#!/usr/bin/env python3
"""Restore the `.md` extension on bare wiki page links in generated pages.

docs/wiki is the canonical source for the GitHub wiki, where pages link to each
other by bare name (`](Library#anchor)`). VitePress resolves links as files, so
the generated copies under docs-site need the extension back. Only links whose
target page exists in the output directory are rewritten; external URLs,
images, and fenced code blocks are left untouched.
"""

import pathlib
import re
import sys

LINK_RE = re.compile(r"\]\(([A-Za-z0-9_-]+)(#[^)\s]*)?\)")


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    pages = {p.stem for p in root.glob("*.md")}
    for md in sorted(root.glob("*.md")):
        lines = md.read_text(encoding="utf-8").split("\n")
        in_fence = False
        out = []
        for line in lines:
            if line.lstrip().startswith("```"):
                in_fence = not in_fence
                out.append(line)
            elif in_fence:
                out.append(line)
            else:
                out.append(
                    LINK_RE.sub(
                        lambda m: f"]({m.group(1)}.md{m.group(2) or ''})"
                        if m.group(1) in pages
                        else m.group(0),
                        line,
                    )
                )
        md.write_text("\n".join(out), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
