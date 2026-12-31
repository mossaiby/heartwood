# Experiment design: does a program graph beat text for coding agents?

*Draft 5, 2026-12-27. Steps 1 to 3 (the core, the interfaces and the harness) are built. Real agents have only been tried on practice tasks, to choose a model. The Python baseline (section 2) is planned, not built. Numbers marked (tune) are starting guesses to be settled by the pilot.*

## 1. Question and hypotheses

**Question.** If a program is stored as a typed graph and agents change it with small edits, do they reach correct programs at lower cost than with text files?

| | Hypothesis | Would be refuted by |
|---|---|---|
| H1 | Graph edits lower the cost per solved task when changing existing code | No clear gap against the improved text interface (T+, section 2) |
| H2 | On new code, the graph and text cost about the same | A clear gap either way |
| H3 | A full syntax tree as JSON costs more than text | JSON matching or beating text |
| H4 | Tokenizing and parsing are a negligible share of the time to a correct result | Parsing above 1% of total time |

H4 tests the original motivation directly. We log it in every run, so it costs nothing extra.

## 2. The four interfaces

The first proposal had three. This draft adds **T+**, because without it we could not tell whether a win came from the graph itself or only from better tools.

| | Source of truth | How the agent reads | How the agent edits |
|---|---|---|---|
| **T** Text | Files | Read file, search | Replace a string, write a file |
| **T+** Text with semantic tools | Files | As T, plus the semantic queries in section 5 | As T, plus rename, move and signature-change tools |
| **J** JSON tree | Graph | Semantic queries, answered in JSON | Send a whole definition as a JSON tree |
| **G** Graph | Graph | Semantic queries, answered in compact code | Compact edits (section 5) |

How to read the comparisons:

- **G vs T:** the total benefit over how agents mostly work today.
- **G vs T+:** the benefit of the graph as such. **This is the deciding comparison.**
- **T+ vs T:** the benefit of better tools on ordinary text.
- **J vs G:** the effect of notation. They also differ in edit size, so this is not a pure notation test.

If T+ matches G, the right product is better tools for existing languages, not a new language.

### Python baseline (P)

All four interfaces use Heartwood, a language no model has seen in training. They can show whether a graph beats text *within Heartwood*, but not how far any of them is from a language that models know well. A fifth setup, **P**, measures that distance: the same tasks on the same programs, written in Python.

| | P |
|---|---|
| Program | A faithful translation of the Heartwood program into ordinary, fully typed Python: the same definitions, modules and tests |
| Tools | The same text tools as T, with the same limits on what they show |
| Checking | A strict type checker runs after every edit, and its messages are returned in the same way |
| Instructions | A tool manual, but no language guide, since models know Python |
| Scoring | The same hidden tests and structural checks, translated |

How to read it:

- **T vs P:** the price of an unfamiliar language, with the same way of editing. It includes the language guide, which is paid for in every reply.
- **G vs P:** whether the graph makes up for that price. This is the practical question for anyone choosing a language today.

**P has no part in the decision rule.** It differs from G in language, training, checker and interface all at once, so a gap cannot be pinned on any one of them. A loss to P does not refute the graph, and a win over T+ does not show that Heartwood is worth using instead of Python. Both results must be reported together.

### Held constant

These hold for the four Heartwood interfaces. P shares the task text, model settings, limits and scoring method.

- One checker, one interpreter, and one set of diagnostics with the same codes and wording.
- The checker runs automatically after every edit in all four interfaces.
- The same task text, starting program, model settings, turn limit and hidden tests.
- An instruction manual for each interface with the same maximum length (1,500 tokens, tune) and the same number of worked examples. Manual tokens count toward cost.

## 3. The mini-language: Heartwood

It is small enough to build quickly, but rich enough to produce realistic mistakes. The syntax is deliberately familiar, so we test the interface and not the model's ability to learn odd notation.

**Included**

- **Types:** `Int`, `Bool`, `Str`, `List<T>`, `Option<T>`, records, and enums with data.
- **Definitions:** functions, records, enums, constants and tests, grouped in modules. Names are always fully qualified across modules, so there are no imports.
- **Statements:** `let`, `var`, assignment, `if`, `match` (must be exhaustive), `for`, `while`, `return`.
- **Effects:** a function declares what it touches with `uses { Fs, Clock, Out }`. A caller must declare everything its callees use.
- **Holes:** `?name` stands for a missing expression. The checker reports its expected type. A program with holes can be checked, but does not count as finished.

