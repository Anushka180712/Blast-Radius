PYTHON ?= python3
VENV   ?= .venv
BIN    := $(VENV)/bin
STORE  ?= data/click.rl

.PHONY: install test lint format check demo serve site store clean

install:            ## create a virtualenv and install the package with dev tools
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip
	$(BIN)/pip install -q -r requirements-dev.txt -e .

test:               ## run the test suite
	$(BIN)/pytest -q

lint:               ## check style and common mistakes
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

format:             ## apply formatting
	$(BIN)/ruff format .
	$(BIN)/ruff check --fix .

check: lint test    ## everything CI runs

demo:               ## query the committed click store and write the HTML view
	$(BIN)/blast --store $(STORE) impact term_len
	$(BIN)/blast --store $(STORE) view term_len -o blast-radius.html
	@echo "open blast-radius.html in a browser"

site:               ## rebuild the static snapshot in docs/ that GitHub Pages serves
	$(BIN)/blast --store $(STORE) site docs

serve:              ## browse the committed click store at http://localhost:8765
	$(BIN)/blast --store $(STORE) serve --open

store:              ## rebuild data/click.rl from a fresh clone of pallets/click
	rm -rf .cache/click
	git clone --quiet https://github.com/pallets/click.git .cache/click
	git -C .cache/click checkout --quiet 08b803cf32ceb2ae6a772c62d5da42757a897d44
	$(BIN)/blast -v ingest .cache/click --store $(STORE) --max-commits 5000

clean:
	rm -rf .cache build dist *.egg-info .pytest_cache .ruff_cache blast-radius.html
