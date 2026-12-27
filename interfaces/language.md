# Heartwood

A small typed language. Its syntax resembles Rust, but it has no references, methods, closures or imports.

```text
const LIMIT: Int = 100

enum Payment { Cash, Card(Str) }

record Order {
  id: Int,
  lines: List<Int>,
  payment: Payment,
  coupon: Option<Str>,
}

fn total(order: Order) -> Int
  doc "Sum of all lines."
{
  var sum = 0
  for line in order.lines {
    sum = sum + line
  }
  return sum
}

fn describe(p: Payment) -> Str {
  match p {
    Cash => { return "cash" }
    Card(number) => { return "card " + number }
  }
}

fn save(order: Order) uses { Fs, Out } {
  write_file("order.txt", str(total(order)))
  print("saved")
}

test "total" {
  var o = Order { id: 1, lines: [2, 3], payment: Payment.Card("12"), coupon: None }
  o.lines[0] = 10
  assert total(o) == 13
}
```

- **Names.** Types, constants and enum cases start upper-case; everything else lower-case. Inside a module use the bare name, elsewhere `module.name` (`orders.total(o)`, `orders.Payment.Cash`). A local name cannot be reused while it is visible.
- **Types.** `Int` (64 bits, traps on overflow), `Bool`, `Str`, `List<T>`, `Option<T>` (`Some(x)`, `None`), records, enums. No user-defined generics. A function without `->` returns nothing.
- **Values never change.** `let` is fixed and `var` can be assigned, including a field or item of it; other copies are not affected. Parameters are fixed. `push(xs, x)` returns a new list, so write `xs = push(xs, x)`. Ignoring a result is an error, unless you write `let _ = f()`.
- **Statements.** `let`, `var`, assignment, `if`/`else`, `match`, `for x in list`, `while`, `return`, `assert`, and calls. There is no `break`, `continue` or `+=`. Every path of a function with a result must `return`.
- **if and match as values.** `if c { a } else { b }` and `match x { Some(n) => n, None => 0 }`. A `match` must cover every case, or end with `_`. Patterns: a case with names, `Some(x)`, `None`, a literal, `_`, or a name.
- **Operators.** `+ - * / %` on Int (`/` rounds toward zero), `+` on Str, `== !=` on any one type, `< <= > >=` on Int and Str, `&& || !`.
- **Effects.** A function lists the effects it uses, directly or through calls: `uses { Clock, Fs, Out }`. Tests may use all of them; files, clock and output are simulated and start empty.
- **Holes.** `?name` stands for an expression still to be written.
- **Comments.** `// ...` on the line before a statement or definition. `doc "..."` describes a definition.

Built-in functions (T is any type):
`len(List<T> or Str) -> Int`, `push(List<T>, T) -> List<T>`, `concat(List<T>, List<T>) -> List<T>`, `slice(List<T> or Str, from, to)` (without `to`), `contains(List<T>, T)` or `contains(Str, Str) -> Bool`, `sort(List<Int> or List<Str>)`, `range(from, to) -> List<Int>` (without `to`), `abs`, `min`, `max`, `str(Int, Bool or Str) -> Str`, `parse_int(Str) -> Option<Int>`, `find(Str, part) -> Option<Int>`, `split(Str, separator) -> List<Str>`, `join(List<Str>, separator) -> Str`, `trim`, `upper`, `lower`.
With effects: `print(Str)` uses Out; `read_file(path) -> Option<Str>` and `write_file(path, text)` use Fs; `now() -> Int` uses Clock. Only in tests: `printed() -> Str`, `set_clock(Int)`.