**Left out:** user-defined generics, closures, traits, concurrency, ownership, floats, macros and native code generation. An interpreter is enough, since we are measuring agents and not runtime speed.

```text
fn page_count(rows: Int, size: Int) -> Int
  doc "Pages needed to show all rows."
{
  let full = rows / size
  return full
}
```

**Settled while building the core**

- **Case decides the kind of a name.** Types, constants and enum cases start upper-case; functions, variables, fields and modules lower-case. Parsing therefore never depends on types.
- **One file is one module.** `paging.hw` holds module `paging`.
- **Values never change.** `order.lines[0].qty = 2` updates the variable `order` only, not other copies. There are no references.
- **`Int` is 64 bits** and traps on overflow. Division rounds toward zero.
- **No shadowing.** A local name cannot be reused while it is visible.
- **Ignored results are errors**, so `push(xs, 1)` on its own line is caught.
- **Effects are faked** when running: files in memory, a settable clock, captured output. Tests may use every effect without declaring it.
- **Comments** become notes on the nearest statement, member or definition. None are dropped, but some move when printed.

## 4. The graph

- **Definitions** have a permanent ID (`d14`) and a revision (`r3`). The name is only an attribute.
- **References point to IDs, not names.** A rename therefore changes one record.
- **Bodies** are typed trees. Each statement has a handle (`s1`, `s2`) that stays the same when other statements change. New statements get new handles, and old ones are never reused.
- **Docs and notes** are attached to definitions and statements, because they cannot be reconstructed later.
- **Derived data** (types, callers, effects) is computed and cached, never edited.

**What gets re-checked**

- A body edit re-checks that definition only.
- A change to a signature or to declared effects re-checks the definition and its direct callers.
- A change to a record or enum re-checks every definition that uses it.

**Storage:** one SQLite file, with an append-only log of edits. The log gives us undo, replay and exact experiment records.

**Text and graph share one path.** In T and T+, files are parsed into the same graph before checking. Printing a graph and parsing it back must give the same graph, apart from IDs. An automatic property test enforces this.

## 5. Queries and edits

### Queries (T+, J, G)

| Query | Returns |
|---|---|
| `list [module]` | Definition names and signatures |
| `sig NAME` | Signature, effects and doc |
| `show NAME` | The body |
| `callers NAME` / `uses NAME` | Who refers to it / what it refers to |
| `find TEXT` | Matches in names, docs and bodies |

### Edits (G)

| Edit | Meaning |
|---|---|
| `add fn ...` (or record, enum, const, test) | Create a definition |
| `replace s2: CODE` | Replace a statement |
| `insert after s1: CODE` / `delete s1` | Add or remove a statement |
| `body: CODE` | Replace the whole body |
| `rename d14 NEW` / `move d14 MODULE` | One record changes |
| `param add d14 size: Int = 25` | Add a parameter and pass `25` at every existing call |
| `param remove d14 size` | Remove it here and at every call |
| `member add orders.Payment Voucher(Str)` | Add a field or case; `member change` and `member remove` likewise |
| `effects d14 { Fs }` | Set the declared effects |
| `doc d14 "..."` / `drop d14` | Set the doc / delete the definition |

Rules:

1. **All or nothing.** Several edits can be sent together. They are applied together or rejected together.
2. **Stale edits are refused.** Each edit names the revision it was based on (`d14@r3`).
3. **Invalid edits never enter the graph.** An unfinished step uses a hole instead.
4. **Rejections help.** They give an error code, the location, the expected type and the closest valid options. T+ gets the same information in its diagnostics.

### Settled while building the interfaces

- **T+ is meant to be a strong rival.** It edits several files in one call, its refactoring tools rewrite only the definitions that change, and its queries still answer from the last readable version after a syntax error.
- **G and J refuse an edit that cannot be read or carried out, and keep one that leaves errors as a draft.** T and T+ accept both and report the errors. The messages are the same. (At first G and J refused every edit that left errors. A small model could not get everything right in one script, and sent the same refused edit again and again.)
- **G has two more edits than first planned:** `signature` changes a signature without touching callers, and `define` replaces a whole definition, such as an enum.
- **G and J allow several changes in one call,** applied together. Names in new code are looked up after all of them.
- **Every reply in the manuals is produced by running the example,** so a manual cannot be wrong about its tools. Each manual has two worked examples and stays below 6,000 characters (about 1,500 tokens). The description of the language is separate and the same for all four.

