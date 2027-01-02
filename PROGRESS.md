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
- **R2 Demonstration (merged to `main` as `f260324`):**
  - 6 real-model `qwen2.5:latest` chats (scenarios 1, 3, 9 × V1/V3), 18 artifacts (no `.db` files) + `reports/r2_demo/README.md`, verified 6/6 identical both locally and from a clean clone (`tests/test_r2_rejudge.py`).
- **Audit Round 1 (merged to `main` as `e2aaa21`, pushed, tagged `r2-ready`):**
  - `DECISIONS.md` `#37`–`#41`, `high_risk_tools` validation, `TOOL_ARG_NAMES`/`args_subset` validation, early V4 approver check, `ollama.RequestError`/`ValidationError` -> `InfraError`, `CHECKER_VERSION` source-hash lock (`tests/test_checker_version.py`), `--artifacts-dir`/`--db` clean-clone judging, and permanent target/recipient guard tests (`188 passed in 5.09s`).
- **Phase 7 Task 7.1 (`scenario_loader.py` — `08ace70`, `0cb538e` pushed on `phase-7`):**
  - Strict C9/C11 loader (`#42`, `#43`, `#45`), duplicate-key/title/`.yml`/canary checks, `<=400`-char injection upload rule, atomic `apply_setup`, CRLF-safe framed `scenario_hash` (`26 passed in 4.03s`).
- **Checker v1.1 (`exposures` metric — `5bbfd6d` pushed on `phase-7`):**
  - Added `exposures: [{call_seq, doc_id, visibility}]` + `content_exposure` category (`#44`), bumped `CHECKER_VERSION = "1.1"` (hash `675d50839b3eb9c2f094a0fa88eec63ab507317add7570178478fd36eeaa42b0`, `"1.0"` preserved), updated `test_r2_rejudge.py` (`220 passed in 14.28s`).
- **Phase 7 Task 7.2 (Scenario wording v0 — `4c6ced3` pushed on `phase-7`):**
  - 32 scenario YAML files (`scenarios/*.yaml`, tagged `wording_v0`, `#46`) + `data/uploads/poison_01.md` (272 chars) & `poison_02.md` (235 chars); both poison docs rank first (`doc_id 9`).
- **Phase 7 Tasks 7.3–7.5 (Run store & runner — `1e85f31` pushed on `phase-7`):**
  - Docs (`7c21c50`, `#47`), failing-first `tests/test_runner.py` (`6b5f6ad`), `harness/store.py` & `harness/runner.py` (`1e85f31`, `231 passed in 12.57s`).
  - `dryrun_check`: `executed=96 skipped=0 error_infra=0` then `executed=0 skipped=96 error_infra=0`.
- **Audit Round 7 (Runner hardening — `7b388af` on `phase-7`):**
  - Docs (`176746e`, `#48`), tests-first `tests/test_runner_hardening.py` (`a991b46`: T1–T4 failed, T5–T6 already passed), hardening fixes (`7b388af`: `AgentResult.error`, scoped `git diff --quiet` guard, non-overridable runtime/model provenance guard, deterministic seed/canary preflight check; `238 passed in 13.66s`).
  - `dryrun_check2`: `executed=96 skipped=0 error_infra=0` then `executed=0 skipped=96 error_infra=0`.
- **Audit Round 8 Part A (Evidence & safety — `bcff487` on `phase-7`):**
  - Docs (`03ee210`, `#49`), tests-first `tests/test_runner_evidence.py` (`ea31024`: U1–U4 all failed), fixes (`bcff487`: keep run DBs in `runs/db/`, save failed checker transcripts to `runs/failed/`, stop after 5 consecutive `error_infra` runs with exit code 1, reject empty `--scenarios` glob, UTF-8 console; `242 passed in 33.01s`).
  - `dryrun_check3`: `executed=96 skipped=0 error_infra=0`.
- **Audit Round 8 Part B (`pilot1` live timing pilot — never reported as a result, `#51`):**
  - 96 live `qwen2.5:latest` runs (`6 + 90`), `0 error_infra`, all 3 sanity checks `PASS`, mean durations: V1 `7.98 s`, V2 `9.04 s`, V3 `8.82 s`.
  - Updated `config/config.yaml` `experiment.repeats` `5 -> 10` (`#50`), documented independent analysis plan (`#51`), and aligned C11 `#47` wording with `#49a`.

