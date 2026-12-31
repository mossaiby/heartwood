"""The harness: exact replay, honest scoring, runs that break down, and the decision rule."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]

from harness import analysis, experiment
from harness.analysis import Run, compare, decide, report, saving
from harness.experiment import Plan, PlanError, execute, log_path
from harness.fake import Scripted, reference, solve
from harness.model import ModelError, Reply, Usage
from harness.run import Limits, Log, read_log, replay, run, save_run, system_prompt
from harness.task import ROOT, load_tasks, score, validate
from interfaces import INTERFACES, manual

TASKS = {t.id: t for t in load_tasks(ROOT / "tasks" / "practice")}
MEDIUM = load_tasks(ROOT / "tasks" / "practice-medium")
LARGE = load_tasks(ROOT / "tasks" / "practice-large")
PRICES = {"input": 3, "cache_read": 0.3, "cache_write": 3.75, "output": 15}


def go(task, interface, steps, **limits):
    log = Log(None)
    end = run(TASKS[task], interface, Scripted(steps), Limits(**limits), log)
    return end, log.events


class Tasks(unittest.TestCase):
    def test_practice_tasks(self):
        self.assertEqual(sorted(t.type for t in TASKS.values()), [1, 2, 3, 4, 5, 6])
        for t in TASKS.values():
            self.assertEqual(validate(t), [], t.id)

    def test_one_task_of_each_type(self):
        for size, tasks in (("medium", MEDIUM), ("large", LARGE)):
            self.assertEqual(sorted(t.type for t in tasks), [1, 2, 3, 4, 5, 6])
            self.assertEqual({t.size for t in tasks}, {size})

    def whole_task(self, t):
        self.assertEqual(validate(t), [])
        for i in INTERFACES:
            end = run(t, i, reference(t, i, 0))
            self.assertEqual((end["status"], end.get("problems"), end.get("ended")), ("scored", [], "done"), i)

    def test_programs_are_in_standard_format(self):
        """Otherwise agents using text and agents using the graph would not see the same code."""
        from heartwood import load_text, to_text
        # tasks of one set share a program, and only a local fix starts from a changed one
        for tasks in (MEDIUM, LARGE):
            for t in {str(t.files): t for t in tasks}.values():
                self.assertEqual(to_text(load_text(t.files)[0]), t.files, t.id)

    def test_reference_works_everywhere(self):
        for t in TASKS.values():
            for i in INTERFACES:
                end = run(t, i, reference(t, i, 0))
                self.assertEqual((end["status"], end.get("problems"), end.get("ended")), ("scored", [], "done"), (t.id, i))

    def test_validate_finds_bad_tasks(self):
        from dataclasses import replace
        t = TASKS["local-fix"]
        self.assertIn("already passes", " ".join(validate(replace(t, files=t.solution))))
        self.assertIn("reference solution fails", " ".join(validate(replace(t, solution=t.files))))
        self.assertIn("not valid", " ".join(validate(replace(t, files={"m": "fn"}))))
        self.assertIn("no hidden tests", " ".join(validate(replace(t, hidden=""))))


for _t in MEDIUM + LARGE:  # one test each, so that they run in parallel
    setattr(Tasks, f"test_{_t.size}_" + _t.id.replace("-", "_"), lambda self, t=_t: self.whole_task(t))


class Scoring(unittest.TestCase):
    def problems(self, task, old, new, file="orders"):
        files = dict(TASKS[task].solution)
        self.assertIn(old, files[file])
        s = score(TASKS[task], {**files, file: files[file].replace(old, new)})
        self.assertFalse(s.solved)
        return " | ".join(s.problems)

    def test_reasons(self):
        self.assertIn("HOLE", self.problems("local-fix", "full + 1", "?todo"))
        self.assertIn("E_NAME", self.problems("local-fix", "full + 1", "ful + 1"))
        self.assertIn("pages round up", self.problems("local-fix", "full + 1", "full + 2"))
        self.assertIn("orders.Line.qty still exists", self.problems("rename-field", "quantity: Int,", "quantity: Int,\n  qty: Int,") + " "
                      + str(score(TASKS["rename-field"], TASKS["rename-field"].files).problems))
        out = self.problems("add-parameter", "currency: Str) -> Str", "sign: Str) -> Str")
        self.assertIn("orders.money is `fn money(cents: Int, sign: Str) -> Str`", out + str(score(
            TASKS["add-parameter"], {m: t.replace("currency", "sign") for m, t in TASKS["add-parameter"].solution.items()}).problems))
        self.assertIn("does not exist", self.problems("new-feature", "SMALL_ORDER_FEE", "FEE"))

    def test_own_hidden_module_is_refused(self):
        t = TASKS["local-fix"]
        s = score(t, {**t.solution, "hidden_tests": 'test "x" {}\n'})
        self.assertFalse(s.solved)

    def test_same_name_in_another_module_does_not_count(self):
        t = TASKS["new-function"]
        moved = {**t.files, "other": 'fn biggest(all: List<orders.Order>) -> Option<orders.Order> { return None }\n'}
        self.assertIn("report.biggest does not exist", score(t, moved).problems)


class Loop(unittest.TestCase):
    def test_mistakes_are_answered_and_the_run_goes_on(self):
        t = TASKS["local-fix"]
        end, events = go("local-fix", "T", [
            [("nope", {}), ("read", {"file": 5}), ("read", {"file": "orders.hw"})],
            Reply("hm", stop="length"),
            solve(t, "T"),
        ])
        out = [e["output"] for e in events if e["event"] == "tool"]
        self.assertIn("there is no tool", out[0])
        self.assertIn("`file` must be a text", out[1])
        self.assertIn("fn total", out[2])
        self.assertEqual((end["solved"], end["ended"], end["turns"]), (True, "done", 4))

    def test_repeated_calls_are_pointed_out(self):
        from harness.run import REPEATED
        look = ("read", {"file": "orders.hw"})
        for i in INTERFACES:
            cls = INTERFACES[i]
            read, edit = ("test", {}), solve(TASKS["local-fix"], i)
            end, events = go("local-fix", i, [[read, read], [read], edit, [read], [read, ("test", {"match": "x"})]])
            told = [e["output"].endswith(REPEATED) for e in events if e["event"] == "tool" and not e["writes"]]
            self.assertEqual(told, [False, True, True, False, True, False], i)
        # a refused edit changes nothing; one that works may be made again
        no = ("replace", {"edits": [{"file": "orders.hw", "old": "not there", "new": ""}]})
        yes = ("write", {"file": "extra.hw", "content": "const A: Int = 1\n"})
        _, events = go("local-fix", "T", [[look, no, look, no], [yes, yes, look, no]])
        told = [e["output"].endswith(REPEATED) for e in events if e["event"] == "tool"]
        self.assertEqual(told, [False, False, True, True, False, False, False, False])

    def test_an_empty_reply_is_not_the_end(self):
        for i in INTERFACES:
            end, events = go("local-fix", i, [Reply(""), solve(TASKS["local-fix"], i), Reply(" \n")])
            self.assertEqual((end["solved"], end["ended"], end["turns"]), (True, "done", 4), i)
        self.assertEqual(go("local-fix", "T", [Reply("")] * 9, turns=3)[0]["ended"], "turn limit")

    def test_limits_and_refusal(self):
        look = [("files", {})]
        self.assertEqual(go("local-fix", "T", [look] * 9, turns=3)[0]["ended"], "turn limit")
        self.assertEqual(go("local-fix", "T", [look] * 9, turns=3)[0]["turns"], 3)
        self.assertEqual(go("local-fix", "T", [look] * 9, output_tokens=5)[0]["ended"], "token limit")
        self.assertEqual(go("local-fix", "T", [Reply("no", stop="refused")])[0]["ended"], "refused")

    def test_work_before_a_limit_still_counts(self):
        end, _ = go("local-fix", "G", [solve(TASKS["local-fix"], "G")] + [[("test", {})]] * 9, turns=3)
        self.assertEqual((end["solved"], end["ended"]), (True, "turn limit"))

    def test_usage_adds_up(self):
        end, events = go("local-fix", "G", [solve(TASKS["local-fix"], "G"), [("test", {})]])
        for k in ("input", "cache_read", "cache_write", "output"):
            self.assertEqual(end["usage"][k], sum(e["usage"][k] for e in events if e["event"] == "reply"))
        self.assertAlmostEqual(Usage(1_000_000, 1_000_000, 0, 2_000_000).cost(PRICES), 33.3)

    def test_breakdowns_do_not_count_as_failures_of_the_agent(self):
        class Down:
            name = "down"

            def complete(self, *_):
                raise ModelError("overloaded")
        end = run(TASKS["local-fix"], "T", Down())
        self.assertEqual((end["status"], end["why"]), ("failed", "model: overloaded"))
        def bug(*_):
            raise KeyError("bug")
        with mock.patch.object(INTERFACES["T"], "call", bug):
            end, _ = go("local-fix", "T", [[("files", {})]])
        self.assertEqual(end["status"], "failed")
        self.assertIn("harness: Traceback", end["why"])
        self.assertNotIn("solved", end)

    def test_the_agent_never_sees_hidden_things(self):
        for t in TASKS.values():
            for i in INTERFACES:
                seen = []

                class Spy(Scripted):
                    def complete(self, system, tools, messages):
                        seen.append(json.dumps([system, tools, messages], ensure_ascii=False))
                        return super().complete(system, tools, messages)
                look = [("search" if i in ("T", "T+") else "find", {"text": "assert"}), ("test", {})]
                run(t, i, Spy([look, look]))
                for line in t.hidden.splitlines():
                    if "assert" in line and line.strip() not in "".join(t.files.values()):
                        self.assertNotIn(json.dumps(line.strip(), ensure_ascii=False)[1:-1], seen[-1], (t.id, i))
                self.assertNotIn(t.id, seen[-1])

    def test_only_the_manual_differs(self):
        rest = {system_prompt(i, 40).replace(manual(c), "") for i, c in INTERFACES.items()}
        self.assertEqual(len(rest), 1)


class Replay(unittest.TestCase):
    def test_exact(self):
        """A logged run gives the same tool results, files and score again."""
        with tempfile.TemporaryDirectory() as tmp:
            for t in TASKS.values():
                for i in INTERFACES:
                    f = Path(tmp) / f"{t.id}.{i}.jsonl"
                    look = [("test", {}), ("nope", {})]
                    save_run(f, t, i, Scripted([look, solve(t, i), look]))
                    self.assertEqual(replay(read_log(f), t), [], (t.id, i))

    def test_changes_are_found(self):
        t = TASKS["local-fix"]
        _, events = go("local-fix", "G", [[("test", {})], solve(t, "G"), [("test", {})]])
        copy = lambda: json.loads(json.dumps(events))
        self.assertEqual(replay(copy(), t), [])
        e = copy()
        next(x for x in e if x["event"] == "tool")["output"] += "!"
        self.assertIn("differs in output", replay(e, t)[0])
        e = copy()
        next(x for x in e if x["event"] == "reply" and x["turn"] == 2)["calls"][0]["args"]["script"] = "drop d1"
        self.assertTrue(replay(e, t))
        e = copy()
        e[-1]["solved"] = False
        self.assertIn("differs in solved", replay(e, t)[0])
        e = copy()
        del e[1]
        self.assertTrue(replay(e, t))
        self.assertIn("task has changed", replay(events, TASKS["new-case"])[0])
        e = copy()
        e[0]["code"] = "old"
        self.assertEqual(replay(e, t), ["note: the code has changed since this run"])


class Experiments(unittest.TestCase):
    def plan(self, **kw):
        return Plan(**{"tasks": "tasks/practice", "model": "harness.fake:flaky", "prices": PRICES, "repeats": 2,
                       "interfaces": ("T", "T+", "G"), **kw})

    def test_break_down_continue_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, down = Path(tmp) / "x", Path(tmp) / "down"
            down.touch()
            plan = self.plan(settings={"solves": 0.7, "outage": str(down)})
            said = []
            got = execute(out, plan, jobs=2, report=said.append)
            self.assertEqual(got["done"], 0)
            self.assertIn("five runs in a row", said[-1])
            self.assertTrue(list(out.glob("*.failed1")))
            self.assertEqual(report(out), "No finished runs yet.")
            down.unlink()
            # a budget stops it part way, and the report says so
            got = execute(out, plan, jobs=2, budget=0.05, report=said.append)
            self.assertTrue(0 < got["done"] < 36, got)
            self.assertIn("budget is spent", said[-1])
            self.assertIn(" missing.", report(out))
            before = {f: f.read_bytes() for f in out.glob("*.jsonl")}
            got = execute(out, plan, jobs=2, report=said.append)
            self.assertEqual((got["done"], got["failed"]), (36, 0))
            for f, data in before.items():
                self.assertEqual(f.read_bytes(), data, "finished runs must not be repeated")
            text = report(out)
            self.assertIn("36 runs finished, 0 missing", text)
            self.assertIn("used a fake model", text)
            self.assertIn("None: these runs used a fake model", text)
            for f in list(out.glob("*.jsonl"))[:6]:
                self.assertEqual(replay(read_log(f), TASKS[read_log(f)[0]["task"]]), [])
            with self.assertRaisesRegex(PlanError, "another plan"):
                experiment.create(out, self.plan(repeats=3))
            with mock.patch.object(experiment, "code_digest", return_value="new"), self.assertRaisesRegex(PlanError, "changed since"):
                experiment.create(out, plan)

    def test_order(self):
        runs = self.plan().runs()
        self.assertEqual(len(set(runs)), 36)
        self.assertEqual(runs, self.plan().runs())
        self.assertNotEqual(runs, sorted(runs))
        self.assertNotEqual(runs, self.plan(seed=2).runs())
        self.assertEqual(len({log_path(Path("x"), *r) for r in runs}), 36)

    def test_bad_plans(self):
        with tempfile.TemporaryDirectory() as tmp:
            for kw in ({"prices": {}}, {"interfaces": ("X",)}, {"repeats": 0}):
                with self.assertRaises(PlanError):
                    experiment.create(Path(tmp) / "x", self.plan(**kw))


def made(costs, solved=None, tasks=24, repeats=5, spread=0.1):
    """Runs with a given cost and success rate per interface; tasks differ in difficulty."""
    from random import Random
    r = Random(3)
    out = []
    for t in range(tasks):
        hard = r.uniform(0.5, 2)
        for i, c in costs.items():
            for n in range(repeats):
                ok = r.random() < (solved or {}).get(i, 1)
                out.append(Run(f"t{t}", 3 + t % 4, "small", i, ok, "done", c * hard * r.uniform(1 - spread, 1 + spread),
                               {}, 1, 1, 0, 0, 0, {}, 0))
    return out


class Analysis(unittest.TestCase):
    def test_every_conclusion(self):
        for costs, solved, want in [
            ({"T": 10, "T+": 9, "G": 5}, None, "Build the graph language"),
            ({"T": 10, "T+": 5, "G": 5}, None, "Build semantic tools"),
            ({"T": 10, "T+": 5, "G": 4.5}, None, "Build semantic tools"),
            ({"T": 10, "T+": 10, "G": 10}, None, "Stop"),
            ({"T": 10, "T+": 6, "G": 9.5}, None, "Inconclusive"),
            ({"T": 10, "T+": 9, "G": 5}, {"T": 1, "T+": 1, "G": 0.7}, "Stop"),  # cheaper, but fails more
        ]:
            self.assertTrue(decide(made(costs, solved))[0].startswith(want), (costs, decide(made(costs, solved))))
        self.assertEqual(decide(made({"T": 1})[:1], 3), ("Not yet: 3 planned runs are missing.", []))
        runs = made({"T": 10, "T+": 9, "G": 5})
        self.assertIn("3 planned runs are missing", decide(runs, 3)[0])
        self.assertIn("too few", decide(made({"T": 10, "T+": 9, "G": 5}, tasks=19))[0])
        self.assertIn("Not possible", decide([r for r in runs if r.interface != "T+"])[0])

    def test_other_task_types_do_not_decide(self):
        runs = made({"T": 10, "T+": 10, "G": 10})
        easy = made({"T": 100, "T+": 100, "G": 1})
        for r in easy:
            r.type, r.task = 1, "easy" + r.task
        self.assertEqual(decide(runs)[0], decide(runs + easy)[0])

    def test_failed_runs_are_paid_for(self):
        c = compare(made({"T+": 10, "G": 10}, {"T+": 1, "G": 0.5}, spread=0), "G", "T+")
        self.assertLess(c.saving, -0.5)

    def test_repeats_do_not_shrink_the_interval(self):
        """With few tasks that disagree, more repeats must not look like more evidence."""
        def runs(repeats):
            out = []
            for t, g in enumerate([2, 2, 2, 20, 20]):
                for i, c in (("G", g), ("T+", 10)):
                    out += [Run(f"t{t}", 3, "small", i, True, "done", c, {}, 1, 1, 0, 0, 0, {}, 0)] * repeats
            return compare(out, "G", "T+")
        few, many = runs(1), runs(100)
        self.assertAlmostEqual(few.low, many.low)
        self.assertAlmostEqual(few.high, many.high)
        self.assertLess(few.low, 0)

    def test_interval_covers_the_truth(self):
        """About 95% of intervals should contain the true saving."""
        from random import Random
        r = Random(5)
        hits = 0
        for n in range(200):
            runs = []
            for t in range(24):
                for i, c in (("G", 7), ("T+", 10)):
                    cost = c * r.lognormvariate(-0.08, 0.4)  # mean c
                    runs.append(Run(f"t{t}", 3, "small", i, True, "done", cost, {}, 1, 1, 0, 0, 0, {}, 0))
            c = compare(runs, "G", "T+", seed=n, samples=300)
            hits += c.low <= 0.3 <= c.high
        self.assertGreater(hits / 200, 0.88)

    def test_nothing_solved(self):
        inf = float("inf")
        self.assertEqual([saving(inf, inf), saving(inf, 1), saving(1, inf), saving(1, 2)], [0, -inf, 1, 0.5])
        c = compare(made({"T+": 10, "G": 10}, {"T+": 1, "G": 0}), "G", "T+")
        self.assertFalse(c.clear)
        str(c)
        self.assertTrue(analysis.decide(made({"T": 1, "T+": 1, "G": 1}, {"T": 0, "T+": 0, "G": 0}))[0].startswith("Stop"))


if __name__ == "__main__":
    unittest.main()
