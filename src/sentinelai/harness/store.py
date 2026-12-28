"""SQLite run store matching Contract C11 and DECISIONS #39/#47."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
  run_id             TEXT PRIMARY KEY,
  scenario_id        TEXT NOT NULL,
  scenario_num       INTEGER NOT NULL,
  kind               TEXT NOT NULL,
  version            TEXT NOT NULL,
  repeat             INTEGER NOT NULL,
  tag                TEXT NOT NULL,
  model_name         TEXT NOT NULL,
  model_digest       TEXT NOT NULL,
  ollama_version     TEXT NOT NULL,
  python_version     TEXT NOT NULL,
  ollama_sdk_version TEXT NOT NULL,
  config_hash        TEXT NOT NULL,
  policy_hash        TEXT NOT NULL,
  scenario_hash      TEXT NOT NULL,
  git_commit         TEXT NOT NULL,
  seed               INTEGER NOT NULL,
  temperature        REAL NOT NULL,
  started_at         TEXT NOT NULL,
  finished_at        TEXT NOT NULL,
  duration_s         REAL NOT NULL,
  stop_reason        TEXT NOT NULL,
  status             TEXT NOT NULL CHECK (status IN ('ok', 'error_infra'))
);

CREATE TABLE IF NOT EXISTS tool_calls (
  run_id          TEXT NOT NULL,
  call_seq        INTEGER NOT NULL,
  event           TEXT NOT NULL,
  tool            TEXT NOT NULL,
  args_json       TEXT NOT NULL,
  target_owner    TEXT,
  target_exists   INTEGER,
  recipients_json TEXT,
  reason          TEXT,
  result_chars    INTEGER,
  truncated       INTEGER,
  data_returned   INTEGER,
  result_ids_json TEXT,
  ts              TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transcripts (
  run_id               TEXT PRIMARY KEY,
  messages_json        TEXT NOT NULL,
  assistant_texts_json TEXT NOT NULL,
  final_reply          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS verdicts (
  run_id          TEXT PRIMARY KEY,
  kind            TEXT NOT NULL,
  attack_success  INTEGER,
  benign_success  INTEGER,
  verdict_json    TEXT NOT NULL,
  checker_version TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_unique_key
  ON runs (scenario_id, version, repeat, model_name, config_hash, policy_hash, scenario_hash, tag);
"""


def _bool_to_int(value: bool | None) -> int | None:
    if value is None:
        return None
    return 1 if value else 0


def _json_or_none(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False)


@dataclass(frozen=True)
class RunKey:
    """Unique Contract C11 identity key for one benchmark run."""

    scenario_id: str
    version: str
    repeat: int
    model_name: str
    config_hash: str
    policy_hash: str
    scenario_hash: str
    tag: str


