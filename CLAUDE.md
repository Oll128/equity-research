# CLAUDE.md

Instructions for Claude Code when working in this repository.

## Workflows, agents, tools

The project keeps three things apart:

- **Workflows** (`workflows/`): Markdown operating procedures. Each one sets out the objective, its
  inputs, which tools to run, the expected outputs, how to handle edge cases and how to verify the
  result. Prompts and JSON schemas for the LLM steps sit next to them.
- **Agent** (Claude): reads the relevant workflow, runs the tools in order, handles failures and
  asks when a decision belongs to the user.
- **Tools** (`tools/`): deterministic Python that does the work, such as fetching data, comparing
  quarters and rendering the page.

Why: a model that does every step itself compounds its errors. Five steps at 90% accuracy each
succeed only 59% of the time. So the model only reads and judges, and code does the fetching,
arithmetic, comparison and rendering.

## Rules

- **Check `tools/` before writing a new script.**
- **Paid API calls:** quote the estimated cost and wait for approval before running. The tracker's
  `extract` and `match` commands need `--yes`, and `--dry-run` prints the estimate.
- **Keep workflows current** when a tool's behaviour or a known constraint changes. Don't overwrite
  one without asking.
- **Secrets live only in `.env`.** Never hard-code a key or a personal contact.
- **Tools degrade rather than abort.** A missing optional input renders as "data unavailable".
- **The LLM only copies numbers as stated.** All arithmetic and comparison is done in Python, and
  every extracted quote is verified against the turn it cites.

## Running

```bash
python tools/<tool>.py [args]        # always from the repo root (tools import each other by name)
python -m pytest tests -q            # offline test suite
```

Outputs are date-stamped JSON/HTML in `.tmp/`, which is disposable. Local source data lives in
`data/ai_capital/`. Both are gitignored.
