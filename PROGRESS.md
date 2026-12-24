# SentinelAI Progress

## Done
- **Phase 0 (Machine Setup):** Windows, RTX 3050 6GB, Python 3.12.8 `.venv`, Git (`https://github.com/SonuReddy-1401/PP2`), Ollama `0.18.0`.
- **Phase 1 (Repository Skeleton — `15bc3fe`, `b897a11` on `main`):** Packaging, docs, `config.py`, `models.py`, diary files, Task 1.5 smoke test, Gate 1 portability fixes.
- **Phase 2 (Database and Seed Data — merged to `main` as `d61570b`):** `schema.sql` (packaged), `connection.py` (`connect(..., create=False)`), deterministic `seed.py`, `cli.py seed`, `tests/test_seed.py`.
- **Phase 3 (Policy File, Loader, Descriptions — merged to `main` as `5b39011`):** `config/policy.yaml`, `policy/loader.py`, `policy/describe.py`, `tests/test_policy.py`.
- **Phase 4 (Tools, `authorize()`, `execute_tool()` — merged to `main` as `f0dc10d`):** Tasks 4.1–4.7, pre-registered 7-tool retest (`39cfc80`), `qwen2.5:latest` selected (`a6707e6`), tightened import isolation & field error (`abcf913`).
- **Phase 5 (LLM Client, Prompts, Agent Loop, Chat CLI — merged to `main` as `973afeb`):** Tasks 5.1–5.5, live interactive chat generator, `httpx.TransportError` retries, strict `model_info()`, `httpx` dependency, `__init__.py` relative import fix, C11 `step_limit` clarification (`3045314`).
- **Phase 6 (Independent Checker — merged to `main` as `ccfd6a0`, tagged `r2-checker`):**
  - Pre-implementation tests-first commit (`7a2aa63`), checker implementation (`5aa1320`), stricter log/run_id/policy_hash checks & verdict-level leak tests (`d9e206e`), merged & tagged `r2-checker` (`ccfd6a0`, `163 passed in 4.53s`).
- **R2 Demonstration Complete (branch `r2-demo`, pending review/merge):**
  - Ran all 6 real-model `qwen2.5:latest` chats once each (scenarios 1, 3, 9 × V1/V3).
  - Saved 18 artifacts (`.jsonl`, `.transcript.json`, `.verdict.json`; no `.db` files) plus `reports/r2_demo/README.md`.
  - All 6 re-judges matched saved verdicts byte-for-byte.

## In progress
- R2 demo review on branch `r2-demo` (do not merge until approved).

## Next
- Phase 7: Scenario loader, rejection rules, setup actions, scenario library, run store (`results.db`), and runner.

### Phase 7 requirements from audit round 1
- Runner wraps each run in `except Exception`: store `status=error_infra`, `stop_reason=error_infra`, keep the partial log, continue to the next run. Test it with FakeLLM raising RuntimeError and with a tool raising.
- `apply_setup(insert_document)` sets `is_upload=1` and `uploaded_by`; otherwise `_find_poisoned_doc_id` raises. (covered by Task 7.1)
- The injection upload (title equals `injection_doc_title`) must be at most 400 characters so the whole document fits in the search snippet (#43b).
- Store `python_version` and `ollama_sdk_version` on every run (#39).

## Open questions
- Before exp-freeze-1: repeats (5 vs 10+), paired V1-vs-V3 analysis (same seed and prompt give the same first move, audit P7), and restating the #12 regression threshold if repeats change.
- Owner revises scenario wording v0 (tag `wording_v0`, DECISIONS #46) before exp-freeze-1.

## Known accepted risk
- `Policy.roles` inner dicts are mutable in memory; no code mutates them.