### Changed after the first runs with a real agent

A free model solved the practice tasks through T and G. G took more replies than T on every task both had finished: 92 of the 118 tool calls in its first four finished runs were for reading. The programs have only 19 definitions, so T can read everything at once. These changes were made on practice tasks only:

- **`show` accepts a module** and shows all of it, in G and J. The agent kept trying this, and then asked for up to 19 IDs in one call instead.
- **Fields and cases have their own edits.** They have no statement handles, and the agent failed five times to change an enum as if they had.
- **The reply to an edit shows each changed definition as it is now,** if it is at most 30 lines long. The agent used to read it again after almost every edit.

**Result:** the changes did not make G cheaper. The same free model, one run per task on the six small practice tasks:

| | T | T+ | G before | G after |
|---|---|---|---|---|
| Solved | 6 of 6 | 5 of 6 | 6 of 6 | 6 of 6 |
| Replies per run | 11.5 | 17.3 | 28.0 | 25.2 |
| Cost per run (made-up prices) | 0.067 | 0.105 | 0.158 | 0.184 |

One run per task is too few to rank the interfaces, but nothing here favours G on small programs. What the logs show:

- The agent now reads whole modules, and used `member add` to solve the enum task. It still re-reads what an edit has just shown.
- The manuals print examples as `edit {"script": "..."}`. The agent took this literally and sent JSON inside the script, seven times in one run.
- The T+ failure came from the model. It planned the right edit again and again, but each time called the same query instead, and gave up without changing anything.

After that, all four manuals were changed to show example calls as a name with plain parameters, and the search tools now say that text is taken literally.

The small program cannot show what a graph is for, because an agent can read all of it. A second practice set therefore uses `examples/depot`, with 224 definitions in about 2,000 lines, and one task of each type (`tasks/practice-medium`).

Even 2,000 lines are little for a graph. The case for it is that its cost should stay nearly flat while the cost of text grows with the program, and that can only be seen over several sizes. A third practice set (`tasks/practice-large`) therefore uses `examples/works`, a whole business system:

| Practice program | Modules | Definitions | Lines |
|---|---|---|---|
| `examples/shop` | 2 | 19 | 150 |
| `examples/depot` | 15 | 224 | 1,980 |
| `examples/works` | 78 | 1,240 | 12,060 |

Its tasks were chosen so that size matters:

| Task | Why size matters |
|---|---|
| New function `payroll.sick_pay` | The parts it needs are in five other modules |
| New feature: extra pay for long service | The change is local, but the helpers are elsewhere |
| Local fix: missing night pay | The slip is printed in `payroll`; the cause is in `clocks` |
| Rename `orders.Order.id` | Used in 15 modules, where many other records also have an `id` |
| Second parameter for `fmt.money` | Called in 29 modules |
| New case `items.Category.Garden` | Five places are found by the checker, two are not |

Two limits of this program:

- It contains copies of the depot modules, so medium and large are not independent programs.
- Heartwood has no generics, so each record type needs its own lookup, filter and sum functions. These were written with a one-line shorthand and expanded into ordinary code. The program is therefore more regular than one that grew over years.

T+ must get the same attention on the same practice tasks before the pilot. Otherwise only the side we hope for would be tuned.

### First runs on all three program sizes

The same free model (`recursive/flint-v1.1:free`, low reasoning effort), one run per task, at most 40 replies per run. All 36 medium and large runs finished, and their logs replay exactly. Prices are made up.

| | T | T+ | G |
|---|---|---|---|
| **Solved:** small | 6 of 6 | 5 of 6 | 6 of 6 |
| medium | 5 of 6 | 4 of 6 | 6 of 6 |
| large | 3 of 6 | 3 of 6 | 5 of 6 |
| **Cost per run:** small | 0.067 | 0.105 | 0.184 |
| medium | 0.201 | 0.163 | 0.278 |
| large | 0.277 | 0.221 | 0.380 |
| **Replies with only malformed calls:** medium | 9% | 14% | 1% |
| large | 29% | 27% | 2% |
| **Runs that used all 40 replies:** medium | 2 of 6 | 3 of 6 | 2 of 6 |
| large | 4 of 6 | 5 of 6 | 5 of 6 |

**These runs cannot rank the interfaces.** Two faults of the setup distort them:

