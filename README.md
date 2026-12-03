# Blast Radius

Know what a change will touch before you make it: the code that depends on it, the tests that
reach it, the callers no test reaches, the files that quietly change with it, and the people
who know it best.

![The blast radius of click's term_len function](docs/view.png)

## Try it in a minute

The repository ships with a graph of [pallets/click](https://github.com/pallets/click), so there
is nothing to build first.

```sh
git clone https://github.com/Anushka180712/Blast-Radius.git && cd Blast-Radius
python3 -m venv .venv && . .venv/bin/activate
pip install -e .
blast --store data/click.rl serve --open
```

That opens <http://localhost:8765>: search for any function, read its report, and click through
the graph from one caller to the next. The same answers are available at the terminal:

```text
$ blast --store data/click.rl impact term_len
click._compat:term_len   risk 47/100 (medium)
src/click/_compat.py:536   term_len(x: str) -> int

  why  22 functions depend on this code
       8 of them are not reached by any test
       1 file usually changes alongside it with no import linking them

Depends on it (22)  showing 5 of 22
  ProgressBar.render_progress  direct  untested
  HelpFormatter.write_dl       direct  3 tests
  wrap_text                    direct  18 tests
  ...
```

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
  imports), the test suite's reach into it, and its history (commits, the functions each
  commit modified, authors, referenced issues, and file co-change). Everything is queried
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
| Vector index and `SEARCH` | `blast find` and "did you mean" suggestions |
| Parameters everywhere | no query text is ever built from user input |

## Architecture

```mermaid
flowchart LR
    subgraph Ingest
        A[Python source] -->|ast| P[pyparse.py<br/>modules, classes,<br/>functions, calls]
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
| `gitlog.py` | Reads `git log --numstat` and `git log -p -U0`, fetches each post-commit blob through one `git cat-file --batch` process, and maps hunks onto that version's functions. |
| `embed.py` | Dependency-free 256-dimension vectors from identifier sub-words and trigrams. |
| `ingest.py` | Writes the graph in batches, derives edges with Cypher, and swaps the finished file into place. |
| `impact.py` | Target resolution, the four signals, ranking, risk score, hotspots. |
| `diff.py` | Maps `git diff -U0` hunks onto functions in the current tree. |
| `cli.py`, `render.py` | The `blast` command and its terminal output. |
| `mcp_server.py` | A small MCP server over stdio with no third-party dependency. |
| `view.py`, `assets/` | The report page and its radial graph, with styles and scripts inlined so one file works offline. |
| `serve.py` | `blast serve`: a read-only explorer on loopback, built on the standard library's HTTP server. |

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
```

Authors are keyed by a one-way hash of their email; addresses are never written to the store.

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

**Risk** is a 0–100 score built from the number of dependents, the untested share, whether any
test reaches the change directly, the share of past changes that were fixes, and hidden
coupling. It always comes with the sentences that produced it.

## Setup and run

Prerequisites: Python 3.10 or newer and git.

```sh
git clone https://github.com/Anushka180712/Blast-Radius.git
cd Blast-Radius
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt -e .
```

(`make install` does the same.)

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

**Build a store for your own project:**

```sh
blast -v ingest path/to/repo --store myproject.rl
cd path/to/repo
blast --store ../myproject.rl diff            # blast radius of your uncommitted changes
blast --store ../myproject.rl diff HEAD~3     # or of the last three commits
```

Ingesting click (1,186 functions, 2,190 commits) takes about 20 seconds on a laptop.

### The explorer

![The explorer's front page for click](docs/explore.png)

`blast serve` starts with the places a change travels furthest and the hidden file pairs. Every
function name is a link to its own report; in the graph, click a node to pin its call chain and
follow "Open its blast radius", or double-click it. Press `/` to jump to the search box. The
server binds to `127.0.0.1`, opens the store read-only, refuses requests addressed to any other
host name, and sends a strict content security policy. It is meant for your own machine.

### In CI

`--max-risk` makes `impact` and `diff` exit with status 3 when the score is above a limit, so a
pipeline can ask for a closer review of far-reaching changes:

```yaml
- run: blast ingest . --store blast-radius.rl
- run: blast --store blast-radius.rl diff origin/${{ github.base_ref }} --max-risk 60
```

Check out with `fetch-depth: 0` so the history signals have something to read.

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
`find_code`, `hotspots` and `hidden_coupling`. Every list is bounded by `limit` and reports `total` and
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
- **`examples/`**: text, JSON and HTML output for `term_len`, produced from that store.
- Your own stores go wherever `--store` or `$BLAST_RADIUS_STORE` points (default
  `./blast-radius.rl`). They are ignored by git.

## Accuracy and limits

Blast Radius reads code; it does not run it. Calls through untyped variables, dynamic
dispatch on objects it cannot type, `getattr`, and callbacks passed as values are missed or
linked only when the method name is rare in the project. That makes the blast radius a lower
bound and the blind spots an upper bound. Each edge carries `how` it was resolved so the
weaker ones can be filtered. Only Python is analysed today; history mining works for any
language, so co-change and ownership are available for every file in a repository.

## Development

```sh
make check      # ruff and the test suite
make demo       # run the committed store end to end
make serve      # open the explorer on the committed store
```

The tests build a small repository with known history in a temporary directory and check
parsing, history mining, every report section, the CLI, the MCP server, the HTML view and the
explorer (including a real HTTP round trip) against it. CI runs them on Linux and macOS with Python 3.10, 3.12 and 3.13, and checks that
the committed store still opens with the current code.

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT
