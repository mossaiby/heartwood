"""python -m unittest discover tests"""
import copy
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]

from gen import Gen
from heartwood import CheckCache, Interp, Store, Trap, World, canon, check, load_text, run_tests, to_text
from heartwood.graph import NODE_TYPES, STR, UNIT, Ty, from_json, to_json, walk
from heartwood.parser import SyntaxErr, lex

SHOP = {f.stem: f.read_text(encoding="utf-8")
        for f in (Path(__file__).parent.parent / "examples" / "shop").glob("*.hw")}
ROUNDS, PARTS = 400, 10  # random programs per property, and how many tests share them


def load(src, prev=None):
    p, diags = load_text(src if isinstance(src, dict) else {"m": src}, prev)
    if diags:
        raise AssertionError("\n".join(d.render() for d in diags))
    return p


def fn(body, sig="fn f()"):
    return f"{sig} {{\n{body}\n}}\n"


class RoundTrip(unittest.TestCase):
    def assert_round_trip(self, p):
        text = to_text(p)
        q = load(text)
        self.assertEqual(canon(q, q), canon(p, p))
        self.assertEqual(to_text(q), text)

    def random_programs(self, part):
        seen = set()
        for seed in range(part, ROUNDS, PARTS):
            with self.subTest(seed=seed):
                p = Gen(seed, messy=seed // PARTS % 2 == 0).program()
                seen |= {type(n).__name__ for d in p.defs.values() for n in walk(d)}
                self.assert_round_trip(p)
        self.assertEqual(set(NODE_TYPES) - seen, {"Stmt"}, "the generator misses some node types")

    def test_sample(self):
        self.assert_round_trip(load(SHOP))

    def test_json(self):
        for seed in range(50):
            p = Gen(seed, messy=True).program()
            for d in p.defs.values():
                self.assertEqual(from_json(json.loads(json.dumps(to_json(d)))), d)

    def test_no_comment_is_lost(self):
        src = """// c1
fn f(a: Int, // c2
  b: Int) -> Int { // c3
  // c4
  if a == 1 { // c5
    // c6
  } // c7
  else { // c8
    return b // c9
  }
  let x = [ // c10
    1, // c11
    // c12
  ]
  match a {
    // c13
    1 => { return 1 } // c14
    _ => { return 2 }
    // c15
  }
  // c16
}
// c17
record R { // c18
  // c19
  a: Int, // c20
}
// c21
"""
        p = load(src)
        text = to_text(p)["m"]
        for i in range(1, 22):
            self.assertRegex(text, rf"// c{i}\n")
        self.assert_round_trip(p)

    def test_layout(self):
        for a, b in [
            ("let x = 1 +\n 2", "let x = 1 + 2"),
            ("let x = 1\n + 2", "let x = 1 + 2"),
            ("let x = (1\n - 2)", "let x = 1 - 2"),
            ("let x = 1 - (2 - 3) * -4", "let x = 1 - (2 - 3) * -4"),
            ("let x = (true || false) && !(1 < 2)", "let x = (true || false) && !(1 < 2)"),
            ("while R { a: 1 } == r {}".replace("R { a: 1 }", "(R { a: 1 })"), "while (R { a: 1 }) == r {\n  }"),
            ("if f(R { a: 1 }) {}", "if f(R { a: 1 }) {\n  }"),
            ("let x = -9223372036854775808", "let x = -9223372036854775808"),
            ("let x = (if a { 1 } else { 2 }) + 1", "let x = (if a { 1 } else { 2 }) + 1"),
            ("let x = -(-(y))", "let x = --y"),
        ]:
            self.assertIn("\n  " + b + "\n}", to_text(load(fn(a)))["m"])


class Syntax(unittest.TestCase):
    def test_errors(self):
        for body, part in [
            ("x += 1", "write `x = x + ...`"), ("let x = 1 < 2 < 3", "chained"), ("1 + 2", "does nothing"),
            ("let x = a.b.c(1)", "only a function name"), ("let x = if a { 1 }", "both branches"),
            ("let x = 1 let y = 2", "new line"), ("let x = 9223372036854775808", "64 bits"),
            ('let x = "abc', "unterminated"), ("let x = @", "unexpected character"), ("let x =", "expected an expression"),
            ('let x = "\\q"', "unknown escape"), ("let x", "expected `=`"),
        ]:
            with self.subTest(body):
                p, diags = load_text({"m": fn(body)})
                self.assertIsNone(p)
                self.assertIn(part, diags[0].msg)
                self.assertEqual(diags[0].module, "m")

    def test_recovers_at_next_definition(self):
        _, diags = load_text({"m": "fn a( {\n}\nfn b() {\n  let\n}\nfn c() {}\nrecord D\nfn e() { 1 }\n"})
        self.assertEqual([d.line for d in diags], [1, 5, 8, 8])

    def test_truncated_text_never_crashes(self):
        src = SHOP["orders"]
        for i in range(0, len(src), 3):
            load_text({"m": src[:i]})
        toks = src.split(" ")
        for i in range(len(toks)):
            load_text({"m": " ".join(toks[:i] + toks[i + 1:])})

    def test_strings(self):
        self.assertEqual(lex(r'"a\n\"\\\u{e9}"')[0].v, 'a\n"\\é')
        with self.assertRaises(SyntaxErr):
            lex(r'"\u{d800}"')


class Checks(unittest.TestCase):
    PRE = """record R { a: Int, b: Str }
enum E { X, Y(Int) }
const K: Int = 3
fn g(n: Int) -> Int { return n }
fn say() uses { Out } { print("x") }
"""

    def codes(self, src):
        p = load(self.PRE + src)
        return [d.code for d in check(p)], check(p)

    def test_bodies(self):
        cases = [
            ("let x = 1\n let y: Str = \"a\" + str(x)", []),
            ("let x = y", ["E_NAME"]),
            ("let x: Str = 1", ["E_TYPE"]),
            ("let x = 1 + \"a\"", ["E_TYPE"]),
            ("let x = g(1, 2)", ["E_ARGS"]),
            ("let x = g(\"a\")", ["E_TYPE"]),
            ("let x = h(1)", ["E_NAME"]),
            ("let x = R { a: 1 }", ["E_FIELD"]),
            ("let x = R { a: 1, b: \"\", c: 2 }", ["E_FIELD"]),
            ("let x = R { a: 1, b: \"\", a: 2 }", ["E_FIELD"]),
            ("let r = R { a: 1, b: \"\" }\n let x = r.z", ["E_FIELD"]),
            ("let x = E.Z", ["E_CASE"]),
            ("let x = E.Y", ["E_ARGS"]),
            ("let x = E.Y(true)", ["E_TYPE"]),
            ("print(\"a\")", ["E_EFFECT"]),
            ("say()", ["E_EFFECT"]),
            ("g(1)", ["E_UNUSED"]),
            ("let _ = g(1)", []),
            ("let x = 1\n let x = 2", ["E_SHADOW"]),
            ("if true { let x = 1 } else { let x = \"a\" }", []),
            ("let x = 1\n x = 2", ["E_ASSIGN"]),
            ("var x = 1\n x = \"a\"", ["E_TYPE"]),
            ("var r = R { a: 1, b: \"\" }\n r.a = 2", []),
            ("var r = R { a: 1, b: \"\" }\n r.a = \"\"", ["E_TYPE"]),
            ("let xs = []", ["E_INFER"]),
            ("let xs = None", ["E_INFER"]),
            ("var xs: List<Int> = []\n xs = push(xs, 1)", []),
            ("let xs = push([], 1)\n let y: List<Str> = xs", ["E_TYPE"]),
            ("let xs = [[], [1]]\n let y: List<List<Int>> = xs", []),
            ("let xs = [1, \"a\"]", ["E_TYPE"]),
            ("let b = contains([1], \"a\")", ["E_TYPE"]),
            ("let b = len(1)", ["E_TYPE"]),
            ("for i in 3 {}", ["E_TYPE"]),
            ("while 1 {}", ["E_TYPE"]),
            ("match E.X { X => {} }", ["E_MATCH"]),
            ("match E.X { X => {} Y(n) => {} }", []),
            ("match E.X { E.X => {} m.E.Y(n) => {} }", []),
            ("match E.X { X => {} Y => {} }", ["E_ARGS"]),
            ("match E.X { X => {} Q => {} _ => {} }", ["E_CASE"]),
            ("match E.X { X => {} X => {} _ => {} }", ["E_MATCH"]),
            ("match E.X { X => {} Y(_) => {} _ => {} }", ["E_MATCH"]),
            ("match 1 { 1 => {} }", ["E_MATCH"]),
            ("match 1 { \"a\" => {} _ => {} }", ["E_MATCH"]),
            ("match true { true => {} false => {} }", []),
            ("let s: Str = match Some(1) { Some(n) => str(n), None => \"\" }", []),
            ("let s = match 1 { 1 => 2, _ => \"\" }", ["E_TYPE"]),
            ("return 1", ["E_RETURN"]),
            ("let x: Q = 1", ["E_NAME"]),
            ("let x: List<Q> = []", ["E_NAME"]),
            ("let x = say()", ["E_TYPE", "E_EFFECT"]),
            ("let s = printed()", ["E_EFFECT", "E_TEST_ONLY"]),
            ("let x: Int = ?todo", ["HOLE"]),
            ("let x = len(?todo) + slice(?a, 0, 1)", ["HOLE", "HOLE"]),
            ("let x = \"abc\"[0]", ["E_TYPE"]),
            ("let x = K.a", ["E_FIELD"]),
        ]
        for body, want in cases:
            with self.subTest(body):
                got, diags = self.codes(fn(body))
                self.assertEqual(sorted(got), sorted(want), [d.render() for d in diags])

    def test_definitions(self):
        cases = [
            ("fn f() -> Int {}", ["E_RETURN"]),
            ("fn f() -> Int { while true {} }", []),
            ("fn f(a: Int) -> Int { if a == 1 { return 1 } else { return 2 } }", []),
            ("fn f(a: Int) -> Int { if a == 1 { return 1 } }", ["E_RETURN"]),
            ("fn f(a: Int, a: Int) {}", ["E_SHADOW"]),
            ("fn g() {}", ["E_DUP"]),
            ("fn len() {}", ["E_DUP"]),
            ("record S { a: Int, a: Int }", ["E_DUP"]),
            ("const A: Int = B\nconst B: Int = A", ["E_CYCLE"]),
            ("const A: Int = g(1)", ["E_CONST"]),
            ("const A: Int = now()", ["E_EFFECT"]),
            ("const A: Int = K + len(\"ab\")", []),
            ("test \"t\" { print(\"a\")\n say()\n assert printed() == \"a\\nx\\n\" }", []),
        ]
        for src, want in cases:
            with self.subTest(src):
                got, diags = self.codes(src)
                self.assertEqual(sorted(got), sorted(want), [d.render() for d in diags])

    def test_messages_help(self):
        def first(body):
            p = load(self.PRE + fn(body))
            d = check(p)[0]
            return d.render(p), d.render(p, by="graph")
        text, graph = first("let total = 1\n let x = totl")
        self.assertEqual(text, "m.hw:8:10 E_NAME in f: unknown name `totl` [options: total]")
        self.assertEqual(graph, "d6@r1 s2 E_NAME in f: unknown name `totl` [options: total]")
        self.assertIn("[expected: Str]", first("let x: Str = 1")[0])
        self.assertIn("options: uses { Out }", first("say()")[0])
        self.assertIn("write `len(xs, ...)`", first("let xs = [1]\n let n = xs.len()")[0])


class Incremental(unittest.TestCase):
    def names(self, p, cache):
        return sorted(p.defs[i].name for i in cache.checked)

    def recheck(self, module, old, new):
        cache = CheckCache()
        p = load(SHOP)
        self.assertEqual(check(p, cache), [])
        self.assertEqual(len(cache.checked), len(p.defs))
        files = dict(SHOP)
        self.assertIn(old, files[module])
        files[module] = files[module].replace(old, new)
        q, _ = load_text(files, p, SHOP)
        diags = check(q, cache)
        self.assertEqual([d.render(q) for d in diags], [d.render(q) for d in check(q)])
        return q, self.names(q, cache), diags

    def test_nothing_changed(self):
        self.assertEqual(self.recheck("orders", "\nfn total", "\n\n\nfn total")[1], [])

    def test_body(self):
        self.assertEqual(self.recheck("orders", "sum * discount", "discount")[1], ["total"])

    def test_signature(self):
        q, names, diags = self.recheck("orders", "fn money(cents: Int)", "fn money(cents: Int, sign: Str)")
        self.assertEqual(names, ["describe", "line", "money"])
        self.assertEqual({d.code for d in diags}, {"E_ARGS"})

    def test_effects(self):
        _, names, diags = self.recheck("orders", "fn total(order: Order) -> Int", "fn total(order: Order) -> Int uses { Out }")
        self.assertEqual(names, ["line", "total", "total applies the coupon"])
        self.assertEqual([d.code for d in diags], ["E_EFFECT"])

    def test_record_reached_only_through_a_field(self):
        # subtotal never names Line, but reads its fields
        _, names, diags = self.recheck("orders", "  qty: Int,", "  qty: Str,")
        self.assertIn("subtotal", names)
        self.assertNotIn("money", names)
        self.assertIn("E_TYPE", {d.code for d in diags})

    def test_removed_definition(self):
        _, names, diags = self.recheck("orders", "fn money(", "fn cash(")
        self.assertIn("line", names)
        self.assertEqual({d.code for d in diags}, {"E_NAME"})

    def test_kind_changed_under_the_same_name(self):
        _, _, diags = self.recheck("orders", "record Line {\n  item: Str,\n  qty: Int,\n  price: Int,\n}", "enum Line { A }")
        self.assertIn("is a enum, not a record", " ".join(d.msg for d in diags))

    def test_revisions_and_ids(self):
        p = load(SHOP)
        ids = {d.qname: d.id for d in p.defs.values()}
        q = load({**SHOP, "orders": SHOP["orders"].replace("full + 1", "full + 2")}, p)
        self.assertEqual({d.qname: d.id for d in q.defs.values()}, ids)
        self.assertEqual([d.name for d in q.defs.values() if d.rev == 2], ["page_count"])

    def test_rename_in_the_graph(self):
        """A rename changes one record, checks one definition, and shows up everywhere."""
        cache = CheckCache()
        p = load(SHOP)
        check(p, cache)
        d = p.find("orders.Line")
        d.members[1].name, d.rev = "count", d.rev + 1
        d2 = p.find("orders.money")
        d2.name, d2.rev = "as_money", d2.rev + 1
        self.assertEqual(check(p, cache), [])
        self.assertEqual(self.names(p, cache), ["Line", "as_money"])
        text = to_text(p)
        self.assertIn("line.count * line.price", text["orders"])
        self.assertIn("orders.as_money(orders.total(order))", text["report"])
        q = load(text)
        self.assertEqual(check(q), [])
        self.assertTrue(all(r.ok for r in run_tests(q)))

    def random_edits_agree_with_a_full_check(self, part):
        for seed in range(part, 60, PARTS):
            files = to_text(Gen(seed).program())
            cache = CheckCache()
            p = load(files)
            check(p, cache)
            for old, new in [("Int", "Str"), ("true", "false"), ("fn_", "gn_"), ("Out", "Fs"), ("Str", "Int")]:
                i = files["a"].find(old, (seed * 97) % (len(files["a"]) + 1)) if "a" in files else -1
                if i < 0:
                    continue
                before = files
                files = {**files, "a": files["a"][:i] + new + files["a"][i + len(old):]}
                q, errs = load_text(files, p, before)
                if errs:
                    break
                p = q
                fresh = load(files)
                self.assertEqual([d.render(p) for d in check(p, cache)], [d.render(fresh) for d in check(fresh)], seed)


class Running(unittest.TestCase):
    def run_fn(self, src, *args, **kw):
        p = load(src)
        self.assertEqual([d.render(p) for d in check(p)], [])
        return Interp(p, **kw).run(p.find("m.f").id, list(args))

    def value(self, expr, ty="Int"):
        return self.run_fn(f"fn f() -> {ty} {{ return {expr} }}")

    def trap(self, src, **kw):
        with self.assertRaises(Trap) as c:
            self.run_fn(src, **kw)
        return c.exception.code

    def test_sample(self):
        p = load(SHOP)
        self.assertEqual(check(p), [])
        results = run_tests(p)
        self.assertEqual([r for r in results if not r.ok], [])
        self.assertEqual(len(results), 4)

    def test_values(self):
        for e, want in [("7 / 2", 3), ("-7 / 2", -3), ("-7 % 2", -1), ("7 % -2", 1), ("1 - 2 - 3", -4),
                        ("2 + 3 * 4", 14), ("abs(-3)", 3), ("len(range(2, 5))", 3), ("range(5, 2) == [] && true", True)]:
            self.assertEqual(self.value(e, "Bool" if want is True else "Int"), want, e)
        for e, want in [('upper("a") + str(true)', "Atrue"), ('join(sort(split("b,a", ",")), "-")', "a-b"),
                        ('slice("hello", 1, 3)', "el")]:
            self.assertEqual(self.value(e, "Str"), want, e)
        for e, want in [('parse_int("-12")', ("Some", -12)), ('parse_int("1 ")', ("None",)), ('parse_int("")', ("None",)),
                        ('parse_int("9223372036854775808")', ("None",)), ('find("abc", "c")', ("Some", 2))]:
            self.assertEqual(self.value(e, "Option<Int>"), want, e)
        self.assertEqual(self.value("false && 1 / 0 == 0", "Bool"), False)

    def test_values_are_not_shared(self):
        src = """record R { xs: List<Int> }
fn f() -> List<Int> {
  let a = R { xs: [1, 2] }
  var b = a
  b.xs[0] = 9
  return concat(a.xs, b.xs)
}"""
        self.assertEqual(self.run_fn(src), [1, 2, 9, 2])

    def test_traps(self):
        body = lambda s: fn(s)
        for s, code in [
            ("let x = 1 / 0", "T_DIV"), ("let x = [1][1]", "T_INDEX"), ("let x = [1][-1]", "T_INDEX"),
            ('let x = slice("a", 0, 2)', "T_INDEX"), ("assert 1 == 2", "T_ASSERT"),
            ("let x = 9223372036854775807 + 1", "T_OVERFLOW"), ("let x = -9223372036854775808 / -1", "T_OVERFLOW"),
            ("while true {}", "T_FUEL"), ("f()", "T_STACK"), ('let x = split("a", "")', "T_ARG"),
            ("let x = range(0, 1000000000000)", "T_SIZE"),
            ('var s = "ab"\n while true { s = s + s }', "T_SIZE"),
        ]:
            self.assertEqual(self.trap(body(s), fuel=3_000_000), code, s)

    def test_hole_traps_only_when_reached(self):
        p = load("fn f(b: Bool) -> Int { return if b { ?later } else { 1 } }")
        self.assertEqual([d.code for d in check(p)], ["HOLE"])
        self.assertEqual(Interp(p).run(1, [False]), 1)
        with self.assertRaises(Trap) as c:
            Interp(p).run(1, [True])
        self.assertEqual(c.exception.code, "T_HOLE")

    def test_deep_nesting(self):
        src = "enum L { End, Cons(Int, L) }\n" + fn(
            "var a = L.End\n var b = L.End\n for i in range(0, 200000) { a = L.Cons(i, a)\n b = L.Cons(i, b) }\n return a == b",
            "fn f() -> Bool")
        self.assertIs(self.run_fn(src), True)
        rec = "fn f(n: Int) -> Int { if n == 0 { return 0 } else { return 1 + (if true { f(n - 1) } else { 0 }) } }"
        self.assertEqual(self.run_fn(rec, 1900), 1900)

    def test_code_on_values_that_cannot_exist(self):
        src = "record R { a: Int }\n" + fn(
            "for r in [] { let x: Int = r.a\n let y: Int = r[0] }\n return match None { Some(r) => r.a, None => 5 }",
            "fn f() -> Int")
        self.assertEqual(self.run_fn(src), 5)

    def test_failure_report(self):
        p = load("fn f(n: Int) { assert n < 2 }\ntest \"t\" {\n f(1)\n f(5) }")
        self.assertEqual(check(p), [])
        r = run_tests(p)[0]
        self.assertEqual((r.code, r.msg), ("T_ASSERT", "assertion failed: 5 < 2 is false"))
        self.assertEqual(r.trace, ["m.f s1", 'm."t" s2'])

    def checked_programs_never_crash(self, part):
        """Any run of a checked program ends in a value of the declared type, or a Trap."""
        done = 0
        for seed in range(part, ROUNDS, PARTS):
            with self.subTest(seed=seed):
                g = Gen(seed)
                p = g.program()
                self.assertEqual([d.render(p) for d in check(p)], [])
                g.vars, g.d = [], None
                for d in list(p.defs.values()):
                    if d.kind not in ("fn", "test"):
                        continue
                    vm = Interp(p, World(), fuel=20_000)
                    try:
                        args = [vm.expr(d, self.bound(p, g.leaf(q.ty)))({}) for q in d.params]
                        v = vm.run(d.id, args)
                    except Trap:
                        continue
                    done += 1
                    self.assertTrue(self.fits(p, v, d.ret), (d.name, v))
        self.assertGreater(done, ROUNDS // PARTS, "too few runs finished to mean anything")

    def bound(self, p, e):
        """Bind field and case names, as the checker does."""
        for n in walk(e):
            if type(n).__name__ in ("CaseE", "RecordE"):
                ids = {m.name: m.id for m in p.defs[n.ref.id].members}
                for m in ([n.m] if hasattr(n, "m") else [x.m for x in n.inits]):
                    m.mid = ids[m.name]
        return e

    def fits(self, p, v, t):
        if t == UNIT:
            return v is None
        if t.k == "List":
            return isinstance(v, list) and all(self.fits(p, x, t.args[0]) for x in v)
        if t.k == "Option":
            return v == ("None",) or v[0] == "Some" and self.fits(p, v[1], t.args[0])
        if t.k == "Ref":
            d = p.defs[t.ref]
            tys = [m.tys[0] for m in d.members] if d.kind == "record" else next(m.tys for m in d.members if m.id == v[0])
            vs = v if d.kind == "record" else v[1:]
            return len(vs) == len(tys) and all(self.fits(p, x, u) for x, u in zip(vs, tys))
        return type(v) is {"Int": int, "Bool": bool, "Str": str}[t.k]


class Storage(unittest.TestCase):
    def edit(self, p, old, new):
        files = to_text(p)
        return load({m: t.replace(old, new) for m, t in files.items()}, p)

    def test_save_load_undo_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "p.db")
            s = Store(path)
            p = load(SHOP)
            check(p)
            states = [copy.deepcopy(p)]
            self.assertEqual(s.commit(p, {"op": "import"}), 1)
            self.assertIsNone(s.commit(p))
            p = self.edit(p, "full + 1", "full + 2")
            check(p)
            s.commit(p)
            states.append(copy.deepcopy(p))
            p = self.edit(p, 'const PAGE_SIZE: Int = 25\n  doc "Rows shown on one page."\n', "")
            check(p)
            s.commit(p)
            states.append(copy.deepcopy(p))
            s.close()

            s = Store(path)  # everything survives reopening
            for i, want in enumerate(states):
                self.assertEqual(s.replay(i + 1).defs, want.defs)
            loaded = s.load()
            self.assertEqual((loaded.defs, loaded.next_id), (p.defs, p.next_id))

            s.undo()
            self.assertEqual(canon(s.load(), s.load()), canon(states[1], states[1]))
            s.undo()
            back = s.load()
            self.assertEqual(canon(back, back), canon(states[0], states[0]))
            self.assertGreater(back.find("orders.page_count").rev, states[1].find("orders.page_count").rev)
            self.assertEqual(s.replay().defs, back.defs)
            p = self.edit(back, "TEN", "TWELVE")
            check(p)
            s.commit(p)
            s.undo()
            s.undo()  # reverts the import itself
            self.assertEqual(s.load().defs, {})
            self.assertIsNone(s.undo())
            self.assertEqual([h["kind"] for h in s.history()], ["edit"] * 3 + ["undo"] * 2 + ["edit"] + ["undo"] * 2)
            with self.assertRaises(sqlite3.DatabaseError):
                s.db.execute("DELETE FROM log")
            s.close()


for _i in range(PARTS):  # separate tests, so that run.py can run them at the same time
    setattr(RoundTrip, f"test_random_programs_{_i}", lambda self, i=_i: self.random_programs(i))
    setattr(Incremental, f"test_random_edits_agree_with_a_full_check_{_i}",
            lambda self, i=_i: self.random_edits_agree_with_a_full_check(i))
    setattr(Running, f"test_checked_programs_never_crash_{_i}", lambda self, i=_i: self.checked_programs_never_crash(i))


if __name__ == "__main__":
    unittest.main()