- **Malformed calls, mostly to `read`, hit T and T+ far more than G.** The model often sent `file_path` or a similar name instead of `file`, and the error did not say which name was wrong. In 8 of the 9 failed runs of T and T+, at least 8 of the 40 replies were lost this way. G's lead in solved tasks may therefore come from the names of its parameters and not from the graph.
- **The limit of 40 replies is too low for the large program.** 14 of the 18 large runs reached it, which also hides how much they would have cost.

What can be said:

- **G's cost did not stay flat.** From medium to large it grew by 37%, much like T (38%) and T+ (35%). The limit and the different tasks make this a weak test.
- **G cost the most per run at every size.** Per solved task on the large program, G (0.456) and T+ (0.441) are close, but that figure depends on the success rates distorted above.
- **The model often overlooks the best tool.** T+ and G can both rename a field everywhere with one command. Both used it on the medium program. On the large one neither did, and all three interfaces failed.
- **Parsing took at most 0.04% of the time,** which supports H4.

**Changed after these runs,** for every interface alike:

- Tools with a `file` parameter also accept common other names for it, such as `file_path`. Only T and T+ have such a parameter.
- The error for a malformed call names the wrong parameters and lists the right ones.
- An agent that repeats a call although nothing has changed since is told so. The report counts these calls.
- A run may take 80 replies instead of 40, and write 200,000 output tokens instead of 100,000, so that the second limit does not simply replace the first.

Runs from before and after these changes must not be mixed. A new start with the same model showed that names were only part of the problem: it also wrapped its arguments in other objects and leaked parts of its own call format, mostly through T. The rest of the experiment therefore uses another model.

### The same runs with a more reliable model

`qwen3.8:27b` (4-bit, low reasoning effort, context limited to 65,536 tokens), run locally. Again one run per task on all three practice sets, 54 runs. All were solved and all logs replay exactly. No run reached a limit, the largest context was 31,000 tokens, and at most 3% of replies were lost to malformed calls.

| Per run, on average | T | T+ | G |
|---|---|---|---|
| **Cost (made-up prices):** small | **0.0107** | 0.0115 | 0.0151 |
| medium | 0.0243 | **0.0208** | 0.0220 |
| large | 0.0479 | 0.0441 | **0.0275** |
| **Growth of cost, small to large** | 4.5 times | 3.8 times | 1.8 times |
| **Characters read:** small | 3,522 | 2,940 | 2,266 |
| large | 23,619 | 14,220 | 7,859 |
| **Model time in seconds, without waiting to retry:** small | 42 | 45 | 65 |
| large | 198 | 195 | 126 |

- **G's cost grew the least,** as the graph idea predicts. The program grew 80 times. G cost the most on the small one and the least on the large one.
- **Against T, the lead on the large program is clear:** G was cheaper on all six tasks, by 43% on average.
- **Against T+, it is not.** G was cheaper on five of six tasks and by 38% on average, but most of that comes from one costly T+ run (new function). Without that task the gap is 8%. On the four tasks of types 3 to 6 it is 12% (95% interval 2% to 23%), and the decision rule asks for 20%.
- **The semantic tools explain much of the gain over T.** The rename on the large program cost 0.0655 with T, 0.0048 with T+ and 0.0033 with G.
- **Success says nothing here,** because every run was solved. Harder tasks are needed to compare it.
- **Parsing took at most 0.26% of the time,** which still supports H4, but its share grows with the program.

This is one run per task on practice tasks that were used to tune the interfaces, mostly G. The growth also compares different tasks at each size. It is a reason to go on, not a result.

### Five more runs per task: the large program

The same model, code, tasks and settings, 90 new runs. **G's lead over T+ did not hold.**

| Per run, on average | T | T+ | G |
|---|---|---|---|
| Solved | 29 of 30 | 30 of 30 | 30 of 30 |
| Cost (made-up prices) | 0.0521 | **0.0288** | 0.0410 |
| Characters read | 23,372 | 11,416 | **7,688** |
| Replies | 11.8 | **9.3** | 12.5 |
| Edits with errors | 0.9 | **0.2** | 1.4 |
| Model time in seconds, without waiting to retry | 192 | **113** | 190 |

