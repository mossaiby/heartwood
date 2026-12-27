"""python -m heartwood check|test|run|fmt DIR — work on a folder of .hw files, one per module."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import Interp, Trap, check, load_text, run_tests, to_text
from .interp import describe


def main() -> int:
    ap = argparse.ArgumentParser(prog="heartwood")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, text in (("check", "report problems"), ("test", "check, then run the tests"),
                       ("run", "check, then call a function without parameters"),
                       ("fmt", "rewrite the files in standard form")):
        s = sub.add_parser(name, help=text)
        s.add_argument("dir", type=Path)
        if name == "test":
            s.add_argument("-k", default="", metavar="TEXT", help="only tests whose name contains TEXT")
        if name == "run":
            s.add_argument("function", help="for example main.start")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    files = {f.stem: f.read_text(encoding="utf-8") for f in sorted(a.dir.glob("*.hw"))}
    if not files:
        print(f"no .hw files in {a.dir}")
        return 2
    p, diags = load_text(files)
    if p and a.cmd == "fmt":
        changed = [m for m, text in to_text(p).items() if text != files[m]]
        for m in changed:
            (a.dir / f"{m}.hw").write_text(to_text(p)[m], encoding="utf-8", newline="\n")
        print(f"formatted: {', '.join(changed) or 'nothing to change'}")
        return 0
    diags = diags or check(p)
    for d in diags:
        print(d.render(p))
    errors = sum(d.is_error for d in diags)
    if errors or a.cmd == "check":
        print(f"{errors} errors, {len(diags) - errors} holes")
        return 1 if diags else 0
    if a.cmd == "test":
        results = run_tests(p, a.k)
        for r in results:
            print(f"{'ok  ' if r.ok else 'FAIL'} {r.name}" + ("" if r.ok else f"\n     {r.code}: {r.msg}\n     at {' < '.join(r.trace)}"))
        failed = sum(not r.ok for r in results)
        print(f"{len(results) - failed} passed, {failed} failed")
        return 1 if failed or not results else 0
    d = p.find(a.function)
    if not d or d.kind != "fn" or d.params:
        print(f"{a.function} is not a function without parameters")
        return 2
    vm = Interp(p)
    try:
        vm.run(d.id)
    except Trap as t:
        print("".join(vm.world.out), end="")
        print(f"{t.code}: {t.msg}\n  at {' < '.join(describe(p, t.trace))}")
        return 1
    print("".join(vm.world.out), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
