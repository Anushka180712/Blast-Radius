# Blast Radius

**Know what a change will touch before you make it.**

[![ci](https://github.com/Anushka180712/Blast-Radius/actions/workflows/ci.yml/badge.svg)](https://github.com/Anushka180712/Blast-Radius/actions/workflows/ci.yml)

[Live demo](https://anushka180712.github.io/Blast-Radius/) ·
[Quick start](#quick-start) ·
[Your own project](#open-your-own-project) ·
[Features](#features) ·
[How it uses Relate](#how-it-uses-relate) ·
[Architecture](#architecture) ·
[Scale](#how-far-it-scales)

Pick a function you are about to change. Blast Radius tells you:

- **what depends on it**, ranked, with the exact call chain for each caller;
- **which tests reach it**, the command to run just those (`pytest`, `vitest`, `jest`, ...), and the callers *no* test reaches;
- **what quietly changes with it**: files that move in the same commits with no import between them;
- **why it is written that way**, from decisions people and coding agents recorded;
- **who to ask**, and who to call first if it breaks;
- **how risky the change is**: a score from 0 to 100, always with the reasons behind it.

Each answer normally lives somewhere different: the call graph, the test suite, git history,
CODEOWNERS, someone's memory. Blast Radius joins them in one [Relate](https://relatedb.ai)
graph, stored as a single file, so one question gets one connected answer: for a person in the
browser or terminal, a coding agent over MCP, or a pull request in CI.

![Searching for term_len, reading its report, pinning a call chain, showing the tests, and replaying its history](docs/tour.gif)

<!-- demo video -->

## Quick start

**Without installing anything**, open the [live demo](https://anushka180712.github.io/Blast-Radius/):
a static snapshot of the explorer with 58 reports from [pallets/click](https://github.com/pallets/click).

**On your machine** you need Python 3.10+ and git. No database server: Relate is a library that
installs with the package, and the graph of click ships in this repository.

```sh
git clone https://github.com/Anushka180712/Blast-Radius.git && cd Blast-Radius
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e .
blast --store data/click.rl serve --open
```

Your browser opens on <http://localhost:8765>. Search any function, read its report, and click
through the graph from one caller to the next.

> `blast` lives in the virtual environment. In a new terminal, run `source .venv/bin/activate`
> first; "command not found: blast" means it is not active. If port 8765 is taken (say, by an
> explorer still running in another terminal), the next free port is used and printed; stop the
> old one with Ctrl+C, or choose a port with `--port`.

The same answers at the terminal:

```text
$ blast --store data/click.rl impact term_len
click._compat:term_len   risk 52/100 (medium)
src/click/_compat.py:536   term_len(x: str) -> int

  why  22 functions depend on this code
       8 of them are not reached by any test
       1 file usually changes alongside it with no import linking them
       1 recorded decision explains why this code is the way it is; read before changing it

Depends on it (22)  showing 3 of 22
  ProgressBar.render_progress  direct  untested
  HelpFormatter.write_dl       direct  3 tests
  wrap_text                    direct  18 tests
  ...
```

## Open your own project

click is only the sample. In the explorer, paste a GitHub (or any git) URL, or the path of a
folder on your computer, into **Open another project**:

![Open another project, on the explorer's front page](docs/open.png)

A URL is cloned; a folder is read where it is. A progress page follows, and then the explorer
switches to your project. From the terminal it is one command:

```sh
blast open .                                         # the repository you are in
blast open ~/code/my-service                         # any local checkout
blast open https://github.com/pallets/itsdangerous   # any git URL (https, ssh, git@)
```

**Which repositories work.** Any git repository with Python, JavaScript or TypeScript in it,
public or one you can clone. Those three languages give the call graph, tests and blind spots,
and land in the same graph, so a project with a Python backend and a TypeScript frontend is one
picture. History (co-change, owners, who to ask) is read for every file whatever its language.
A repository with none of the three is refused with a message that says so.

| Language | Read with | Tests recognised | Test command |
| --- | --- | --- | --- |
| Python | `ast` | `test_*` functions and `Test*` classes under test paths | `pytest` with node ids |
| JavaScript, TypeScript (`.js .jsx .mjs .cjs .ts .tsx .mts .cts`) | tree-sitter | `it` / `test` inside `describe`, in `*.test.*`, `*.spec.*`, `__tests__/`, `test/` | `vitest`, `jest`, `mocha` or `ava` from `package.json`, else `npm test` |

For JavaScript and TypeScript, calls are followed through ES imports (named, default, aliased,
namespace), `require`, re-exports, classes and `this`, `extends`/`super`, constructor
parameter types, `new X()`, and CommonJS `module.exports` and `prototype` assignments.
Calls on fields resolve too: TypeScript parameter properties (`constructor(private
readonly log: ILogger)`), typed fields and `this.x = new X()`; a call through an interface
reaches every class that `implements` it (in Python, `self.x = X()` and annotated attributes
work the same way). `@/` and `~/` imports are taken to mean `src/`. Type declaration files and minified bundles
are skipped.

**Where things go.** A folder gets its store next to it as `blast-radius.rl`; a URL is cloned
into `~/.cache/blast-radius/`. The graph is rebuilt only when there are new commits, so opening
a project again is instant. Reading click's last 2,000 commits takes about 15 seconds; small
projects take a second or two. `--rebuild` forces a fresh build and `--no-serve` only builds.

![The explorer on a TypeScript project, sindresorhus/ky](docs/typescript.png)

## A look around

All of these are the real explorer, captured from the stores this README describes.

![The blast radius of click's term_len function](docs/view.png)

**A report.** The risk score with the sentences behind it, who depends on the change, recorded
decisions, the tests to run and the people to ask, beside a graph with one ring per call of
distance. Hollow nodes are callers no test reaches.

| | |
| --- | --- |
| ![Callers and the tests that reach them](docs/tests.png) | ![A pinned call chain](docs/pinned.png) |
| **Callers and tests.** Tests sit on the outer ring, joined to the code they exercise, so the untested gaps are easy to see. | **Follow a chain.** Click a node to pin the path from it to the change, with what it is and how many tests reach it; open its own report from there. |
| ![History replay](docs/history.png) | ![The explorer's front page](docs/explore.png) |
| **History replay.** Every commit that touched the code on screen, as a wave from what it changed out to everything that depends on it. Fixes show in amber. | **The front page.** Where a change travels furthest, files that change together with nothing linking them, the graph's relationships with live counts, and recorded decisions. |
| ![A function in VS Code with 190 dependents](docs/vscode.png) | ![A pull request comment from the GitHub Action](docs/pr-comment.png) |
| **At VS Code's scale.** 203,000 functions in one store; a report like this one is drawn in about a fifth of a second (see [How far it scales](#how-far-it-scales)). | **On a pull request.** The [GitHub Action](#in-ci) posts the same report as a comment and keeps it up to date; this is the comment it left on [pull request #1](https://github.com/Anushka180712/Blast-Radius/pull/1). |

<img src="docs/phone.png" alt="The report on a phone" width="260" align="right">

**On a phone**, the report and graph stack, so a reviewer can check a link from a chat
without opening a laptop. The search box, the risk score and the call chains all work at
that width, and a browser test in CI checks that nothing scrolls sideways.

<br clear="right">

## Features

| | What you get | How |
| --- | --- | --- |
| **Ranked dependents** | Every caller up to six calls away, ranked by distance, edge confidence and reach, each with its call chain | `blast impact NAME` |
| **Tests and blind spots** | The tests that reach the change, the narrowest `pytest` command, and callers no test reaches | in every report |
| **Risk score** | 0 to 100 with the sentences that produced it; `--max-risk` fails CI above a limit | in every report |
| **Hidden coupling** | Files that change together with no import or call between them | `blast coupling` |
| **Decision memory** | Why code is the way it is, shown in every later report on it | `blast remember`, `blast why` |
| **Who to ask, who to call** | Reviewers ranked by recent work on this code; an escalation path from CODEOWNERS | in every report |
| **Learning from breakage** | Tests that broke after a change run first next time | `blast learn`, `blast fragile` |
| **Claims for parallel agents** | Agents claim code; overlapping blast radii are flagged in one transaction | `blast claim`, `release`, `claims` |
| **Guard before each edit** | A short briefing an agent reads before editing; can stop risky edits | `blast guard` |
| **Backtested** | How often past blast radii held the code the next fixes touched (60% vs 22% for the diff) | `blast backtest` |
| **Explorer** | Search, radial graph, history replay, click-through, open any project | `blast serve`, `blast open` |
| **Shareable pages** | One report as an offline HTML file, or a static site for any host | `blast view`, `blast site` |
| **Coding agents** | Eleven MCP tools, including recording decisions and claims | `blast mcp` |
| **Pull requests** | A GitHub Action that comments the report and keeps it current | [`action.yml`](action.yml) |
| **Your uncommitted work** | The combined blast radius of what you changed | `blast diff` |
| **Anything else** | Hotspots, search by meaning, read-only Cypher | `blast hotspots`, `find`, `query` |

Targets can be a function or method (`term_len`, `Context.invoke`, `click.core:Context.invoke`),
a class, a file, a `path.py:LINE`, or your uncommitted changes. A name that does not resolve
returns the closest matches, never a guess. Every command takes `--json` for bounded,
machine-readable output.

## How this differs

Each signal on its own exists elsewhere. What is new here is joining them in one graph,
per function, at the moment of a change, and handing the result to an agent.

- **Behavioural code analysis** (CodeScene and similar) pioneered hotspots, temporal coupling
  and knowledge maps from git history. They work mostly at file level, as a hosted product.
  Blast Radius ties the same history to individual functions, joins it with the call graph and
  the tests, and runs offline from one file.
- **Test impact analysis** (pytest-testmon, coverage-based test selection) picks tests from
  coverage recorded at run time. That is more exact, but needs instrumented runs. Blast
  Radius uses static call paths: no instrumentation, a lower bound on what is affected.
- **Code graphs for agents** answer "who calls this?". They do not rank the answer, say which
  callers are untested, or bring in history, owners and recorded reasons.
- **Architecture decision records** document decisions in prose, apart from the code they
  govern. Decision memory attaches a reason to the functions it is about and shows it at the
  moment someone changes them, which is when it matters.
- **CODEOWNERS** says who must approve a path. The escalation path keeps those owners first,
  then adds the people who actually changed the function and are still active.

## Use case

Before changing a function, a careful engineer asks four questions. What calls this? Which
tests will tell me if I broke it? What else usually has to change with it? Who should look at
the pull request? Each answer lives somewhere different (the call graph, the test suite, git
history, `git blame`), and nobody stitches them together by hand for every edit.

Coding agents have it worse. They see the file they are editing and whatever they grep for.
They rarely know that a helper is called from three modules away, that the only path from the
test suite to some caller goes through a progress bar nobody tests, or that `parser.py` and
`types.py` have changed together in a third of all commits without importing each other.

Blast Radius puts those relationships in one graph and answers the question in one call,
for a person at a terminal or an agent over MCP.

**The relationships that matter**

| Question | Relationship | Where it comes from |
| --- | --- | --- |
| What depends on this? | `(:Function)-[:CALLS*]->(:Function)` | static analysis of the source |
| Which tests reach it? | `(:Function {is_test})-[:EXERCISES]->(:Function)` | derived from call paths |
| What will no test notice? | dependents with no incoming `EXERCISES` | derived |
| What changes with it? | `(:File)-[:CO_CHANGES_WITH]->(:File)` | git history |
| Who knows it? | `(:Person)-[:KNOWS]->(:Function)` | function-level git history |
| Who owns it? | `(:Owner)-[:OWNS]->(:File)` | CODEOWNERS |
| Why is it like this? | `(:Decision)-[:ABOUT]->(:Function)` | recorded by people and agents |
| What broke last time? | `(:Function)-[:BROKE]->(:Function {is_test})` | failing test runs |
| Who is changing it now? | `(:Claim)-[:CLAIMS]->(:Function)` | agents and people at work |

### What sets it apart

Most code-graph tools answer "who calls this?". Blast Radius ranks a change by combining four
independent signals, and keeps the evidence for each:

- **Structure.** Transitive callers, ranked by distance, edge confidence and how widely each
  caller is used. Every dependent carries `via`, the exact call chain that links it to the
  change, so the ranking can be checked rather than trusted.
- **Verification.** It separates the blast radius into code the test suite reaches and
  *blind spots* that no test reaches, then prints the narrowest `pytest` command that covers
  the change.
- **Hidden coupling.** Co-change history finds files that move together in commits although
  no import, call or test path connects them. Static analysis cannot see these; history can.
- **Ownership at function level.** Every historical diff hunk is mapped onto the function it
  touched *in that version of the file*, so "who knows `Context.invoke`" is answered by the
  people who changed `Context.invoke`, not by whoever last reformatted `core.py`.
- **Intent.** History shows *what* changed; decision memory keeps *why*. A coding agent asked
  to "simplify" `term_len` sees, before it edits, that it strips ANSI codes on purpose.

It also works on what you have not committed yet: `blast diff` maps your working-tree changes
onto functions and reports their combined blast radius, and `--max-risk` turns that into a check
a CI job can fail on.

Across the whole repository, `blast coupling` lists the pairs of files that keep changing together
although no import or call connects them. In click, `parser.py` and `types.py` share 21 commits
and `decorators.py` and `exceptions.py` share 22, with no code path between either pair.

## How it uses Relate

- **Mode:** single file (`data/click.rl`).
- **Why this mode:**
  - One file is one artifact. It is committed next to the code, opened by judges and agents
    with no setup, and deleted to start over.
  - Ingestion writes to `name.partial.rl` and renames it into place only when the build
    succeeds, so readers never see a half-built graph.
  - Readers open the file read-only (`blast impact`, `blast mcp`, `blast query`), so several
    agent sessions can share one store, and a rebuild never writes to the file they hold.
  - An in-memory store would vanish with the process, and a directory store adds nothing
    here: the graph for a mid-sized project is around 14 MB.
- **What the graph models:** the code (files, classes, functions, calls, inheritance,
  imports), the test suite's reach into it, its history (commits, the functions each commit
  modified, authors, referenced issues, and file co-change), CODEOWNERS, and what people and
  agents add while they work: decisions, breakages and claims. Everything is queried
  in-process with Cypher; nothing runs over the network.

Relate features in use:

| Feature | Where |
| --- | --- |
| Single-file store, read-only opens | `store.py`, every reader |
| Transactions | ingestion writes code and history in one transaction, derived edges in a second |
| Variable-length paths, `reduce`, `collect(p)[0]` | ranked dependents with their call chains (`impact.py`) |
| Graph-derived edges written back with Cypher | `EXERCISES`, `KNOWS`, `fan_in`, `churn` (`ingest.py`) |
| Existential subqueries | hidden-coupling checks, per target and repository-wide (`impact.py`) |
| `CALL` subqueries | the store summary on the explorer's front page, in one round trip |
| Vector index and `SEARCH` | `blast find`, "did you mean" suggestions, and `blast why --search` over decisions |
| Transactions as a coordination point | a claim's overlap check and its write commit together (`claims.py`) |
| Read-write opens beside read-only ones | decisions are written when the store is free, and wait in the journal when it is not |
| Parameters everywhere | no query text is ever built from user input |

## Architecture

```mermaid
flowchart LR
    subgraph Ingest
        A[Python source] -->|ast| P[pyparse.py<br/>modules, classes,<br/>functions, calls]
        J[JS / TS source] -->|tree-sitter| JP[jsparse.py<br/>same shapes] --> P
        G[git history] -->|log -p -U0 + blobs| H[gitlog.py<br/>commits, hunks to functions,<br/>issues, co-change]
        P --> I[ingest.py]
        H --> I
        E[embed.py<br/>hashed text vectors] --> I
    end
    I -->|UNWIND batches,<br/>one transaction| S[(Relate store<br/>data/click.rl)]
    I -->|derive EXERCISES, KNOWS,<br/>fan_in, churn| S
    S --> Q[impact.py<br/>resolve target, rank,<br/>score risk]
    D[git diff] --> F[diff.py] --> Q
    Q --> C[cli.py<br/>text or JSON]
    Q --> M[mcp_server.py<br/>stdio MCP tools]
    Q --> V[view.py<br/>self-contained HTML]
    Q --> W[serve.py<br/>local explorer]
```

| Module | Responsibility |
| --- | --- |
| `pyparse.py` | Walks the tree with `ast`. Resolves calls through imports, re-exports, `self`/`super`, annotated parameters, constructor assignments and subclass overrides. Every edge records how it was resolved. |
| `jsparse.py` | Reads JavaScript and TypeScript with tree-sitter into the same modules, classes and functions, so resolution, ingestion and reports need no second path. Finds `describe`/`it` tests and the project's test runner. |
| `languages.py` | Which files are source, and the function line ranges history mapping uses, for each language. |
| `gitlog.py` | Reads `git log --numstat` and `git log -p -U0`, fetches each post-commit blob through one `git cat-file --batch` process, and maps hunks onto that version's functions. |
| `embed.py` | Dependency-free 256-dimension vectors from identifier sub-words and trigrams. |
| `ingest.py` | Writes the graph in batches, works out test reach and counts in memory, derives expertise and churn with Cypher, and swaps the finished file into place. |
| `impact.py` | Target resolution, the four signals, ranking, risk score, hotspots. |
| `diff.py` | Maps `git diff -U0` hunks onto functions in the current tree. |
| `cli.py`, `render.py` | The `blast` command and its terminal output. |
| `mcp_server.py` | A small MCP server over stdio with no third-party dependency. |
| `view.py`, `assets/` | The report page and its radial graph, with styles and scripts inlined so one file works offline. |
| `serve.py` | `blast serve`: a read-only explorer on loopback, built on the standard library's HTTP server. |
| `decisions.py` | Decision memory: the journal, writing it into the graph, and reading it back. |
| `claims.py` | Claims for parallel work: overlap checks and writes in one transaction, release, expiry. |
| `breaks.py` | Learning from breakage: JUnit and node-id parsing, `BROKE` edges, and how they rank reports. |
| `journal.py` | The JSON Lines journals beside a store, and short, retried write access to it. |
| `backtest.py` | Scores past blast radii against the fix commits that followed them. |
| `sources.py` | `blast open`: finds or clones a repository from a path or git URL and rebuilds its store only when HEAD moves. |
| `site.py` | `blast site`: the front page and reports as linked static files. |
| `owners.py` | CODEOWNERS rules (gitignore-style patterns, last match wins), read at ingestion. |

### Data model

```text
(:Repo {name, url, head, head_ts, commits_read, schema_version})

(:File {path, module, loc, is_test})
  -[:DEFINES]->   (:Class {id, name, path, lineno})   -[:HAS_METHOD]-> (:Function)
  -[:DEFINES]->   (:Function {id, name, qualname, path, lineno, end_lineno, signature, doc,
                              is_test, in_tests, fan_in, churn, fix_commits, test_count,
                              embedding: VECTOR<FLOAT32>(256)})
  -[:IMPORTS]->   (:File)
  -[:CO_CHANGES_WITH {commits, confidence}]-> (:File)

(:Function)-[:CALLS {how, count, weight}]->(:Function)
(:Function)-[:INSTANTIATES]->(:Class)
(:Class)-[:INHERITS]->(:Class)
(:Function {is_test: true})-[:EXERCISES {depth}]->(:Function)

(:Person {id, name})-[:AUTHORED]->(:Commit {sha, subject, ts, is_fix})
(:Commit)-[:CHANGED {added, deleted}]->(:File)
(:Commit)-[:MODIFIED {lines}]->(:Function | :Class)
(:Commit)-[:REFERENCES]->(:Issue {number, url})
(:Person)-[:KNOWS {commits, lines, last_ts}]->(:Function)

(:Function)-[:BROKE {times, last_ts}]->(:Function {is_test: true})
(:Owner {handle})-[:OWNS {rule, line}]->(:File)
(:Claim {id, agent, note, created, expires})-[:CLAIMS {role}]->(:Function | :Class)
(:Decision {id, text, author, ts, commit, embedding: VECTOR<FLOAT32>(256)})
  -[:ABOUT]->    (:Function | :Class)
  -[:EXPLAINS]-> (:Commit)
```

Authors are keyed by a one-way hash of their email; addresses are never written to the store.
CODEOWNERS entries given as email addresses are skipped for the same reason.

### Query design

**Ranked dependents with their evidence.** One variable-length match finds every caller within
`depth` hops, keeps the shortest chain as evidence and the strongest chain as confidence:

```cypher
MATCH p = (c:Function {in_tests: false})-[:CALLS*1..3]->(t:Function)
WHERE t.id IN $ids AND NOT c.id IN $ids
WITH c, p ORDER BY length(p)
WITH c, collect(p)[0] AS best, min(length(p)) AS depth,
     max(reduce(w = 1.0, r IN relationships(p) | w * r.weight)) AS confidence
RETURN c.id, depth, confidence, [n IN nodes(best) | n.id] AS via
```

The score is `confidence × 0.6^(depth−1) × (1 + min(fan_in, 50)/50)`: near, certain and
widely used dependents first. Edges resolved only by method name weigh 0.5 and possible
subclass overrides 0.7, so guesses rank below facts.

**Test reach is materialised once,** at ingestion, so every report reads one hop:

```cypher
MATCH p = (t:Function {is_test: true})-[:CALLS*1..4]->(f:Function {in_tests: false})
WITH t, f, min(length(p)) AS depth
CREATE (t)-[:EXERCISES {depth: depth}]->(f)
```

**Hidden coupling** is co-change with no structural path in either direction:

```cypher
MATCH (f:File)-[r:CO_CHANGES_WITH]->(o:File)
RETURN o.path, r.confidence,
       NOT EXISTS { (f)-[:IMPORTS]-(o) }
       AND NOT EXISTS { (f)-[:DEFINES]->(:Function)-[:CALLS|EXERCISES]-(:Function)<-[:DEFINES]-(o) } AS hidden
```

`CO_CHANGES_WITH` is an association rule: `confidence` is the share of commits touching `a`
that also touched `b`. Pairs need at least three shared commits, and commits touching more
than 25 files (formatting sweeps, licence headers) are ignored.

**Ownership decays.** A person's weight for a function is
`commits × 0.5^(age / 540 days)`; dependents count at 35% of their impact score.
Recent, focused authors outrank someone who touched the file once a decade ago.

**Hidden coupling across the repository** uses the same two existential checks over every
`CO_CHANGES_WITH` pair, keeps the stronger direction, and ignores test files, which change with
their subject by design.

**Escalation** is an ordered path, at most five steps: owners from CODEOWNERS for the changed
files; then up to two people who changed this code and have committed anything in the last
year; if nobody has, the person who knows it best, marked as possibly moved on; then whoever
knows the most exposed dependent, untested ones first.

**Risk** is a 0–100 score built from the number of dependents, the untested share, whether any
test reaches the change directly, the share of past changes that were fixes, and hidden
coupling. It always comes with the sentences that produced it.

## Setup and run

Install as in the [quick start](#quick-start); `make install` also adds the test tools.

**Explore the committed store** (built from [pallets/click](https://github.com/pallets/click)):

```sh
export BLAST_RADIUS_STORE=data/click.rl

blast serve --open                          # browse it at http://localhost:8765

blast impact term_len                       # the report above
blast impact Context.invoke --json          # the same, for agents
blast impact src/click/parser.py:300        # whatever function covers that line
blast find "wrap help text to terminal width"
blast hotspots                              # far-reaching code that few tests reach
blast coupling                              # files that change together with nothing linking them
blast view term_len -o term_len.html        # open it in a browser
blast query "MATCH (p:Person)-[k:KNOWS]->(f:Function {name: 'invoke'})
             RETURN p.name AS person, f.id AS fn, k.commits AS commits
             ORDER BY commits DESC LIMIT 5"
```

**Your own project** ([more above](#open-your-own-project)):

```sh
blast open path/to/repo --no-serve            # build path/to/repo/blast-radius.rl
cd path/to/repo
blast --store blast-radius.rl diff            # blast radius of your uncommitted changes
blast --store blast-radius.rl diff HEAD~3     # or of the last three commits
```

### The explorer

`blast serve` starts with the places a change travels furthest and the hidden file pairs.
Switch the graph to **History** to replay the commits that shaped the code on screen. Every
function name is a link to its own report; in the graph, click a node to pin its call chain and
follow "Open its blast radius", or double-click it. Press `/` to jump to the search box, and use
**Open another project** on the front page to switch to any repository.

The server binds to `127.0.0.1`, opens the store read-only, refuses requests addressed to any
other host name, and sends a strict content security policy. Opening a project is offered only
on loopback, and each request must carry a token from the page itself, so another website
cannot make your explorer clone or read anything. It is meant for your own machine.

A store that takes more than half a second to load (a few hundred thousand functions) is kept
open while you click around and released after 15 quiet seconds, so pages stay quick and
`blast remember` or `blast claim` from another terminal still get their turn. While a page is
being drawn, a bar runs along the top; the graph grows outwards from the change ring by ring.

### In CI

The repository is also a GitHub Action. On a pull request it builds the graph, reports the
blast radius of the change against the base branch, and posts it as a comment: risk and
reasons, recorded decisions, the dependents and whether tests reach them, the tests to run,
hidden coupling and who to call. Later pushes update the same comment instead of adding new
ones. The report also goes to the job summary, so pull requests from forks, whose token cannot
comment, still get it.

```yaml
on: pull_request
permissions:
  contents: read
  pull-requests: write
jobs:
  blast-radius:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: Anushka180712/Blast-Radius@main
        with:
          max-risk: 70 # optional: fail the check above this score
```

Names, commit subjects and notes in the comment are escaped, so a commit message cannot ping
people or inject markup. This repository runs the action on its own pull requests
([workflow](.github/workflows/blast-radius.yml)). The comment is plain `blast diff --markdown`,
so other CI systems can post it their own way.

Without the action, `--max-risk` makes `impact` and `diff` exit with status 3 when the score is
above a limit, so a pipeline can ask for a closer review of far-reaching changes:

```yaml
- run: blast ingest . --store blast-radius.rl
- run: blast --store blast-radius.rl diff origin/${{ github.base_ref }} --max-risk 60
```

Check out with `fetch-depth: 0` so the history signals have something to read.

### Decision memory

```sh
blast remember term_len -m "Strips ANSI codes before measuring so coloured help wraps correctly."
blast remember parse normalize --author "Priya" --commit 4e1f2a9 -m "Keys are lower-cased for the payment API (#212)."
blast why term_len                  # decisions about this code
blast why --search colour width     # decisions by meaning, across the repository
```

A decision names the code it is about and says why, in a sentence or two. From then on, every
report on that code shows it under "Why it is this way" (decisions about direct callers are
shown too, marked as such) and adds a line to the risk reasons, so nobody undoes a deliberate
choice without reading it first.

Decisions are saved to a journal next to the store (`blast-radius.decisions.jsonl` for
`blast-radius.rl`). It is plain JSON Lines: commit it, review it in pull requests, and every
`blast ingest` replays it into the rebuilt graph. If the store is open in another process when
you record a decision, it waits in the journal and `blast sync` adds it later; a running
`blast serve` adds it by itself on the next page load. The click store
ships with three example decisions, each restating what the source code itself says.

### Learning from breakage

```sh
pytest --junitxml=report.xml        # tests fail after your change
blast learn --junit report.xml      # or: blast learn --failed tests/test_x.py::test_y
blast fragile                       # code whose changes have broken the most tests
```

`learn` maps your uncommitted changes (or changes since a revision) onto functions, maps the
failing tests onto test functions, and adds `(:Function)-[:BROKE {times, last_ts}]->(:Function)`
for each pair. From then on, a report on that code lists those tests first in the `pytest`
command, even when no call path reaches them, raises the score of every dependent those tests
cover, and adds a risk reason. Breakages go to `name.breaks.jsonl` next to the store and are
replayed on rebuilds, like decisions. Agents report failures with the `record_test_failures` tool.

### Claims for parallel work

```sh
blast claim term_len --agent fix-wrapping -m "measure emoji width" --ttl 45
#   claimed term_len and 16 dependents for 45 minutes (claim 1d15df502a)
blast claim wrap_text --agent docs-bot
#   they reach yours  fix-wrapping (measure emoji width): wrap_text
blast claims                         # who is working on what
blast release 1d15df502a             # or: blast release --agent fix-wrapping
```

A claim records `(:Claim)-[:CLAIMS {role}]->(:Function)` for the code being edited (`edit`) and
for its dependents two calls out (`affected`). A new claim is compared with every active claim
by someone else: **same code** (both edit it), **they reach yours** (your code is in their blast
radius) or **you reach theirs**. The check and the write happen in one Relate transaction, and
Relate admits one writer at a time, so two agents claiming at the same moment cannot both miss
each other. `--strict` refuses a claim on code someone else is editing (exit status 4). Claims
lapse after `--ttl` minutes, and impact reports list the ones touching their code. Agents use
the `claim_blast_radius`, `release_claim` and `list_claims` tools.

Readers (`blast mcp`, `blast serve`) open the store per request and close it again, so claims,
decisions and breakages can be written while they run.

### A guard before each edit

```text
$ blast guard src/click/_termui_impl.py --line 260 --block-above 60
blast radius: ProgressBar.render_progress, risk 73/100 (high)
  decision: Prints the label only once when output is not a terminal, and redraws only when ...
  6 dependents, nearest ProgressBar.generator, ProgressBar.render_finish, ProgressBar.update; ...
  stopped: risk is above 60; confirm this edit with the person you are working for
```

Many coding agents can run a command before every file edit and pass the edit to it as JSON on
stdin. Point that hook at `blast guard --stdin`: it reads `file_path` (and `old_string`, to find
the exact function), stays silent for files it does not know and for quiet, low-risk code, and
otherwise prints the briefing on stderr, which the agent reads before it edits. `--block-above N`
and `--block-on-claims` exit with status 2 to stop the edit; `--agent` keeps an agent's own
claims from counting against it. Problems with the store never block an edit.

### From a coding agent

`blast mcp` serves the store over MCP on stdio, read-only. Add it to any MCP client:

```json
{
  "mcpServers": {
    "blast-radius": {
      "command": "blast",
      "args": ["mcp", "--store", "blast-radius.rl", "--repo", "."]
    }
  }
}
```

Tools: `blast_radius` (target), `blast_radius_of_diff` (uncommitted or since a revision),
`find_code`, `hotspots`, `hidden_coupling`, `record_decision`, `search_decisions`,
`record_test_failures`, `claim_blast_radius`, `release_claim` and `list_claims`.
An agent that makes a deliberate choice can record it with `record_decision`, and the next
agent to touch that code reads it in its `blast_radius` report. Every list is bounded by `limit` and reports `total` and
`truncated`. A target that does not resolve returns an error code with candidate ids to retry
with, never a guess. [`integrations/skill/SKILL.md`](integrations/skill/SKILL.md) is a
ready-made agent skill describing when to call it.

The Relate CLI can open the same file directly:

```sh
relate query --database data/click.rl --read-only --mode table \
  "MATCH (f:File)<-[r:CO_CHANGES_WITH]-(:File {path: 'src/click/parser.py'}) RETURN f.path, r.confidence"
```

### Output

`--json` returns one object with the same shape everywhere (CLI, MCP, HTML view):

```text
target       {query, kind, functions, changed: {total, items, truncated}}
risk         {score, level, reasons[]}
dependents   {total, truncated, items[{id, path, lineno, depth, confidence, score, test_count, via[]}]}
tests        {total, truncated, items[{id, path, depth, covers}], command}
blind_spots  {total, truncated, items[], note}
co_change    {total, truncated, items[{path, commits, confidence, hidden}]}
decisions    {total, truncated, items[{id, text, author, ts, commit, about[], direct}]}
escalation   {total, truncated, items[{step, who, kind, why}]}
reviewers    {total, truncated, items[{name, score, commits, last_ts, knows[]}]}
history      {total, truncated, items[{sha, subject, ts, is_fix, author, refs[]}]}
```

A full example is in [`examples/term_len.json`](examples/term_len.json), and the HTML view
of it is [`examples/term_len.html`](examples/term_len.html).

## Where the data lives

- **`data/click.rl`**: the persistent Relate store, a single file. Built from
  `pallets/click` at commit `08b803cf32ce` with `--max-commits 5000` (2,190 non-merge
  commits). It holds 1,186 functions, 2,423 call edges, 9,096 test-reach edges,
  5,074 function-level modifications and 257 co-change pairs. `make store` rebuilds it.
- **`data/click.decisions.jsonl`**: the decision journal for that store.
- **`examples/`**: text, JSON and HTML output for `term_len`, produced from that store.
- **`docs/`**: the static snapshot GitHub Pages serves (`make site` rebuilds it) and the
  README's screenshots.
- Your own stores go wherever `--store` or `$BLAST_RADIUS_STORE` points (default
  `./blast-radius.rl`). They are ignored by git.

## How good is the prediction?

`blast backtest` treats every past commit as a prediction: if this change causes trouble, it
will show up inside its blast radius. It then looks at the fix commits in the 30 days after it
and asks where those fixes landed. On click's history:

```text
$ blast --store data/click.rl backtest
176 commits, each scored against the fixes in the 30 days after it

Where the later fixes landed, by file:
  inside the blast radius         60%   (5.2 files predicted on average)
  in the files the commit changed 22%   (1.3 files)
  by chance, same number of files 34%   (of 17)
```

So the blast radius finds almost three times as many of the files that later needed fixing as
the diff alone, and clearly more than picking the same number of files at random. At function
level the numbers are small (7% against 4%), because most fixes in a busy project are unrelated
to the commit just before them; the gain is still there. The command also prints a few commits
where the radius named the exact function a later fix changed, with the call chain that led
there. Today's graph stands in for the code at each past commit, so read the numbers as an
estimate. `--window`, `--last` and `--depth` change the setup; `--json` returns everything.

## How far it scales

Measured on a 4-core Linux machine with 15 GB of memory, reading up to 2,000 commits of history,
on each project's main branch as of 8 December 2026 (click as in the store committed in `data/`,
with all 2,190 of its commits):

| Repository | Language | Functions | Call edges | Test-reach edges | Build | Peak memory | Store | Load | Report in the explorer |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| pallets/click | Python | 1,186 | 2,423 | 9,096 | 10 s | 120 MB | 14 MB | 0.2 s | 0.4 s |
| expressjs/express | JavaScript | 1,242 | 1,245 | 2,883 | 4 s | 100 MB | 13 MB | 0.2 s | 0.3 s |
| sindresorhus/ky | TypeScript | 1,387 | 1,502 | 16,660 | 6 s | 115 MB | 15 MB | 0.2 s | 0.4 s |
| django/django | Python | 31,174 | 61,316 | 386,661 | 70 s | 710 MB | 214 MB | 2 s | under 0.1 s |
| microsoft/vscode | TypeScript | 203,072 | 674,128 | 3,409,194 | 13 min | 4.3 GB | 403 MB | 14 s | 0.2 to 0.4 s |

"Load" is reading the store into memory, which Relate does once when it opens a file; every
CLI command pays it, and the explorer pays it once and then keeps the store open (see
[The explorer](#the-explorer)). "Report in the explorer" is the time to build a full report
page after that (a small store is opened afresh for each page, so its figure includes the
load). For VS Code, `escapeRegExpCharacters` (196 dependents) and all of
`strings.ts` (100 functions, 3,500 dependents). The front page's graph-wide counts take a few
seconds once, then are kept.

The VS Code build splits into reading the code (about 50 s), mapping 2,000 commits onto
functions version by version (about 5 minutes), writing the graph (2 minutes) and working out
which tests reach which code (3.5 minutes, 3.4 million edges). `--max-commits` trades history
for time.

These runs changed the code in four places, each checked to give the same answers as before:

- **Test reach** was one variable-length Cypher match; on Django it was still running after
  20 minutes. It is now a breadth-first walk over the call edges already in memory, streamed
  into the store in batches.
- **Commit size.** Relate refuses a single commit over 256 MB, which VS Code's graph passes,
  so a build commits every 20,000 rows into its scratch file, which only replaces the real
  store once it is complete.
- **Dependents** were one variable-length match from every function in the graph towards the
  target. They are now walked outwards from the target one hop at a time, each hop a single
  anchored query: on VS Code, 3.3 s became 0.01 s for the same rows.
- **Small queries with large plans.** A grouped count over every relationship (front page)
  and a labelled join on breakage edges each took over ten seconds on VS Code; each now asks
  the engine a question it answers from its indexes.

## Accuracy and limits

Blast Radius reads code; it does not run it. Calls through untyped variables, dynamic
dispatch on objects it cannot type, `getattr`, and callbacks passed as values are missed or
linked only when the method name is rare in the project. That makes the blast radius a lower
bound and the blind spots an upper bound. Each edge carries `how` it was resolved so the
weaker ones can be filtered. JavaScript is harder to read statically than Python: calls on
values with no import or type behind them are linked only when the method name is rare in the
project, and very common names (`push`, `then`, `map`, ...) are never guessed. Python,
JavaScript and TypeScript are analysed; other languages get history (co-change, ownership,
experts) but no call graph.

## Development

```sh
make check      # ruff and the test suite
make demo       # run the committed store end to end
make serve      # open the explorer on the committed store
```

The tests build a small repository with known history and a CODEOWNERS file in a temporary
directory, and check parsing, history mining, every report section, decision memory (including
a locked store and a rebuild), the CLI, the MCP server, the HTML view and the explorer (over a
real HTTP connection) against it. CI runs them on Linux and macOS with Python 3.10, 3.12 and
3.13, and checks that the committed store and its example decisions still open with the
current code. A separate job drives the explorer in Chromium with Playwright: the graph
draws with its labels, clicking a function opens its report, opening another project works
(and a bad path fails with a clear message), and a phone-sized screen does not scroll sideways.
Run those locally with `pip install playwright`, then `python -m playwright install chromium`
and `pytest tests/test_browser.py`.

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT
