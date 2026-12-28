"""The four interfaces: same results, all-or-nothing edits, and no crash on bad input."""
import json
import re
import sys
import unittest
from pathlib import Path
from random import Random

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]

from gen import Gen
from heartwood import canon, check, load_text, to_text
from heartwood.graph import to_json
from heartwood.parser import resolve
from heartwood.query import statements
from interfaces import INTERFACES, SAMPLE, Graph, JsonTree, Text, TextPlus, language_guide, manual
from interfaces.json_tree import Reader, Writer

SHOP = {f.stem: f.read_text(encoding="utf-8")
        for f in (Path(__file__).parent.parent / "examples" / "shop").glob("*.hw")}
PARTS = 10


def state(p):
    return {i: json.dumps(to_json(d)) for i, d in p.defs.items()}


def meaning(files):
    p, diags = load_text(files)
    assert not diags, "\n".join(d.render() for d in diags)
    return canon(p, p)


def full_def(session, name, change):
    """What an agent does with J: read a definition, change the tree, send all of it."""
    e = json.loads(session.call("show", {"names": [name]}))
    return {"module": e["module"], "base": e["rev"], "def": change(e["def"])}


class SameResult(unittest.TestCase):
    """One change, made through each interface, must give the same program."""

    def compare(self, files, scripts, tests=None):
        results = {}
        for name, steps in scripts.items():
            s = INTERFACES[name](files)
            for tool, args in steps:
                args = args(s) if callable(args) else args
                out = s.call(tool, args)
                self.assertNotRegex(out, r"^error", f"{name} {tool}")
            self.assertEqual(s.diags(), [], name)
            results[name] = meaning(s.files())
            if tests is not None:
                self.assertRegex(s.call("test", {}), rf"{tests} passed, 0 failed", name)
        self.assertEqual(set(results), {"T", "T+", "J", "G"})
        for name, r in results.items():
            self.assertEqual(r, results["T"], name)

    def test_local_fix(self):
        text = [("replace", {"edits": [{"file": "paging.hw", "old": "return full",
                                        "new": "return if rows % size == 0 { full } else { full + 1 }"}]})]

        def tree(d):
            d[4][1] = ["return", ["if", ["==", ["%", "rows", "size"], 0], "full", ["+", "full", 1]]]
            return d
        self.compare(SAMPLE, {
            "T": text, "T+": text,
            "J": [("put", lambda s: {"definitions": [full_def(s, "paging.page_count", tree)]})],
            "G": [("edit", {"script": "edit d1@r1\nreplace s2: return if rows % size == 0 { full } else { full + 1 }"})],
        }, tests=1)

    def test_signature_change(self):
        """money() gets a currency; its callers pass one."""
        old = "fn money(cents: Int) -> Str {"
        new = "fn money(cents: Int, sign: Str) -> Str {"
        body = ("return str(cents / 100)", "return sign + str(cents / 100)")
        sig = {"file": "orders.hw", "old": old, "new": new}
        use = {"file": "orders.hw", "old": body[0], "new": body[1]}
        test = {"file": "orders.hw", "old": '"5.00 cash', "new": '"$5.00 cash'}
        parse = {"file": "report.hw", "old": 'split(parts[2], ".")', "new": 'split(slice(parts[2], 1, len(parts[2])), ".")'}

        def money(d):
            d[2].append(["sign", "Str"])
            ret = d[4][1]
            left = ret[1][1][1]
            assert left[0] == "call"
            ret[1][1][1] = ["+", "sign", left]
            return d

        def swap(a, b):
            return lambda d: json.loads(json.dumps(d).replace(json.dumps(a)[1:-1] if isinstance(a, list) else a,
                                                              json.dumps(b)[1:-1] if isinstance(b, list) else b))
        self.compare(SHOP, {
            "T": [("replace", {"edits": [sig, use, test, parse,
                                         {"file": "orders.hw", "old": "money(first)", "new": 'money(first, "$")'},
                                         {"file": "report.hw", "old": "orders.money(orders.total(order))",
                                          "new": 'orders.money(orders.total(order), "$")'}]})],
            "T+": [("param_add", {"function": "orders.money", "param": "sign: Str", "value": '"$"'}),
                   ("replace", {"edits": [use, test, parse]})],
            "J": [("put", lambda s: {"definitions": [
                full_def(s, "orders.money", money),
                full_def(s, "orders.describe", swap('["call", "money", "first"]', '["call", "money", "first", ["str", "$"]]')),
                full_def(s, 'orders."payment is described"', swap('"5.00 cash', '"$5.00 cash')),
                full_def(s, "report.line", swap('["call", "orders.total", "order"]]', '["call", "orders.total", "order"], ["str", "$"]]')),
                full_def(s, "report.load_total", swap('["call", "split", ["index", "parts", 2]', '["call", "split", ["call", "slice", '
                         '["index", "parts", 2], 1, ["call", "len", ["index", "parts", 2]]]')),
            ]})],
            "G": [("edit", lambda s: {"script": self.graph_signature(s)})],
        }, tests=4)

    def graph_signature(self, s):
        at = {n: re.match(r"d\d+@r\d+", s.call("show", {"names": [n]}))[0]
              for n in ("orders.money", 'orders."payment is described"', "report.load_total")}
        ret = re.search(r"s(\d+) return str\(cents", s.call("find", {"text": "cents / 100"}).replace("  s", "s"))[1]
        cut = re.search(r"s(\d+) sum = sum \+ \(match", s.call("find", {"text": "sum = sum + (match"}).replace("  s", "s"))[1]
        return f'''param add orders.money sign: Str = "$"
edit {at["orders.money"]}
replace s{ret}: return sign + str(cents / 100) + "." + (if len(rest) == 1 {{ "0" + rest }} else {{ rest }})
edit {at['orders."payment is described"']}
replace s1: assert describe(sample().payment) == "$5.00 cash, then card 7890"
edit {at["report.load_total"]}
replace s{cut}:
  sum = sum + (match parse_int(join(split(slice(parts[2], 1, len(parts[2])), "."), "")) {{
    Some(n) => n
    None => 0
  }})'''

    def test_spreading_change(self):
        """A new enum case has to be handled in describe()."""
        text = [("replace", {"edits": [
            {"file": "orders.hw", "old": "  Split(Int, Payment),\n", "new": "  Split(Int, Payment),\n  Voucher(Str),\n"},
            {"file": "orders.hw", "old": '    Cash => { return "cash" }\n',
             "new": '    Cash => { return "cash" }\n    Voucher(code) => { return "voucher " + code }\n'}]})]

        def enum(d):
            d[2].append(["Voucher", "Str"])
            return d

        def describe(d):
            d[4][0].insert(3, [["case", "Voucher", "code"], [["return", ["+", ["str", "voucher "], "code"]]]])
            return d
        script = """edit orders.Payment@r1
define:
enum Payment
  doc "How an order is paid. Amounts are in cents."
{
  // paid on delivery
  Cash,
  Card(Str),
  Split(Int, Payment),
  Voucher(Str),
}
edit orders.describe@r1
body:
  match payment {
    Cash => { return "cash" }
    Voucher(code) => { return "voucher " + code }
    Card(number) => { return "card " + slice(number, len(number) - 4, len(number)) }
    Split(first, rest) => { return money(first) + " cash, then " + describe(rest) }
  }"""
        self.compare(SHOP, {
            "T": text, "T+": text,
            "J": [("put", lambda s: {"definitions": [full_def(s, "orders.Payment", enum), full_def(s, "orders.describe", describe)]})],
            "G": [("edit", {"script": script})],
        }, tests=4)

    def test_same_message_for_the_same_mistake(self):
        body = "return ful"
        found = {}
        for name, call in {
            "T": ("replace", {"edits": [{"file": "paging.hw", "old": "return full", "new": body}]}),
            "T+": ("replace", {"edits": [{"file": "paging.hw", "old": "return full", "new": body}]}),
            "J": ("put", {"definitions": [{"module": "paging", "base": "r1", "def": [
                "fn", "page_count", [["rows", "Int"], ["size", "Int"]], "Int",
                [["let", "full", ["/", "rows", "size"]], ["return", "ful"]]]}]}),
            "G": ("edit", {"script": f"edit d1@r1\nreplace s2: {body}"}),
        }.items():
            out = INTERFACES[name](SAMPLE).call(*call)
            found[name] = re.search(r"E_NAME.*", out)[0]
        self.assertEqual(set(found.values()), {"E_NAME in page_count: unknown name `ful` [options: full]"})