- **T+ was cheaper than G on five of six tasks,** and by 30% on average. On the four tasks of types 3 to 6, G cost 25% more per solved task (95% interval 17% to 38%). G was cheaper only on the new function.
- **The first run misled us** through one T+ run that cost almost three times as much as the most expensive later run of that task.
- **G still read the least, but lost the gain when writing.** 29 of its 42 refused edits failed only because an operation in the script was indented, and the error did not say so. This is a fault of our script format, but it occurred in only 4 of the 30 runs and does not explain the whole gap: with the median cost of each task, which such runs hardly affect, G still costs 33% more than T+.
- **Against T,** G saved 21% per run on average, but it was cheaper on only three of six tasks.

**Changed after these runs:**

- G reads an operation in a script wherever it starts, and code that is not indented. The old rule, that operations start in the first column, refused 45 of 301 logged scripts whose meaning was clear. The other scripts are read as before.
- T and T+ accept a file named once for all edits of a `replace`, which they refused before.

The medium and small sets with the old version were stopped early and are not reported.

### After the fix: all three sizes, five runs per task

The same model and settings, 270 new runs, all on the machine that runs the model. None broke down or reached a limit, and all logs replay exactly.

| Per run, on average | T | T+ | G |
|---|---|---|---|
| **Cost (made-up prices):** small | 0.0107 | **0.0105** | 0.0132 |
| medium | 0.0263 | **0.0194** | 0.0223 |
| large | 0.0562 | 0.0316 | **0.0313** |
| **Growth of cost, small to large** | 5.3 times | 3.0 times | 2.4 times |
| **Solved:** small | 30 of 30 | 30 of 30 | 30 of 30 |
| medium | 30 of 30 | 30 of 30 | 29 of 30 |
| large | 30 of 30 | 30 of 30 | 29 of 30 |
| **Characters read:** large | 24,015 | 12,230 | 7,933 |
| **Model time in seconds:** large | 187 | 113 | 133 |

Cost of G as a share of the others, with 95% intervals from resampling the runs of each task (so they hold for these six tasks only):

| | Small | Medium | Large |
|---|---|---|---|
| G / T | 1.24 (1.04 to 1.47) | 0.85 (0.71 to 1.01) | 0.56 (0.46 to 0.67) |
| G / T+ | 1.26 (1.08 to 1.47) | 1.15 (0.94 to 1.41) | 0.99 (0.84 to 1.18) |

- **G and T+ cost the same on the large program.** On its four tasks of types 3 to 6, G cost 5% more per solved task (95% interval 0% to 14% more). The decision rule asks for 20% less.
- **G gets better with size, relative to both.** This is what the graph idea predicts, but the tasks differ between sizes, and nothing here shows that the trend goes on beyond 12,000 lines.
- **G clearly beats T on the large program,** and so does T+.
- **The script format mattered more than expected.** On the large program, refused edits of G fell from 1.4 per run to almost none, and its cost from 0.0410 to 0.0313, while T+ went from 0.0288 to 0.0316. Part of such a change is chance.
- **G's two failures were wrong code,** one in the padding of a printed line and one in grouping digits. They are too few to compare reliability.
- **G was 18% slower than T+** on the large program although it cost the same, because it wrote more output.
- **Parsing took at most 0.47% of the time.**

### Drafts, and a smaller model

`qwen3.5:9b` was added to see how a smaller model copes, five runs per task. After its first runs, G and J were changed to keep edits that leave errors as drafts, and only G was run again.

| | T | T+ | G before drafts | G with drafts |
|---|---|---|---|---|
| **27B, solved:** small, medium, large | 90 of 90 | 90 of 90 | 88 of 90 | 90 of 90 |
| **27B, cost per run:** small | 0.0107 | 0.0105 | 0.0132 | 0.0115 |
| medium | 0.0263 | 0.0194 | 0.0223 | 0.0186 |
| large | 0.0562 | 0.0316 | 0.0313 | 0.0297 |
| **9B, solved:** small | 28 of 30 | 29 of 30 | 24 of 30 | 26 of 30 |
| medium | 21 of 30 | 25 of 30 | 18 of 30 | 16 of 30 |
| **9B, cost per run:** small | 0.0527 | 0.0290 | 0.0887 | 0.0597 |
| medium | 0.1421 | 0.1007 | 0.1265 | 0.0891 |

- **With the 27B model, drafts brought G level with T+ or slightly below it in cost.** The differences are within what chance can explain.
- **They did not close the gap for the 9B model.** T+ solved the most tasks on both programs.
- **J did badly.** With the 27B model on the large program, 2 of 5 finished runs were solved, and 25 of 36 writes were not valid JSON, mostly because of a missing bracket. It was stopped. Writing trees would need output that is forced to be valid JSON.