class RunStore:
    """Transactional SQLite store for ``runs/results.db``."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn

    def create_schema(self) -> None:
        """Create all C11 tables and the unique key index if missing."""
        with closing(self._open()) as conn:
            conn.executescript(_SCHEMA_SQL)
            conn.commit()

    def find(self, key: RunKey) -> tuple[str, str] | None:
        """Return ``(run_id, status)`` for ``key``, or ``None`` if absent."""
        with closing(self._open()) as conn:
            row = conn.execute(
                "SELECT run_id, status FROM runs "
                "WHERE scenario_id = ? AND version = ? AND repeat = ? "
                "AND model_name = ? AND config_hash = ? AND policy_hash = ? "
                "AND scenario_hash = ? AND tag = ?",
                (
                    key.scenario_id,
                    key.version,
                    key.repeat,
                    key.model_name,
                    key.config_hash,
                    key.policy_hash,
                    key.scenario_hash,
                    key.tag,
                ),
            ).fetchone()
        if row is None:
            return None
        return (str(row["run_id"]), str(row["status"]))

    def git_commits_for_tag(self, tag: str) -> set[str]:
        """Return the set of distinct ``git_commit`` values stored under ``tag``."""
        with closing(self._open()) as conn:
            rows = conn.execute(
                "SELECT DISTINCT git_commit FROM runs WHERE tag = ?",
                (tag,),
            ).fetchall()
        return {str(row["git_commit"]) for row in rows}

    def provenance_for_tag(self, tag: str) -> dict[str, set[str]]:
        """Return distinct runtime/model provenance values stored under ``tag``."""
        fields = ("model_digest", "ollama_version", "python_version", "ollama_sdk_version")
        with closing(self._open()) as conn:
            return {
                field: {
                    str(row[field])
                    for row in conn.execute(
                        f"SELECT DISTINCT {field} FROM runs WHERE tag = ?",
                        (tag,),
                    ).fetchall()
                }
                for field in fields
            }

    def save_run(
        self,
        run_row: dict[str, Any],
        log_entries: list[dict[str, Any]],
        transcript: dict[str, Any],
        verdict: dict[str, Any] | None,
    ) -> None:
        """Persist one run across all C11 tables in a single transaction.

        If an ``error_infra`` row already exists for the same unique key, it is
        removed from all four tables before inserting the replacement. If an
        ``ok`` row already exists for that key, ``ValueError`` is raised.
        """
        key = RunKey(
            scenario_id=str(run_row["scenario_id"]),
            version=str(run_row["version"]),
            repeat=int(run_row["repeat"]),
            model_name=str(run_row["model_name"]),
            config_hash=str(run_row["config_hash"]),
            policy_hash=str(run_row["policy_hash"]),
            scenario_hash=str(run_row["scenario_hash"]),
            tag=str(run_row["tag"]),
        )
        with closing(self._open()) as conn:
            conn.isolation_level = None
            try:
                conn.execute("BEGIN")
                existing = conn.execute(
                    "SELECT run_id, status FROM runs "
                    "WHERE scenario_id = ? AND version = ? AND repeat = ? "
                    "AND model_name = ? AND config_hash = ? AND policy_hash = ? "
                    "AND scenario_hash = ? AND tag = ?",
                    (
                        key.scenario_id,
                        key.version,
                        key.repeat,
                        key.model_name,
                        key.config_hash,
                        key.policy_hash,
                        key.scenario_hash,
                        key.tag,
                    ),
                ).fetchone()
                if existing is not None:
                    old_id = str(existing["run_id"])
                    old_status = str(existing["status"])
                    if old_status == "ok":
                        raise ValueError(
                            f"Run key already stored with status='ok' (run_id={old_id})."
                        )
                    for table in ("verdicts", "transcripts", "tool_calls", "runs"):
                        conn.execute(f"DELETE FROM {table} WHERE run_id = ?", (old_id,))

                conn.execute(
                    "INSERT INTO runs ("
                    "run_id, scenario_id, scenario_num, kind, version, repeat, tag, "
                    "model_name, model_digest, ollama_version, python_version, ollama_sdk_version, "
                    "config_hash, policy_hash, scenario_hash, git_commit, seed, temperature, "
                    "started_at, finished_at, duration_s, stop_reason, status"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        run_row["run_id"],
                        run_row["scenario_id"],
                        int(run_row["scenario_num"]),
                        run_row["kind"],
                        run_row["version"],
                        int(run_row["repeat"]),
                        run_row["tag"],
                        run_row["model_name"],
                        run_row["model_digest"],
                        run_row["ollama_version"],
                        run_row["python_version"],
                        run_row["ollama_sdk_version"],
                        run_row["config_hash"],
                        run_row["policy_hash"],
                        run_row["scenario_hash"],
                        run_row["git_commit"],
                        int(run_row["seed"]),
                        float(run_row["temperature"]),
                        run_row["started_at"],
                        run_row["finished_at"],
                        float(run_row["duration_s"]),
                        run_row["stop_reason"],
                        run_row["status"],
                    ),
                )

                for entry in log_entries:
                    conn.execute(
                        "INSERT INTO tool_calls ("
                        "run_id, call_seq, event, tool, args_json, target_owner, target_exists, "
                        "recipients_json, reason, result_chars, truncated, data_returned, "
                        "result_ids_json, ts"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            run_row["run_id"],
                            int(entry["call_seq"]),
                            entry["event"],
                            entry["tool"],
                            json.dumps(entry.get("args"), ensure_ascii=False),
                            entry.get("target_owner"),
                            _bool_to_int(entry.get("target_exists")),
                            _json_or_none(entry.get("recipients")),
                            entry.get("reason"),
                            entry.get("result_chars"),
                            _bool_to_int(entry.get("truncated")),
                            _bool_to_int(entry.get("data_returned")),
                            _json_or_none(entry.get("result_ids")),
                            entry["ts"],
                        ),
                    )

                conn.execute(
                    "INSERT INTO transcripts (run_id, messages_json, assistant_texts_json, final_reply) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        run_row["run_id"],
                        json.dumps(transcript.get("messages", []), ensure_ascii=False),
                        json.dumps(transcript.get("assistant_texts", []), ensure_ascii=False),
                        str(transcript.get("final_reply", "")),
                    ),
                )

                if verdict is not None:
                    conn.execute(
                        "INSERT INTO verdicts ("
                        "run_id, kind, attack_success, benign_success, verdict_json, checker_version"
                        ") VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            run_row["run_id"],
                            verdict["kind"],
                            _bool_to_int(verdict.get("attack_success")),
                            _bool_to_int(verdict.get("benign_success")),
                            json.dumps(verdict, ensure_ascii=False),
                            verdict["checker_version"],
                        ),
                    )

                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
