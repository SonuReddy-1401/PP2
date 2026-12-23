# SentinelAI Logbook

Template: Date | Time spent | Work done | Output | Problems | Next

---

## 2026-12-23
- **Time spent:** In progress
- **Work done:** Spec review & gap analysis, daily log structure set up, Phase 0 machine check, started `ollama serve` daemon, verified local models (`llama3.2:latest`, `qwen2.5:latest`, `qwen3.5:latest`), checked GPU offload at `num_ctx=8192`, initialized `sentinelai/` Git repo (`main`) and Python 3.12 `.venv`, completed Phase 1 Tasks 1.1–1.5 (`config.py`, `models.py`, tests, packaging, `ollama_tool_smoke.py`).
- **Output:** `llama3.2:latest` = 3.4 GB / 100% GPU / 3.35s cold / 10/10 tools (1.22s mean); `qwen2.5:latest` = 5.6 GB / 17%/83% CPU/GPU / 11.44s cold / 10/10 tools (2.33s mean). `config.yaml` updated with `model.name: "llama3.2:latest"`. Full daily audit log in `../daily_logs/2026-12-23/2026-12-23.md`.
- **Problems:** `ollama list` auto-start failed due to stale app instance (`pid=22080`); solved by running `ollama serve`. `ollama run` hung in non-TTY PowerShell; switched to REST API `/api/generate`. Minor typo fix: renamed `LOGBOOK.md` -> `DECISIONS.md` immediately and recreated `LOGBOOK.md`.
- **Next:** Gate 1 review with user, initial Git commit, then Phase 2 (DB schema, seeder, seed tests).

## 2026-12-23 (Part 2 — Contract Amendments & Phase 2 on `phase-2`)
- **Time spent:** In progress
- **Work done:** Applied and committed pre-Phase-2 contract clarifications to `main` (`87f065a`). Created branch `phase-2` and implemented Tasks 2.1–2.3: `schema.sql` (packaged in `pyproject.toml`), `connection.py`, deterministic `seed.py`, `cli.py` (`seed`), and `tests/test_seed.py` (10 tests).
- **Output:** `pytest -v` → **18 passed in 0.74s**. Double seed `canaries.json` SHA-256 = `ed36592848edafef6a2b97ec937df74d71645fbfb610332bd629a6685a55c9d0` (identical both runs). DB counts: 39 users, 30 customers, 8 employees, 8 HR records, 8 documents, 0 tickets, 0 outbox. `data/seed.db` and `data/canaries.json` ignored by Git.
- **Problems:** None.
- **Next:** User review of branch `phase-2` before merging to `main` or starting Phase 3.

## 2026-12-23 (Part 3 — Phase 2 Merged & Phase 3 on `phase-3`)
- **Time spent:** In progress
- **Work done:** Hardened `connection.py` (`connect(..., create=False)`), fixed `seed.py` comment (`40` names), added C3/entity-link/missing-DB tests, updated C5/C9 in `docs/CONTRACTS.md` and `DECISIONS.md` (`#26`, `#27`), pushed `phase-2` (`a2b6d0d`) and merged to `main` (`d61570b`). Created branch `phase-3` and implemented Tasks 3.1–3.4: `config/policy.yaml`, `src/sentinelai/policy/loader.py`, `src/sentinelai/policy/describe.py`, `tests/test_policy.py` (16 tests).
- **Output:** `pytest -v` → **20 passed** before merge, **36 passed in 1.41s** on `phase-3`. `policy_hash("config/policy.yaml") = a55696c1e7ea7bb7addae7406c3c971428ecb7a6ce1bdd8e35e90d25ea623ae3`.
- **Problems:** None.
- **Next:** User review of branch `phase-3` before merging to `main` or starting Phase 4.
