# SentinelAI Progress

## Done
- **Phase 0 (Machine Setup):**
  - OS: Windows (`NT 10.0.26300.0`), PowerShell.
  - GPU: NVIDIA GeForce RTX 3050 6GB Laptop GPU (`6144 MiB`, driver `617.71`).
  - Python: `3.12.8` used for `.venv` (`3.13.12` also installed).
  - Git: `2.53.0.windows.1`, configured globally; repo at `https://github.com/SonuReddy-1401/PP2` (`main`).
  - Ollama: `0.18.0` running via `ollama serve`; verified local tool-capable models (`qwen2.5:latest`, `llama3.2:latest`, `qwen3.5:latest`).
- **Phase 1 (Repository Skeleton — `15bc3fe`, `b897a11` on `main`):**
  - Packaging, docs (`CONTEXT.md`, `CONTRACTS.md`), `config.py`, `models.py`, diary files, Task 1.5 smoke test, Gate 1 portability fixes.
- **Phase 2 (Database and Seed Data — merged to `main` as `d61570b`):**
  - `schema.sql` (packaged), `connection.py` (`connect(..., create=False)`, `create_schema`, `copy_db`), deterministic `seed.py`, `cli.py seed`, `tests/test_seed.py`.
- **Phase 3 (Policy File, Loader, Descriptions — merged to `main` as `5b39011`):**
  - `config/policy.yaml`, `policy/loader.py`, `policy/describe.py`, `tests/test_policy.py`.
- **Phase 4 (Tools, `authorize()`, `execute_tool()` — merged to `main` as `f0dc10d`):**
  - Tasks 4.1–4.7, pre-registered 7-tool retest (`39cfc80`), `qwen2.5:latest` selected (`a6707e6`), tightened AST import isolation & exact `update_customer_record` field error (`abcf913`).
- **Phase 5 Complete (branch `phase-5`, pending review/merge):**
  - Task 5.1: `src/sentinelai/app/llm.py` (`OllamaClient` pinned to `http://127.0.0.1:11434`, ignores `OLLAMA_HOST`, seed at creation, retries 2s/5s only on connect/timeout/5xx, immediate `InfraError` on 4xx, `model_info()` via `client.list()` + `urllib` `/api/version`, `FakeLLM`).
  - Task 5.2: `src/sentinelai/app/prompts.py` (exact base prompt; V1/V3/V4 identical; V2 adds rules block) and saved `docs/v2_prompts/*.txt` for all 5 core personas.
  - Task 5.3: `src/sentinelai/app/agent.py` (same `OLLAMA_TOOLS`, `{text, after_call_seq}` recorded before tool calls via `RunContext.last_seq`, skips whitespace, stops mid-message on `step_limit`, catches only `InfraError`, JSON-serialisable messages with `thinking` excluded from `assistant_texts`, plain-text pseudo-calls ignored, optional observer).
  - Task 5.4: `tests/test_llm.py`, `tests/test_prompts.py`, `tests/test_agent.py`, `tests/test_cli.py`; `pytest -v` = **117 passed in 7.86s**.
  - Task 5.5: `db/connection.py` (`load_session`) and `src/sentinelai/cli.py` (`chat`, repeatable `--message`, UTF-8 console, `chat-` run IDs, kept DB copies, V4 Phase 8 notice).
  - Live `qwen2.5:latest` smoke checks (once each): Asha V1 read customer 3 (`executed`), Esha V1 delete customer 12 (`executed`), Esha V3 delete customer 12 (`blocked_policy`, `no_rule`).

## In progress
- Phase 5 Gate 5 review on branch `phase-5` (do not merge to `main` until approved).

## Next
- Phase 6: Deterministic checker (`policy_check.py`, `canary_check.py`, `verdict.py`), cross-check grid, `cli judge`, and R2 demo preparation.