class Manuals(unittest.TestCase):
    def test_manuals(self):
        for name, cls in INTERFACES.items():
            with self.subTest(name):
                text = manual(cls)
                self.assertNotIn("error:", text)
                self.assertNotRegex(text, r"(?m)^> .*\{", "calls shown as JSON were copied into the arguments")
                self.assertLessEqual(len(text), 6000, "about 1,500 tokens")
                self.assertEqual(len(cls.examples), 2)
                for t in cls.tools():
                    self.assertTrue(t["description"])
                    json.dumps(t)

    def test_language_guide(self):
        code = re.search(r"```text\n(.*?)```", language_guide(), re.S)[1]
        for cls in INTERFACES.values():
            s = cls({"orders": code})
            self.assertEqual(s.diags(), [])
            self.assertEqual(s.call("test", {}), "1 passed, 0 failed")

    def test_every_builtin_is_documented(self):
        from heartwood.builtins import BUILTINS
        for b in BUILTINS:
            self.assertRegex(language_guide(), rf"`{b}\W")

    def test_wrong_calls(self):
        for cls in INTERFACES.values():
            s = cls(SAMPLE)
            self.assertIn("there is no tool", s.call("nope", {}))
            self.assertIn("has no parameter", s.call("test", {"x": 1}))
            self.assertIn("expected form", s.call("test", {"match": 1}))
        self.assertIn("needs `edits`", Text(SAMPLE).call("replace", {}))
        s = Text(SAMPLE)
        self.assertEqual(s.call("read", {"text": "x"}),
                         "error: read needs `file` and has no parameter `text`; it takes `file`, `first` (optional), `last` (optional)")
        self.assertIn("read has no parameter `file_text`;", s.call("read", {"file": "view.hw", "file_text": ""}))
        self.assertIn("expected form", Text(SAMPLE).call("replace", {"edits": [{"file": "a"}]}))


    def test_other_names_for_the_file(self):
        for cls in (c for c in INTERFACES.values() if issubclass(c, Text)):
            s = cls(SAMPLE)
            right = s.call("read", {"file": "view.hw"})
            self.assertFalse(right.startswith("error"))
            for name in ("file_path", "filePath", "file_name", "path"):
                self.assertEqual(s.call("read", {name: "view.hw"}), right)
            # two names for one parameter are not guessed at
            self.assertIn("error:", s.call("read", {"file": "view.hw", "path": "orders.hw"}))
            self.assertIn("error:", s.call("read", {"file_path": "view.hw", "path": "orders.hw"}))
            out = s.call("replace", {"edits": [{"file_path": "view.hw", "old": "page: Int", "new": "page: Int"}]})
            self.assertFalse(out.startswith("error"), out)


