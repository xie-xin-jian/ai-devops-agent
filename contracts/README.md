# Frozen contract surface

These files are generated from the **legacy** code by `scripts/contract_surface.py`.
They are the definition of "behaviour preserved": every refactoring step must keep
these snapshots unchanged unless the change is an intentional, documented product
decision (then regenerate in the same PR and explain why).

| file | source of truth | what it freezes |
| --- | --- | --- |
| `golden/tools.json` | `agent/tools/*.py`, `agent/targets/tools.py` | tool names, descriptions, required args, property schemas |
| `golden/events.json` | `agent/core/*.py` (`Dict` with a string `type`) | SSE event types and their payload fields |
| `golden/routes.json` | `api/routes/*.py`, `api/app.py` | method + path + handler for all 52 routes |
| `golden/config.json` | `agent/platform/config.py` | every env var the code reads, with its default |
| `golden/manifest.json` | — | sha256 of the four files above |

## Regenerate

```bash
python scripts/contract_surface.py            # rewrite golden/*.json
python scripts/contract_surface.py --check    # CI: fail if goldens are stale
python scripts/contract_surface.py --print tools
```

## Rules

1. **Never hand-edit** `golden/*.json`; regenerate and review the diff.
2. A diff in `tools.json`/`events.json` means a client-facing contract change —
   it must be listed in the PR description and in `docs/07-compatibility-matrix.md`.
3. `tests/contracts/test_golden_snapshot.py` runs `--check` and
   `tests/contracts/test_tool_parity.py` compares the *legacy* tool list with the
   *new* registry once it exists, so a tool silently dropped in the migration fails CI.
4. Five `*_SCHEMAS` aggregates are listed in `manifest.json.unresolved`: they are
   built by concatenating named lists and cannot be read as literals. Their concrete
   entries **are** captured individually, which is what parity is checked against.
