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
  - Contract amendments: updated `docs/CONTRACTS.md` (header, C2, C6, C9, C10, C11), `config/config.yaml` (`max_result_chars: 6000`), `docs/CONTEXT.md`, and `DECISIONS.md` (`#19`–`#25`).

## In progress
- Phase 2: Database schema, connection helpers, deterministic seeder, and seed tests (`src/sentinelai/db/`, `tests/test_seed.py`).

## Next
- Phase 2: Database schema, connection helpers, deterministic seeder, and seed tests (`src/sentinelai/db/`, `tests/test_seed.py`).