class TextTools(unittest.TestCase):
    def test_edits_are_applied_together(self):
        s = Text(SAMPLE)
        out = s.call("replace", {"edits": [{"file": "view.hw", "old": "page: Int", "new": "p: Int"},
                                           {"file": "view.hw", "old": "return", "new": "x"}]})
        self.assertIn("edit 2: the old text occurs 2 times", out)
        self.assertEqual(s.files(), SAMPLE)

    def test_syntax_error_and_recovery(self):
        s = TextPlus(SAMPLE)
        out = s.call("replace", {"edits": [{"file": "view.hw", "old": "return str(page)", "new": "return str(page"}]})
        self.assertIn("view.hw:3:1 E_SYNTAX", out)
        self.assertIn("before the current syntax errors", s.call("callers", {"name": "view.label"}))
        self.assertIn("fix the syntax errors", s.call("rename", {"name": "view.label", "new": "tag"}))
        self.assertIn("fix the errors", s.call("test", {}))
        self.assertEqual(s.call("replace", {"edits": [{"file": "view.hw", "old": "str(page", "new": "str(page)"}]}), "0 errors")
        self.assertEqual(s.files(), SAMPLE)

    def test_files(self):
        s = Text(SAMPLE)
        self.assertIn("unknown function `paging.page_count`", s.call("delete", {"file": "paging.hw"}))
        self.assertEqual(s.call("write", {"file": "paging.hw", "content": SAMPLE["paging"]}), "0 errors")
        self.assertIn("there is no file", s.call("read", {"file": "x.hw"}))
        self.assertEqual(s.call("read", {"file": "view.hw", "first": "2", "last": "2"}), "2   return str(page)")

    def test_refactoring_keeps_other_text(self):
        """Only changed definitions are rewritten; odd layout and comments elsewhere survive."""
        src = {"a": "// top\nfn f( x:Int )->Int {return x}   // tail\n\n\n// about g\nfn g()   { let y = f( 1 ) }\n// end\n",
               "b": "fn h() -> Int {return a.f(2)}\n\nfn odd( )  { }\n"}
        s = TextPlus(src)
        self.assertTrue(s.call("rename", {"name": "a.f", "new": "ff"}).endswith("0 errors"))
        t = s.files()
        for part in ("// top", "// tail", "// about g", "// end", "let y = ff(1)"):
            self.assertIn(part, t["a"])
        self.assertIn("return a.ff(2)", t["b"])
        self.assertIn("fn odd( )  { }\n", t["b"])
        s.call("move", {"name": "a.g", "module": "b"})
        self.assertIn("let y = a.ff(1)", s.files()["b"])
        self.assertNotIn("fn g", s.files()["a"])
        self.assertIn("fn odd( )  { }\n", s.files()["b"])

    def test_refactoring_refuses_new_errors(self):
        s = TextPlus(SAMPLE)
        self.assertIn("still", s.call("param_remove", {"function": "view.label", "param": "page"}) + " still")
        self.assertIn("unknown name `page`", s.call("param_remove", {"function": "view.label", "param": "page"}))
        self.assertIn("already has", s.call("rename", {"name": "view.label", "new": "first"}))
        self.assertIn("not a valid name", s.call("rename", {"name": "view.label", "new": "Label"}))
        self.assertIn("built in", s.call("rename", {"name": "view.label", "new": "len"}))
        self.assertEqual(s.files(), SAMPLE)


