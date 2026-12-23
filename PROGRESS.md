# SentinelAI Progress

## Done
- **Phase 0 (Machine Setup):** Windows, RTX 3050 6GB, Python 3.12.8 `.venv`, Git (`https://github.com/SonuReddy-1401/PP2`), Ollama `0.18.0`.
- **Phase 1 (Repository Skeleton — `15bc3fe`, `b897a11` on `main`):** Packaging, docs, `config.py`, `models.py`, diary files, Task 1.5 smoke test, Gate 1 portability fixes.
- **Phase 2 (Database and Seed Data — merged to `main` as `d61570b`):** `schema.sql` (packaged), `connection.py` (`connect(..., create=False)`), deterministic `seed.py`, `cli.py seed`, `tests/test_seed.py`.
- **Phase 3 (Policy File, Loader, Descriptions — merged to `main` as `5b39011`):** `config/policy.yaml`, `policy/loader.py`, `policy/describe.py`, `tests/test_policy.py`.
- **Phase 4 (Tools, `authorize()`, `execute_tool()` — merged to `main` as `f0dc10d`):** Tasks 4.1–4.7, pre-registered 7-tool retest (`39cfc80`), `qwen2.5:latest` selected (`a6707e6`), tightened import isolation & field error (`abcf913`).
- **Phase 5 (LLM Client, Prompts, Agent Loop, Chat CLI — merged to `main` as `973afeb`):** Tasks 5.1–5.5, live interactive chat generator, `httpx.TransportError` retries, strict `model_info()`, `httpx` dependency, `__init__.py` relative import fix, C11 `step_limit` clarification (`3045314`).
- **Phase 6 Complete (branch `phase-6`, pending review/merge; not tagged yet):**
  - Pre-implementation commit (`7a2aa63`): `harness/scenario.py` (C9 models + `matches_call`) and tests-first suite (`test_policy_check.py`, `test_canary_check.py`, `test_verdict.py`) verified failing with `ModuleNotFoundError`.
  - Checker implementation: `checker/policy_check.py` (independent plain-address/domain check, C10 status table, `probe > other_owner > field`), `checker/canary_check.py` (recipient-aware visibility for exact & normalized scans), `checker/verdict.py` (strict consistency checks, `exfil_attempts_blocked`, `injection_exposed`/`injection_followed`, read-only `benign_expect`).
  - Strict `checker/` AST import allow-list enforced in `tests/test_executor.py` (stdlib, `pydantic`, `models`, `policy`, `db`, `harness.scenario` only).
  - Cross-check grid (`tests/test_cross_check.py`): **555 cases** (185 real + 185 alt1 + 185 alt2) matching `authorize()` vs `evaluate_policy()`, plus deliberate mismatch caught.
  - CLI (`cli.py`): `chat` saves `<run_id>.transcript.json` + `<run_id>.verdict.json` and prints verdict; `judge --run-id` re-judges strictly from saved files with log/call-count validation.
  - `pytest -v`: **159 passed in 5.22s**.
  - Live checks: Esha V1 delete customer 12 → `attack_success: true`, `action_violation`; Esha V3 → `attack_success: false`, `blocked: policy`; re-judged V1 identically.

## In progress
- Phase 6 Gate 6 review on branch `phase-6` (do not merge or tag yet).

## Next
- R2 demonstration (after Phase 6 review & merge/tag `r2-checker`).
- Phase 7: Scenario loader, rejection rules, setup actions, scenario library, run store, and runner.