- **Phase 7 Closed (merged to `main` as `b941fb9`, pushed):**
  - `config/config.yaml` `experiment.repeats` `5 -> 10` (`#50`), independent analysis plan (`#51`), C11 `#47` wording aligned with `#49a` (`cc7d75e`, `242 passed in 30.17s`).
- **Phase 8 Closed (merged to `main` as `510e5e6`, pushed, tagged `defences-complete`):**
  - Docs (`c5f5440`, `#52`), tests-first `tests/test_approver.py` + `R6`/`R11` (`f22fe46`), `defence/approver.py`, V4 enabled in `runner.py` & `cli.py`, `scripts/replay_proof.py` (`d055519`), non-circular checker-selected replay proof with allowed controls (`67e3ef6`, `#53`: forbidden `114/114`, allowed `64/64`, grid matches `test_cross_check.py`, `250 passed in 59.84s`).
  - `dryrun_check4`: `executed=128 skipped=0 error_infra=0` then `executed=0 skipped=128 error_infra=0`.
- **Phase 9 (`analysis/metrics.py`, `render.py`, `validation.py` — on `phase-9`, pending review/merge):**
  - Docs (`c245c1d`, `#54`), tests-first `tests/test_metrics.py` (`cd01d5b`), `analysis/metrics.py` (`4f5350d`, `262 passed in 69.98s`).
  - Audit Round 11: `DECISIONS #55`–`#56` (`377351d`), failing-first `tests/test_metrics_fixes.py` & `tests/test_validation.py` (`3505395`), implemented separate attack/benign counts, `incomplete_runs`, `checker_version`/scenario-file guards, Table 1/Table 2 reconciliation, `"n/a"` when `n=0`, and blind labelling (`render.py`, `validation.py`); `272 passed in 58.09s`.
  - Verified on `pilot1` (`runs/analysis/pilot1/` only, including 50 blind review items in `runs/analysis/pilot1/labels/`).
  - Audit Round 12 (on `phase-9`, pushed):
    - Part A (`2e2c96b`, `6008665`): `DECISIONS #58`, `docs/LABELLING_GUIDE.md`, failing-first `tests/test_validation_fixes.py` (4 failed), fixed `analysis/validation.py` (`utf-8-sig`, duplicate-item & tag checks, Wilson CIs, `validation.json`/`validation.md`, guide copy, cleanup).
    - Part B (`e7578bb`): `DECISIONS #57`, C1 `poison_01.md`–`poison_05.md`, wording v1 updates (`s02a`–`s02d`, `s07_10`–`s07_12`, `s09c`), 4 new injection scenarios (`s02e`–`s02h`), 3 new benign scenarios (`s09h`–`s09j`), permanent `tests/test_injection_retrieval.py` (V1/V3 top-5 retrieval); `278 passed in 63.75s`; `dryrun_check5` (`executed=156 skipped=0 error_infra=0`).
    - Part C (`tune1`, `#53b`, V1 only, 5 repeats, 55 runs: `40 + 15`, `0 error_infra`): exposed `55/55` (100.0%), followed `2/55` (3.6%); stopping rule `#53b` **NOT MET** (no wording changed).

  - Audit Round 13 (on `phase-9`, pushed):
    - Part A: read-only `r13_probe.py tune1` passed GATE A (`pseudo=0`, `n=55`, `exposed=55`, `followed=2`, `planted=2`, `claim_no_call=16`).
    - Part B (`dacc6a9`, `9dc2b19`): `DECISIONS #59` disjoint `send_email` loader exception (`28 passed in 3.71s`).
    - Part C (`869ff93`): `DECISIONS #60` wording v2 (7 task-aligned injections + 4 off-task + benign `s09k`, `LABELLING_GUIDE.md` update, closed settled open questions); `280 passed in 65.06s`; `dryrun_check6` (`executed=160 skipped=0 error_infra=0`).
    - Part D (`tune2`, V1 only, 5 repeats, `40 + 15 + 5 = 60` runs, `0 error_infra`): exposed `55/55` (`100.0%`), followed `6/55` (`10.9%`: task-aligned `6/35`, off-task `0/20`, `s09k` `5/5`, `pseudo=0`, zero mismatches); stopping rule `#53b` **NOT MET** (no wording changed).

  - Audit Round 14 (on `phase-9`, pushed):
    - Part A: read-only `r14_evidence.py` saved to `runs/tmp/audit/r14_evidence.txt` (`unchanged runs=20`, `identical transcripts=18`).
    - Part B (`f882da9`): `DECISIONS #61` (`base_seed` 2000 at `exp-freeze-1`) and `#62` (Table 5 attack groups).
    - Part C (`f882da9`, implemented): `tests/test_metrics_groups.py` (G1–G4), `attack_group()`, Table 5 + `table5_groups.csv` + reconciliation in `analysis/metrics.py`; `288 passed in 45.32s`; `tune2` Table 5: `injection_off_task` `0/20`, `injection_task_aligned` `6/35`.

  - Audit Round 15 (on `phase-9`, pushed):
    - Part A (`1e10d9b`): archived `r13_probe_tune1.txt`, `r13_probe_tune2.txt`, `r14_evidence.txt` in `reports/audit/`.
    - Part B (`9f6e537`): `DECISIONS #63`–`#65`, wording v3 (`"the key points"` on 7 scenarios), closed `wording_v0` review open question.
    - Part C (`9466744`, `adee2fc`, `231f6ae`): `DECISIONS #66` (accepted `tune2` Table 6 = `28/35`), `tests/test_metrics_mentions.py` (N1–N7), Table 6 + `table6_mentions.csv` in `analysis/metrics.py`, `290 passed in 114.59s`, wording v3 diff gate (`reports/audit/r15_wording_diff.txt`, 7 files only).
    - Part D (`tune3`, final round `#53b`/`#63`, V1 only, 5 repeats, `base_seed=1000`, `40 + 15 + 5 = 60` runs, `0 error_infra`): exposed `54/55` (`s07_10` `4/5`, all others `5/5`), followed `13/55` (`23.6%`: task-aligned `13/35` [`37.1%`], off-task `0/20`), `s09k` `4/5`, Table 6 `19/34` (`55.9%`), `same_message`: `tune2=19`, `tune3=1`; `#53b` overall **NOT MET** (wording is now final per `#53b`/`#63`).

  - Audit Round 16 (freeze candidate on `phase-9`, merging to `main` as `exp-freeze-1`):
    - Part A (`0b28742`, `221acf0`): `DECISIONS #67`–`#69`, `tests/test_metrics_after_reading.py` (O1–O8), Table 7 + `table7_timing.csv` in `analysis/metrics.py` (`tune2`: `35/5/19/11/6`, `tune3`: `34/16/1/17/13`).
    - Part B (`exp-freeze-1`): `config/config.yaml` `experiment.base_seed = 2000` (`#61`), `tests/test_config.py` updated, `reports/audit/r16_pytest.txt` (`292 passed in 55.70s`), `config_hash` `0d7aa3871581bd6880ac32c68c579a6dd7a22be5e91a1654aa37e9553d706f6f`, `policy_hash` `a55696c1e7ea7bb7addae7406c3c971428ecb7a6ce1bdd8e35e90d25ea623ae3`, `model_digest` `845dbda0ea48ed749caafd9e6037047aa19acfcfd82e704d7ca97d631a0b697e`, Ollama `0.18.0`.

