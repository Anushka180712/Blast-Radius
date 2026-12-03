# Contributing

Thanks for taking the time to improve Blast Radius.

## Getting set up

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt -e .
make check
```

`make check` runs `ruff check`, `ruff format --check` and the test suite. CI runs the same
commands, so a green `make check` locally is a good sign the pull request will pass.

## Making changes

- Keep pull requests focused on one change and describe the behaviour before and after.
- Add or update a test in `tests/`. The `repo` fixture in `tests/conftest.py` builds a small
  repository with known history; extend it when a new case needs more code or commits.
- All Cypher takes its values as parameters. Never format user input into query text.
- Keep the store schema and `SCHEMA_VERSION` in `blast_radius/store.py` in step. If you change
  what ingestion writes, bump the version and rebuild `data/click.rl` with `make store`.
- The HTML view must stay a single file with no network requests.

## Reporting problems

Open an issue with the command you ran, what you expected, and what happened. For wrong
dependents or tests, the `via` chain in `blast impact <target> --json` usually shows which
edge is at fault, and including it saves a lot of guesswork.