**Changed after these runs.** All interfaces still lost edits whose meaning was clear, so each was checked for such losses in the same way:

- G ignores handles that were copied from `show` into new code (236 refused edits of the 9B model), reads `add module.name:`, and lets `replace s2: if x > 1 {` change only the first line of a block.
- T and T+ find old text that differs only in white space, or that includes the line numbers of `read`, if there is exactly one such place (97 refused edits differed only in white space).
- An empty reply no longer ends a run, in any interface. It had ended six runs of G.

All three interfaces are run again with both models.

### The same bug fix in each interface

`page_count` must round up.

**T and T+**

```text
replace in paging.hw
old:   return full
new:   return if rows % size == 0 { full } else { full + 1 }
```

If `return full` also occurs elsewhere in the file, the agent must quote more context.

**J**, shortened here; the agent sends the entire definition:

```json
["fn","page_count",[["rows","Int"],["size","Int"]],"Int",
 [["let","full",["/","rows","size"]],
  ["return",["if",["==",["%","rows","size"],0],"full",["+","full",1]]]]]
```

**G**

```text
show page_count
  d14@r3 fn page_count(rows: Int, size: Int) -> Int
  s1 let full = rows / size
  s2 return full

edit d14@r3
replace s2: return if rows % size == 0 { full } else { full + 1 }
```

On a small local fix like this, G has almost no advantage over T. Any gain should come from less reading and from changes that touch many places.

## 6. Tasks

**Programs:** three sizes, because the cost of finding things should grow with size.

| Size | Definitions | Lines, roughly |
|---|---|---|
| Small | 20 | 300 |
| Medium | 150 | 2,500 |
| Large | 800 | 12,000 |

**Task types:** six types with five tasks each, 30 in total. Each type is spread across the sizes.

| Type | Example | Expected winner |
|---|---|---|
| 1. New function | Parse a date range | Tie |
| 2. New feature, several definitions | Add discounts to billing | Tie or G |
| 3. Local bug fix | Page count rounds down | Tie, or G on large programs |
| 4. Rename or move | Rename a widely used record field | G and T+ over T |
| 5. Signature change | Add a currency parameter to a function with 25 callers | G and T+ over T |
| 6. Change that spreads | Add an enum case and handle it in every `match` | G |

Type 6 is the most informative. No single tool does it, so T+ has no shortcut.

**Scoring:** every task has hidden tests, run by the same interpreter. A solution must pass them, check cleanly and contain no holes. For types 4 and 5, a structural check also confirms that the change really happened. Each task needs a reference solution, and the unmodified program must fail its scoring.

**Avoiding bias:** write and freeze the tasks before tuning any interface. Tune only on separate practice tasks. Do not write tasks around the edit list in section 5.

**For the Python baseline:** task texts must not depend on Heartwood syntax, so that one text serves all five setups; where a type or signature must be named, both forms are written by the same rule. Translations are frozen together with the tasks. Each must pass the same checks before use, and must give the same results as the original on the visible and hidden tests. Behaviour that differs between the languages, such as overflow and integer division of negative numbers, is kept out of the tasks. Agents' Python code runs in a separate process with a time limit and without access to files or the network.

## 7. Measurements

**Caution for H4.** The core is written in Python, so its parser is much slower than a native one. T and T+ re-read only the changed file, unless names were added or removed, which needs a full re-read (0.3 to 0.7 s for 9,000 lines, against about 7 ms for one changed file). Python's own compiler, written in C, parses and compiles at a rate of about 0.04 s for that many lines. Parsing times must therefore be reported together with what a native parser would need, or H4 would be decided by our own slow code.

**Main measure:** cost per solved task, meaning the token cost of *all* runs, failures included, divided by the number of solved runs. Tokens are weighted by the model's prices for uncached input, cached input and output.

**Also recorded:**

- Success rate
- Tokens by kind, reported separately
- Turns, rejected edits and failed checks
- Tokens spent reading compared with writing
- Time split into model, parsing, checking and tests (for H4)

**Runs:** 30 tasks × 4 interfaces × 5 repeats = 600 runs per model, plus 150 for the Python baseline. Use at least two models of different strength, since a benefit might exist only for weaker ones. Run order is randomized.

**Analysis:** compare interfaces on the same task, with 95% intervals from resampling whole tasks. Repeats of one task are not independent evidence.

### Settled while building the harness