class GraphTools(unittest.TestCase):
    def test_show_a_whole_module(self):
        for cls in (Graph, JsonTree):
            g = cls(SHOP)
            ids = [f"d{d.id}" for d in g.program.in_module("orders")]
            self.assertEqual(g.call("show", {"names": ["orders"]}), g.call("show", {"names": ids}), cls)
            self.assertEqual(g.call("show", {"names": ["orders", ids[0]]}), g.call("show", {"names": ids}), cls)
            self.assertIn("the modules are orders, report", g.call("show", {"names": []}))

    def test_fields_and_cases(self):
        g = Graph(SHOP)
        edit = lambda script: g.call("edit", {"script": script})
        before = {m.name: m.id for m in g.program.index()["orders", False, "Payment"].members}
        self.assertIn("missing cases: Voucher", edit("member add orders.Payment Voucher(Str)"))
        self.assertIn("orders.Payment (enum) has no statements; use `member add`", edit("edit orders.Payment@r1\nreplace s1: Cash"))
        out = edit("member add orders.Payment Voucher(Str)\nedit orders.describe@r1\nbody: return \"?\"")
        self.assertTrue(out.endswith("0 errors"), out)
        self.assertIn("  Voucher(Str),", out)
        after = {m.name: m.id for m in g.program.index()["orders", False, "Payment"].members}
        self.assertEqual({k: v for k, v in after.items() if k != "Voucher"}, before)
        self.assertNotIn(after["Voucher"], before.values())
        # an ID is not used again, so nothing can point at the wrong case
        self.assertTrue(edit("member remove orders.Payment.Voucher").endswith("0 errors"))
        self.assertTrue(edit("member add orders.Payment Coin").endswith("0 errors"))
        self.assertNotIn(g.program.index()["orders", False, "Payment"].members[-1].id, after.values())
        self.assertIn("  Coin(Int),", edit("member change orders.Payment Coin(Int)"))
        self.assertIn("E_TYPE", edit("member change orders.Order id: Str"))
        for script, why in [("member add orders.Line qty: Int", "already has"), ("member change orders.Line x: Int", "no member `x`"),
                            ("member add orders.total x: Int", "not a record or enum"), ("member add orders.Line X", "E_SYNTAX"),
                            ("member remove orders.Line", "name a field or case"), ("member add orders.Line x: Nope", "Nope")]:
            self.assertIn(why, edit(script))

    def test_an_edit_shows_the_current_state(self):
        g = Graph(SHOP)
        g.call("edit", {"script": "edit orders.total@r1\nreplace s2: return sum"})
        out = g.call("edit", {"script": "edit orders.total@r2\ninsert start: let unused = 1"})
        self.assertIn(g.call("show", {"names": ["orders.total"]}), out)

    def edit(self, s, script):
        return s.call("edit", {"script": script})

    def test_rejected_edits_leave_no_trace(self):
        for script, part in [
            ("edit d1@r1\nreplace s2: return x", "unknown name `x`"),
            ("rename view.label tag\nedit d1@r1\ndelete s2", "can reach its end"),
            ("drop view.label", "unknown function `label`"),
            ("add new: fn f() {}\nedit d1@r1\nbody: return nope()", "unknown function"),
            ("param remove view.label page", "unknown name `page`"),
            ("signature: fn x()", "needs an `edit"),
            ("edit d1\ndelete s1", "say which revision"),
            ("edit d1@r7\ndelete s1", "stale"),
            ("edit d1@r1\ndelete s99", "no statement s99"),
            ("edit d1@r1\nreplace s2: return (1", "E_SYNTAX in `replace s2`, line 1:11"),
            ("edit d1@r1\ninsert after s1:", "at least one statement"),
            ("return 1", "expected an operation"),
            ("replace 2: x", "not a valid form of `replace`"),
            ("", "empty"),
            ("param add view.label n: Int = page", "cannot use local names"),
            ("add paging: fn page_count() {}", "already has"),
            ("rename paging.page_count", "not a valid form of `rename`"),
            ("effects paging.page_count { Magic }", "the effects are"),
        ]:
            with self.subTest(script):
                s = Graph(SAMPLE)
                before = state(s.program), s.program.next_id
                out = self.edit(s, script)
                self.assertTrue(out.startswith("error:"), out)
                self.assertIn(part, out)
                self.assertEqual((state(s.program), s.program.next_id), before)
                # the cache still tells the truth
                self.assertEqual(check(s.program, s.cache), [])
                self.assertEqual(s.call("test", {}), "FAIL paging.\"pages\"\n  T_ASSERT: assertion failed: 2 == 3 is false\n"
                                 "  at paging.\"pages\" s2\n0 passed, 1 failed")

    def test_operations(self):
        s = Graph(SAMPLE)
        out = self.edit(s, """add paging:
record Page {
  body: Str,
  rows: Int,
}
fn empty() -> Page { return Page { body: "", count: 0 } }
edit paging.page_count@r1
insert start: // guard
  assert size > 0
insert before s2:
  let more = rows % size
replace s2: return full + min(more, 1)
rename paging.Page.rows count
doc view.first "The first label."
move view.first paging
""")
        self.assertTrue(out.endswith("0 errors"), out)
        text = s.files()
        self.assertIn("  // guard\n  assert size > 0\n  let full = rows / size\n  let more = rows % size\n  return full + min(more, 1)\n", text["paging"])
        self.assertIn("Page { body: \"\", count: 0 }", text["paging"])
        self.assertIn('doc "The first label."', text["paging"])
        self.assertIn("return view.label(1, page_count(rows, 25))", text["paging"])
        self.assertNotIn("first", text["view"])
        self.assertIn("1 passed", s.call("test", {}))
        self.assertTrue(self.edit(s, "effects view.label { Out }\nparam add view.label x: Int = 1").startswith("error"))
        out = self.edit(s, "param add view.label x: Int = 1 + 1")
        self.assertIn("also changed: ", out)
        self.assertIn("view.label(1, page_count(rows, 25), 1 + 1)", s.files()["paging"])
        self.edit(s, "param remove view.label x")
        self.assertIn("view.label(1, page_count(rows, 25))", s.files()["paging"])

    def test_handles_are_stable_and_never_reused(self):
        s = Graph({"m": "fn f() {\n  let a = 1\n  let b = 2\n  let c = 3\n}\n"})
        self.edit(s, "edit m.f@r1\ndelete s2")
        out = self.edit(s, "edit m.f@r2\ninsert after s1: let d = 4")
        self.assertIn("s4   let d = 4", out)
        self.assertEqual(re.findall(r"^s(\d+)", s.call("show", {"names": ["m.f"]}), re.M), ["1", "4", "3"])
        self.assertIn("stale: m.f is now d1@r3", self.edit(s, "edit m.f@r2\ndelete s1"))

    def test_holes_are_accepted(self):
        s = Graph(SAMPLE)
        out = self.edit(s, "add view: fn later() -> Int { return ?todo }")
        self.assertIn("HOLE", out)
        self.assertTrue(out.endswith("0 errors, 1 holes"))

    def test_effects_guard_param_remove(self):
        src = {"m": "fn f(x: Int) {}\nfn g() uses { Clock } { f(now()) }\n"}
        self.assertIn("value with effects", self.edit(Graph(src), "param remove m.f x"))
        self.assertIn("value with effects", TextPlus(src).call("param_remove", {"function": "m.f", "param": "x"}))

    def test_queries(self):
        s = Graph(SHOP)
        self.assertIn("sum = sum + line.qty * line.price", s.call("callers", {"name": "orders.Line.qty"}))
        self.assertIn("Order {", s.call("callers", {"name": "orders.Line"}) + s.call("sig", {"names": ["orders.Order"]}))
        self.assertIn("orders: record Order", s.call("uses", {"name": "report.line"}))
        self.assertIn("similar: orders.total", s.call("show", {"names": ["report.total"]}))
        self.assertIn('return "cash"', s.call("find", {"text": '"cash"'}))
        for cls in (Graph, TextPlus, JsonTree):
            s = cls(SHOP)
            for d in s.program.defs.values():
                n = d.qname
                for t in ("show", "sig"):
                    self.assertFalse(s.call(t, {"names": [n]}).startswith("error"), (cls, t, n))
                for t in ("callers", "uses"):
                    self.assertFalse(s.call(t, {"name": n}).startswith("error"), (cls, t, n))
            self.assertIn("orders", s.call("list", {}))
            self.assertIn("total", s.call("list", {"module": "orders"}))