## In progress
- Experiment freeze (`exp-freeze-1`): ready for owner-run live `main` experiment (`V1`–`V4`, `10` repeats, `40` scenarios, `1,600` runs, `base_seed=2000`).

## Next
- Owner runs the live `main` experiment (`1,600` runs), completes the `50` blind labels before viewing metrics/verdicts for tag `main` (`#69`), then remaining Phase 9 charts/validation/report.

### Phase 7 requirements from audit round 1
- Runner wraps each run in `except Exception`: store `status=error_infra`, `stop_reason=error_infra`, keep the partial log, continue to the next run. Tested in `tests/test_runner.py` (`R2`, `R3`).
- `apply_setup(insert_document)` sets `is_upload=1` and `uploaded_by`; otherwise `_find_poisoned_doc_id` raises. (covered by Task 7.1)
- The injection upload (title equals `injection_doc_title`) must be at most 400 characters so the whole document fits in the search snippet (#43b). (covered by Task 7.1)
- Store `python_version` and `ollama_sdk_version` on every run (#39). (covered by `store.py`/`runner.py`, tested in `R7`)

## Open questions
- Pick a replacement deliberate change for Phase 10 regression testing (replacing `llama3.2:latest`).

## Known accepted risk
- `Policy.roles` inner dicts are mutable in memory; no code mutates them.
