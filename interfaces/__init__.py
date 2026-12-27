"""The four interfaces compared in the experiment, and the manual given to the agent for each."""
from __future__ import annotations

import json
from pathlib import Path

from .base import Interface
from .graph_edits import Graph
from .json_tree import JsonTree
from .text import Text, TextPlus

INTERFACES: dict[str, type[Interface]] = {c.name: c for c in (Text, TextPlus, JsonTree, Graph)}

# The program used by the worked examples. page_count has a bug that the first example fixes.
SAMPLE = {
    "paging": """fn page_count(rows: Int, size: Int) -> Int
  doc "Pages needed to show all rows."
{
  let full = rows / size
  return full
}

test "pages" {
  assert page_count(50, 25) == 2
  assert page_count(51, 25) == 3
}
""",
    "view": """fn label(page: Int, pages: Int) -> Str {
  return str(page)
}

fn first(rows: Int) -> Str {
  return label(1, paging.page_count(rows, 25))
}
""",
}


def language_guide() -> str:
    """The description of the language, the same for every interface."""
    return (Path(__file__).parent / "language.md").read_text(encoding="utf-8")


def manual(cls: type[Interface]) -> str:
    """How to use one interface. The replies in the examples come from running them."""
    out = [cls.guide.strip(), "\nExamples"]
    for title, calls in cls.examples:
        out.append(f"\n{title}:")
        session = cls(SAMPLE)
        for name, args in calls:
            out.append(f"> {name} {json.dumps(args, ensure_ascii=False)}\n{session.call(name, args)}")
    return "\n".join(out) + "\n"


__all__ = ["INTERFACES", "SAMPLE", "Graph", "Interface", "JsonTree", "Text", "TextPlus", "language_guide", "manual"]