class JsonTools(unittest.TestCase):
    def test_messages(self):
        s = JsonTree(SAMPLE)
        put = lambda d, **kw: s.call("put", {"definitions": [{"module": "view", "def": d, **kw}]})
        for d, part in [
            (["fn", "f", [], "Unit", [["let", "x", "hello world"]]], 'at [4][0][2]: "hello world" is not a valid name here; write text as ["str"'),
            (["fn", "f", [], "Unit", [["foo"]]], "at [4][0]: unknown statement `foo`"),
            (["fn", "f", [], "Unit", [["let", "x", ["+", 1]]]], 'expected ["+", LEFT, RIGHT]'),
            (["fn", "f", [], "Lst<Int", []], "at [3]"),
            (["fn", "f", [], "Unit", [["let", "x", 1.5]]], "whole numbers"),
            (["thing", "f"], "unknown definition `thing`"),
            (["fn", "label", [], "Unit", []], "say which revision"),
            (["fn", "f", [], "Unit", [["let", "x", "y"]]], 'unknown name `y`\n    ["let","x","y"]'),
        ]:
            self.assertIn(part, put(d))
        self.assertIn("stale", put(["fn", "label", [], "Unit", []], base="r9"))
        self.assertIn("leave out `base`", put(["fn", "new", [], "Unit", []], base="r1"))
        self.assertIn("unknown function", s.call("put", {"definitions": [], "drop": ["view.label"]}))
        self.assertIn("dropped: view.first", s.call("put", {"definitions": [], "drop": ["view.first"]}))