- **A run ends** when the agent replies without a tool call, after 40 replies, or after 100,000 output tokens (tune). What it has achieved by then is scored, however it ended.
- **Breakdowns do not count.** If the provider fails, or our own code has a bug, the run is set aside with the reason and repeated later. It is never recorded as a failure of the agent.
- **Versions are not mixed.** An experiment stores fingerprints of its plan, code and tasks, and refuses to continue if any of them changed.
- **Every log can be replayed** without the model. Tool results, final program and score must come out the same, which shows that the log is complete.
- **A task is checked before use:** the untouched program must fail, the reference solution must pass, and it must work through all four interfaces.
- **A budget** can be set. No new run starts once it is spent.
- **Instructions have a price.** The tool descriptions and manual of T+ are longer than those of T and G, and are paid for in every reply. On small tasks this can outweigh the work itself, so results must also be looked at by program size, and with instruction tokens separated.
- **Parsing time** is reported as measured, and as estimated for a fast parser.
- **"Clearly beats"** in section 8 means: at least 20% cheaper per solved task, an interval that excludes zero, and success at most 5 points lower. **"Close"** means a difference below 20% either way.

## 8. Decision rule, fixed in advance

On task types 3 to 6 combined:

| Result | Conclusion |
|---|---|
| G costs at least 20% less than T+, the interval excludes zero, and success is no more than 5 points lower | Build the graph language |
| G is close to T+, and both clearly beat T | Build semantic tools for an existing language |
| Neither G nor T+ clearly beats T | Stop, or rethink the idea |
| Anything else | Inconclusive; add tasks before deciding |

The rule gives no answer unless every planned run is finished and at least 20 tasks of types 3 to 6 were used. A pilot therefore cannot decide anything, however good it looks.

Thirty tasks may be too few to pin down a 5-point difference in success. The pilot will show how much results vary, and we set the final task count from that, before the main run.

## 9. What could mislead us

| Risk | Response |
|---|---|
| Models have trained heavily on text editing and never on G | Familiar syntax and equal examples. Any G win is then a conservative result, but a loss does not rule out a gain after training. |
| Our own preference for G | T+ as a strong rival, frozen tasks, fixed decision rule |
| Handles and revisions add tokens to every view | Reading cost is measured separately; can test handles on demand |
| A win over T+ is mistaken for a win over existing languages | The Python baseline is always reported next to the decision |
| The Python translation is unusually easy or hard | Mechanical, reviewed translation with the same structure and tests; frozen with the tasks |
| Heartwood is a toy | Results cover small typed programs only. A win justifies the next step, not a general claim. |
| Generated filler makes the large program unnatural | Tasks touch hand-reviewed parts only; filler must be plausible and callable |

## 10. Build plan

Python 3.11, standard library only for the core.

| Step | Output | Done when |
|---|---|---|
| 1. Core (done) | Graph, parser, printer, checker, interpreter | Round-trip property test and checker tests pass |
| 2. Interfaces (done) | T, T+, J and G over the core | One scripted fix works through all four |
| 3. Harness (done) | Agent loop, logging, scoring, replay | A scripted fake agent completes a run and its log replays exactly |
| 4. Pilot | 6 tasks × 4 interfaces × 3 repeats = 72 runs, one model | Variation and cost per run are known |
| 5. Python baseline | Translated programs and tasks, type checker, separate process for running code | Every translated task passes the same checks as its original, and gives the same test results |
| 6. Main run | Full task set, all five setups | The decision rule gives an answer |

Steps 1 to 3 need no model calls. The pilot tells us what the main run would cost before we commit to it.

```text
heartwood/         graph, parser, printer, checker, interpreter, store
interfaces/ text (T and T+), json_tree (J), graph_edits (G), language guide
harness/    agent loop, logging, scoring, analysis
tasks/      practice tasks; later the frozen tasks, with hidden tests and reference solutions
```

## 11. Later, only if G wins

- Two agents editing in parallel, with merging by meaning
- Human views: code, summary and semantic diff
- Restricting an agent by effect, for example "may not add `Fs`"
- Compiling the graph to native code
- Training a model on the edit format

## 12. Choices made here that are easy to change

1. Heartwood uses familiar syntax rather than a new compact notation.
2. Handles are on statements, not on every expression, to keep views short.
3. Effects must be declared, not inferred, so a change stops at the direct callers.
4. The model provider is left open. The harness needs only a small adapter for each one.
