"""python tests/run.py [TEXT] - run the tests (whose name contains TEXT) in parallel."""
import io
import os
import sys
import time
import unittest
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))


def names(suite):
    for t in suite:
        yield from names(t) if isinstance(t, unittest.TestSuite) else [t.id()]


def run(name):
    out, start = io.StringIO(), time.perf_counter()
    r = unittest.TextTestRunner(out, verbosity=0).run(unittest.defaultTestLoader.loadTestsFromName(name))
    return name, r.wasSuccessful(), out.getvalue(), time.perf_counter() - start


if __name__ == "__main__":
    found = unittest.defaultTestLoader.discover(str(Path(__file__).parent))
    todo = [n for n in names(found) if (sys.argv[1] if len(sys.argv) > 1 else "") in n]
    with ProcessPoolExecutor(max(1, min(16, (os.cpu_count() or 2) * 3 // 4))) as pool:
        results = list(pool.map(run, todo))
    failed = [r for r in results if not r[1]]
    for name, _, text, _ in failed:
        print(f"##### {name}\n{text}")
    slow = sorted(results, key=lambda r: -r[3])[:4]
    print("slowest: " + ", ".join(f"{r[0].rpartition('.')[2]} {r[3]:.1f} s" for r in slow))
    print(f"{len(results) - len(failed)} passed, {len(failed)} failed")
    sys.exit(bool(failed) or not results)