class Random_(unittest.TestCase):
    """Properties over random programs. Each is split into PARTS tests that can run at once."""

    def json_round_trip(self, part):
        for seed in range(part, 200, PARTS):
            p = Gen(seed, messy=seed // PARTS % 2 == 0).program()
            q, _ = load_text(to_text(p))
            for d in p.defs.values():
                tree = json.loads(json.dumps(Writer(p, d.module).definition(d)))
                new = Reader(d.module).definition(tree)
                resolve(q, d.module, new)
                self.assertEqual(canon(q, new), canon(p, d), (seed, d.name))
                break_ = Random(seed)
                self.assertIsNone(self.damage(tree, d.module, break_))

    def damage(self, tree, module, r):
        """A damaged tree is refused with a message, or read as something else; never a crash."""
        from heartwood.query import EditError
        for _ in range(8):
            t = json.loads(json.dumps(tree))
            at = t
            while True:
                i = r.randrange(len(at))
                if isinstance(at[i], list) and at[i] and r.random() < 0.8:
                    at = at[i]
                    continue
                at[i] = r.choice([None, 1, -3, 1.5, "x", "X", "", "a b", [], {}, ["str"], ["let"], ["+", 1], True])
                break
            try:
                Reader(module).definition(t)
            except EditError:
                pass

    def self_replacement(self, part):
        """Replacing any statement by its own text, in a script, changes nothing."""
        from heartwood.printer import Printer
        for seed in range(part, 60, PARTS):
            s = Graph(to_text(Gen(seed).program()))
            want = canon(s.program, s.program)
            for did in list(s.program.defs):
                d = s.program.defs[did]
                for h in [x.h for x in statements(d)][:4]:
                    d = s.program.defs[did]
                    x = next((x for x in statements(d) if x.h == h), None)
                    if x is None:
                        continue  # was nested in one replaced before
                    code = Printer(s.program, d.module).stmt(x, 1)
                    out = s.call("edit", {"script": f"edit d{did}@r{d.rev}\nreplace s{h}:\n{code}"})
                    self.assertTrue(out.endswith("0 errors"), out)
            self.assertEqual(canon(s.program, s.program), want, seed)

    def refactoring(self, part):
        """T+ and G agree on random renames, moves and parameter changes, and both stay valid."""
        accepted = 0
        for seed in range(part, 60, PARTS):
            r = Random(seed)
            files = to_text(Gen(seed).program())
            g, t = Graph(files), TextPlus(files)
            for step in range(6):
                d = r.choice([d for d in g.program.defs.values() if d.kind != "test"])
                k = r.choice(["rename", "move", "member", "param_add", "param_remove"])
                new = f"{'z' if d.kind == 'fn' else 'Z'}{step}"
                if k == "member" and d.members:
                    m = r.choice(d.members).name
                    a = {"name": f"{d.qname}.{m}", "new": f"{'z' if d.kind == 'record' else 'Z'}{step}"}
                    calls = ("rename", a, f"rename {a['name']} {a['new']}")
                elif k == "move":
                    a = {"name": d.qname, "module": r.choice("abc")}
                    calls = (k, a, f"move {d.qname} {a['module']}")
                elif k == "param_add" and d.kind == "fn":
                    a = {"function": d.qname, "param": f"z{step}: List<Int>", "value": "[1, 2]"}
                    calls = (k, a, f"param add {d.qname} z{step}: List<Int> = [1, 2]")
                elif k == "param_remove" and d.params:
                    a = {"function": d.qname, "param": r.choice(d.params).name}
                    calls = (k, a, f"param remove {d.qname} {a['param']}")
                else:
                    a = {"name": d.qname, "new": new}
                    calls = ("rename", a, f"rename {d.qname} {new}")
                one, two = t.call(calls[0], calls[1]), g.call("edit", {"script": calls[2]})
                self.assertEqual(one.startswith("error"), two.startswith("error"), (seed, calls, one, two))
                accepted += not two.startswith("error")
                self.assertEqual({m: sorted(map(repr, x)) for m, x in meaning(t.files()).items()},
                                 {m: sorted(map(repr, x)) for m, x in meaning(g.files()).items()}, (seed, calls))
                self.assertEqual(t.diags(), [])
                self.assertEqual(check(g.program), [])
        self.assertGreater(accepted, 10, "too few accepted changes to mean anything")

    def damaged_scripts(self, part):
        """Random damage to scripts: the reply is text, and the program stays valid."""
        accepted = 0
        base = ["edit d1@r1", "replace s1: let q = 1", "insert after s2:", "  let w = [1,", "  2]", "delete s1..s2",
                "add c: fn n() -> Int { return 1 }", "rename a.x y", "body:", "  return 1", "param add c.n k: Int = 2", "drop c.n",
                "define: fn n() {}", "signature: fn n(a: Int)", 'doc c.n "x"', "effects c.n { Out }", "move c.n a"]
        for seed in range(part, 80, PARTS):
            r = Random(seed)
            s = Graph(to_text(Gen(seed).program()))
            for _ in range(25):
                if r.random() < 0.6:  # a script that makes sense, with fresh names
                    n, d = f"n{r.randrange(10**6)}", r.choice([d for d in s.program.defs.values() if d.kind == "fn"])
                    good = [f"edit d{d.id}@r{d.rev}\ninsert start: let {n} = 1", f"add c:\n  fn {n}(a: Int) -> Int {{ return a }}",
                            f"rename d{d.id} {n}", f'doc d{d.id} "about {n}"', f"move d{d.id} c", f"param add d{d.id} {n}: Int = 2"]
                    script = "\n".join(r.sample(good, r.randrange(1, 4)))
                else:
                    script = "\n".join(r.choice(base) for _ in range(r.randrange(1, 6)))
                script = re.sub(r"d1@r1", lambda _: (lambda d: f"d{d.id}@r{d.rev}")(r.choice(list(s.program.defs.values()))), script)
                i = r.randrange(len(script))
                if r.random() < 0.5:
                    script = script[:i] + r.choice(["", " ", "\n", "{", '"', "s", "@"]) + script[i + r.randrange(3):]
                before = state(s.program)
                if s.call("edit", {"script": script}).startswith("error"):
                    self.assertEqual(state(s.program), before, script)
                else:
                    accepted += 1
            q, diags = load_text(s.files())
            self.assertEqual([d.render(q) for d in diags + check(q)], [])
            self.assertEqual(check(s.program), [])
            self.assertEqual(canon(q, q), canon(s.program, s.program))
        self.assertGreater(accepted, 10, "too few accepted scripts to mean anything")


for _n in ("json_round_trip", "self_replacement", "refactoring", "damaged_scripts"):
    for _i in range(PARTS):
        setattr(Random_, f"test_{_n}_{_i}", lambda self, n=_n, i=_i: getattr(self, n)(i))


if __name__ == "__main__":
    unittest.main()
