# Heartwood

An experiment: should coding agents edit programs as text at all?

Heartwood is a small typed language whose programs are stored as a graph of definitions instead of
text files. Agents change the graph with small, checked edits. Text is only one way to look at it,
printed when a person wants to read the code.

The name is the solid core of a tree. The meaning of a program is its heartwood, and text is the bark.

> **Status: early research.** The language and the four interfaces below work and are tested. No agent
> has been measured yet, so nothing here shows that the idea is better than text. Finding that out is
> the point.

## The question

Agents fix code by reading files and replacing strings. Would they reach correct programs at lower cost
if they worked on the program's structure directly? We compare four interfaces to the same language,
checker and tests:

| | Program stored as | The agent edits by |
|---|---|---|
| **T** | text files | replacing strings |
| **T+** | text files | replacing strings, plus rename, move, find callers and similar tools |
| **J** | graph | sending whole definitions as JSON trees |
| **G** | graph | sending small edit scripts |

T+ matters most. If it does as well as G, the answer is better tools for existing languages, not a new
language. The [design](design/experiment-design.md) fixes the rule for deciding before any results exist.

## What an edit looks like in G

```text
> show paging.page_count
d1@r1 paging
   fn page_count(rows: Int, size: Int) -> Int
     doc "Pages needed to show all rows."
   {
s1   let full = rows / size
s2   return full
   }

> edit d1@r1
  replace s2: return if rows % size == 0 { full } else { full + 1 }
d1@r2 paging.page_count
  s3 return if rows % size == 0 { full } else { full + 1 }
0 errors
```

An edit names the revision it was based on, so stale edits are refused. An edit that would break the
program is refused as a whole, with the reason. References use IDs, so a rename changes one record.

## Try it

You need Python 3.11 or newer, and nothing else.

```sh
python -m heartwood test examples/shop    # check a program and run its tests
python tests/run.py                       # run the project's own tests
```

To see the manual an agent gets for an interface, including worked examples:

```sh
python -c "from interfaces import *; print(manual(Graph))"
```

## What is here

| Folder | Contents |
|---|---|
| [`heartwood/`](heartwood/) | The graph, parser, printer, checker, interpreter and storage |
| [`interfaces/`](interfaces/) | The four interfaces, and the [language guide](interfaces/language.md) |
| [`examples/`](examples/) | A sample program |
| [`tests/`](tests/) | Tests, many of them over random programs |
| [`design/`](design/) | The design of the experiment |
| [`research/`](research/) | Notes on Blood, which inspired this project |

Next come the harness that runs agents, a small pilot, and then the experiment itself.

## Related work

- [Blood](https://github.com/anomalyco/blood), a systems language built around fast checking for agents.
  Heartwood shares some of its philosophy, but none of its code.
- [Zero](https://github.com/vercel-labs/zerolang) began as a language with a program graph as its source,
  and now has agents write machine code that a verifier checks.

## License

[MIT](LICENSE)
