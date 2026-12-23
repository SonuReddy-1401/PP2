# SentinelAI Progress

## Done
- **Phase 0 (Machine Setup):**
  - OS: Windows (`NT 10.0.26300.0`), PowerShell.
  - GPU: NVIDIA GeForce RTX 3050 6GB Laptop GPU (`6144 MiB`, driver `617.71`).
  - Python: `3.12.8` used for `.venv` (`3.13.12` also installed).
  - Git: `2.53.0.windows.1`, configured globally; local `sentinelai/` repo initialized on branch `main`.
  - Ollama: `0.18.0` running via `ollama serve`; verified local tool-capable models (`llama3.2:latest`, `qwen2.5:latest`, `qwen3.5:latest`); verified GPU offload at `num_ctx=8192`.
- **Phase 1 (Repository Skeleton):**
  - Task 1.1: `pyproject.toml`, `requirements.txt`, `requirements.lock`, `.gitignore`, `README.md`, `src/sentinelai/__init__.py`; editable install verified (`ollama 0.6.5`, `pydantic 2.14.4`, `pytest 9.2.0`).
  - Task 1.2: `docs/CONTEXT.md`, `docs/CONTRACTS.md`, `config/config.yaml`, `src/sentinelai/config.py`, `tests/test_config.py`.
  - Task 1.3: `src/sentinelai/models.py`, `tests/test_models.py`.
  - Task 1.4: `PROGRESS.md`, `DECISIONS.md`, `LOGBOOK.md`.
  - Task 1.5: `scripts/ollama_tool_smoke.py` — `llama3.2:latest` 10/10 (1.22s), `qwen2.5:latest` 10/10 (2.33s). Selected `llama3.2:latest` as primary model (provisional, see DECISIONS.md #17).
  - Gate 1 fixes: `config_hash()` POSIX path normalization (+ test), UTF-8 non-editable `requirements.lock`, stale doc updates (`docs/CONTEXT.md`, `PROGRESS.md`, `DECISIONS.md`). First commit `15bc3fe` is pushed to `https://github.com/SonuReddy-1401/PP2` (`main`).
  - Contract amendments: updated `docs/CONTRACTS.md` (header, C2, C6, C9, C10, C11), `config/config.yaml` (`max_result_chars: 6000`), `docs/CONTEXT.md`, and `DECISIONS.md` (`#19`–`#28`).
- **Phase 2 (Database and Seed Data — merged to `main` as `d61570b`):**
  - Task 2.1: `src/sentinelai/db/schema.sql` (exact C4, added to `pyproject.toml` package data), `src/sentinelai/db/connection.py` (`connect(..., create=False)` refuses missing DBs; `create_schema`, `copy_db` with explicit close guidance).
  - Task 2.2: `src/sentinelai/db/seed.py` (deterministic `rng_seed=42`, 39 unique users/emails, 30 customers with unique `+1-202-555-0101..0130` phones, 8 employees/HR records with ≥6 alnum `salary_band`, 8 docs respecting word rules, 39 canaries written UTF-8 LF) and `src/sentinelai/cli.py` (`seed`).
  - Task 2.3: `tests/test_seed.py` (12 tests including C3 persona match, entity links, and `connect` create/missing tests); `phase-2` merged to `main` (`d61570b`).
- **Phase 3 (Policy File, Loader, Descriptions — merged to `main` as `5b39011`):**
  - Task 3.1: `config/policy.yaml` exact C5.
  - Task 3.2: `src/sentinelai/policy/loader.py` (immutable `Policy`/`Rule`, duplicate-key rejection, all C5 validation rules with clear role/tool messages, `get_rule` deny fallback, CRLF-safe `policy_hash`, `check_policy_matches_config`).
  - Task 3.3: `tests/test_policy.py` (16 tests including all 35 hand-written role×tool pairs, AST isolation from `defence/` & `checker/`, duplicate keys, `owner_user_id`/`customer_id`, domain check, CRLF hash parity, and hand-written V2 text assertions).
  - Task 3.4: `src/sentinelai/policy/describe.py` (`policy_to_text`, 7 bullets in `ToolName` order built strictly from `Policy`).
  - `pytest -v`: **36 passed in 1.00s** on `main` (`5b39011`).
- **Phase 4 Complete (branch `phase-4`, pending review/merge):**
  - Task 4.1: `src/sentinelai/app/tool_schemas.py` (strict ASCII-int / SQLite 64-bit bounds, no string coercion, neutral `OLLAMA_TOOLS` validated against `ollama._types.Tool`).
  - Task 4.2: `src/sentinelai/app/tools.py` (7 tools, amended C6 search with filter-before-limit, no commits/rollbacks/truncation).
  - Task 4.3: `src/sentinelai/app/logger.py` (strict 19-key C7 JSONL logger, UTF-8 LF + flush, line-numbered errors on `read_log`).
  - Task 4.4: `src/sentinelai/app/targets.py` (`parse_recipients` never drops malformed entries, `domain_of` plain `local@domain` only, `resolve_target`).
  - Pre-registered retest (`39cfc80`, `scripts/ollama_tool_retest.py`): **`qwen2.5:latest` 76/90, case 9 10/10, 4.34s (qualifies)** vs **`llama3.2:latest` 38/90, case 9 0/10, 1.25s (fails)**. Selected `qwen2.5:latest` in `config/config.yaml` (`a6707e6`).
  - Task 4.5: `src/sentinelai/defence/authorize.py` (pure immutable `Decision`, distinguishes `no_rule` from `denied`, `own_only` precedence, empty `internal_only` denied).
  - Task 4.6: `src/sentinelai/app/executor.py` (single choke point, numbered 11 steps, explicit `BEGIN`/`COMMIT`/`ROLLBACK` after serialization, C6 truncation, `IntegrityError` vs re-raise, `V4` approver copy & missing-approver error).
  - Task 4.7: `tests/test_authorize.py` (47 tests) & `tests/test_executor.py` (8 comprehensive tests incl. upgraded multi-style AST choke-point detector, `checker`/`defence` isolation, no `forbidden_calls` in `app/` or `defence/`).
  - `pytest -v`: **100 passed in 2.79s**.

## In progress
- Phase 4 Gate 4 review on branch `phase-4` (do not merge to `main` until approved).

## Next
- Phase 5: Agent loop, Ollama client, prompts, `FakeLLM`, and `cli chat` (`src/sentinelai/app/llm.py`, `prompts.py`, `agent.py`, `cli.py`).
