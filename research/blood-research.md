# Blood (anomalyco/blood): research notes

*Compiled 2026-12-27. Primary source: the [repository](https://github.com/anomalyco/blood) (HEAD `ec710c1`, 2026-12-27, v0.0.23). Secondary sources are listed at the end. Where they disagree with the repo, the repo wins.*

## 1. What it is

- **Who:** Anomaly, the company behind the OpenCode coding agent. Kit Langton announced it on **2026-12-22**. Dax, of the same team, says the company's own software will move to Blood.
- **What:** a general-purpose systems language that compiles to native code (LLVM) and freestanding WebAssembly. Memory is checked at compile time with **no GC and no lifetime parameters**. The compiler is **self-hosting**: written in Blood, about 4.4M lines across compiler, std, pkg and apps, with no C in `compiler/`. Earlier, a compiler written in Rust "ground to a halt" at this scale, and that is why it was rewritten in Blood.
- **Status:** early pre-alpha with no backward compatibility before 1.0. The ownership checker still accepts some unsafe programs. Crypto and TLS are unaudited. **Windows is experimental**.
- **License and governance:** MIT. **Outside pull requests are not accepted**; issues are welcome. Outside issues are treated as untrusted, and pasted patches are ignored in favour of clean-room fixes. To build on Blood, we would have to work in a fork, write separate packages and tools, or propose ideas through issues.
- **Traction:** more than 7.9k stars in 2 days and more than 14k by 2026-12-27. The HN launch thread had 598 points.
- **Name clash:** an unrelated `jkindrix/blood` uses effect handlers with `perform`, `resume` and `deep handler`. Don't mix the two.

## 2. Why it is "for agents"

The key idea is that **the bottleneck in agentic coding is the verification loop, not writing code**. Agents write code fast and then wait for compile and test. Blood treats the whole toolchain as an agent's inner loop.

| Feature | How it helps an agent |
|---|---|
| **Store-backed incremental compiler** | Definitions live in a content-addressed store in the user cache. Only definitions affected by an edit are re-checked. A one-line compiler change re-checks in about 0.2 s over 3.6M lines. |
| **Reach-based test selection** | `blood test` runs only the tests that can reach the changed code. This is the recommended *inner loop*; `check`, `lint` and `build` are a *finish gate* run once. |
| **Effects in signatures** | `fn f() -> T needs { std.sys.Fs } fails { IoError }`. An agent can see every side effect and failure of a function in its signature, and `provide { std.sys.MemFs } { ... }` swaps services out for tests. Calls resolve statically. |
| **No imports** | Everything outside `@prelude` is a full dotted path (`std.sys.Fs.read_text`), so any function can be read on its own. |
| **One canonical form** | "Write this, not that" tables. Syntax and diagnostic changes are **eval-gated**, meaning tested on agent evals, and the team weighs hard-reject against warn-and-normalize by measured friction. |
| **Machine output** | `--json` and `--format=json` produce `{ok, diagnostics}` with stable codes such as `use_after_move`, `live_view`, `unhandled_failure`, `service_wiring` and `linear_not_consumed`. Piped output is compact. |
| **Built-in verification** | Seeded property tests with shrinking and `--replay` tokens, `--fuzz`, and model checking (`pkg/verify`: `explore`, `liveness`, `linearizable`, mutation checks). Results have a graded `Proof<A>` type: Proved, Bounded, Sampled, Violated or Unknown. |
| **Deterministic concurrency** | `race`, `fork`, `scope` and `with_timeout` run under `Tasks.Deterministic` with a simulated clock, so concurrent tests can be reproduced. |
| **Budgets** | `@budget(max_heap_allocs: 0, max_buffer_copies: 0)` turns performance intent into a test failure. |
| **Offline knowledge** | `blood guide <topic>`, `blood map --sig 'std.text.*'` and `blood show --docs SYM` are built into the binary. `skills/blood/SKILL.md` is the agent skill, and the std part of it is *generated* from the compiler, with drift tests. Every new project gets an `AGENTS.md`. |
| **Batteries included** | About 100 first-party packages: UI on GPU, SQL and a SQLite written in Blood, HTTP and gRPC, compression, formats, `mcp`, `tree_sitter`. There is an explicit "Already exists, don't hand-roll" list for agents. |
| **Mechanical migration** | `blood rewrite --to VER`. With no back-compat policy, agents upgrade code with rewrite rules. |

## 3. Language snapshot (v0.0.23)

```rust
fn page_size() -> u64 needs { std.sys.Fs } {
    let text = std.sys.Fs.read_text("page_size.txt") ?? ""
    std.num.parse_u64(text.trim()) ?? 25
}

test "all rows fit on the pages" (seed: u64, mut random: std.Tape) {
    let rows = random.pick(1000)
    assert page_count(rows) * 25 >= rows      // shrinks 535 -> 1
}
```

- **Ownership:** a bare argument borrows, `mut x` is exclusive, and `move x` transfers. These modes are written at the call site. Origin inference replaces lifetimes. `view T` and `[T]` are borrowed views. `linear struct` must be consumed exactly once (`Fd`, `Task`, `Shared<T>`). `str` and `buf` are 24 bytes with no RC, and `str` stores up to 23 bytes inline.
- **Errors:** `fails { E }`, `?`, `??`, `try`/`catch`, `fail .BadInput`.
- **Refinements and contracts:** `type Month = u8 where self >= 1 && self <= 12`, `requires` and `ensures`. These are **runtime checks, not proofs**, as the repo says explicitly.
- **Safety boundary:** user code has no `unsafe`. Raw memory goes through `std.Unsafe`, which only std, the compiler and local `ffi` packages may use. Downloaded packages need capability grants (`caps`, `--allow-ffi`).
- **Closures:** second-class. Stored `fn(..)` values can't capture.

## 4. Claimed and measured numbers (all provisional)

- **Check latency:** about 80 ms vs 7.6 s for `cargo check` on a synthetic 1M-line chain (94×). This is against batch Cargo, not rust-analyzer.
- **Where it loses:** a leaf dev **build** takes about 9.5 s vs 0.7 s for Rust, and a cold release build is 0.67× Rust's speed. The receipts were measured on a noisy shared VM, and only 1 of 6 headline suites passed the strict A/A gate.
- **Runtime:** results are mixed. The geomean over 5 kernels is 0.98× Rust and C. PNG and JSON-pull are big wins; twitter.json and spectral-norm are losses. Wasm output is 25–27% smaller after gzip.
- **Independent test (Sulat):** six models ported a Rust B-tree in 40 minutes and all passed. The speed differences came mostly from **design, not the language**, and two ports "passed" by skipping real text comparison. Separating the language's effect from the model's is still an open problem.

## 5. Criticisms and gaps

1. Ownership soundness gaps (by the project's own account).
2. Bootstrapping means trusting a large binary seed (HN asked for a C bootstrap path).
3. Contracts and refinements are not statically discharged: there is no SMT or proofs, even though the language advertises "verification".
4. Build times (as opposed to check times) are slow.
5. There is no clear evidence yet that agents write *better* code in Blood than in Rust, only that the loop is faster.
6. Churn: the syntax changes every 0.0.x release, so agents rely on `SKILL.md` and `rewrite`. Model training data is close to zero.
7. Windows is experimental, the editor and LSP are young, and there are no outside contributions.

## 6. Where there is room to push it further (starting points for our ideas)

- **Static discharge** of `requires`, `ensures` and `where` refinements with SMT or abstract interpretation, building on the existing graded `Proof<A>`.
- **Agent-native specs:** intent and contracts as first-class units that agents write *before* code, and a "holes" workflow (compare `docs/features/count-holes`).
- **Effect-level permissions for agents:** `needs` is already a capability list. It could become a sandbox or policy boundary that a supervising agent enforces.
- **Store semantics:** a content-addressed definition store suggests semantic diff and merge between parallel agents and per-agent branches (`--store-branch` already exists).
- **Diagnostics as repair plans:** structured fix suggestions on top of the stable JSON codes.
- **Measuring "agent-writability":** a benchmark harness that separates language effects from model effects (the open question above).

## Sources

- Repo: https://github.com/anomalyco/blood (README, `skills/blood/SKILL.md`, `AGENTS.md`, `.github/SECURITY.md`)
- Flavio Copes, deep dive: https://flaviocopes.com/blood/
- Essa Mamdani, deep dive: https://essamamdani.com/blog/blood-programming-language-deep-dive-2026 ; verification and benchmarks: https://essamamdani.com/blog/blood-for-ai-coding-agents-verification-benchmarks-2026
- Sulat, six-model test: https://news.sulat.com/2026/12/23/blood-compiler/
- Heera, first-hand trial: https://heera.it/blood-new-programming-language
- HN digest: https://zeli.app/story/51013015.md
- Linuxiac: https://linuxiac.com/opencode-developers-unveil-blood-a-new-systems-programming-language/
- TechBytes commentary: https://techbytes.app/posts/does-your-coding-agent-need-its-own-programming-language/
- Related context: Armin Ronacher, "A language for agents": https://lucumr.pocoo.org/2026/2/9/a-language-for-agents/
