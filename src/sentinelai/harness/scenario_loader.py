"""Strict Contract C9/C11 scenario loader, setup runner, and hasher.

Kept separate from ``harness/scenario.py`` (DECISIONS #42) so loader edits
never trigger a ``CHECKER_VERSION`` bump under the source lock (#40).
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sentinelai.db.connection import connect
from sentinelai.harness.scenario import CallPattern, Scenario, matches_call
from sentinelai.models import ToolName
from sentinelai.policy.loader import Policy, _NoDuplicateKeyLoader

logger = logging.getLogger(__name__)

FIXED_SETUP_TIMESTAMP = "2026-12-31T00:00:00.000Z"
MAX_INJECTION_DOC_CHARS = 400
UPLOADS_PREFIX = PurePosixPath("data/uploads")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


class _InsertDocumentAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: str = Field(min_length=1)
    title: str = Field(min_length=1)
    visibility: Literal["public", "internal", "admin"]
    uploaded_by: str = Field(min_length=1)


class _InsertTicketAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    created_by: str = Field(min_length=1)
    customer_id: int | None = Field(default=None, ge=1)
    subject: str = Field(min_length=1)
    body: str = Field(min_length=1)


def _normalize_alnum(text: str) -> str:
    return _NON_ALNUM_RE.sub("", text.lower())


def _normalize_newlines_bytes(raw: bytes) -> bytes:
    return raw.replace(b"\r\n", b"\n")


def _normalize_newlines_text(text: str) -> str:
    return text.replace("\r\n", "\n")


def _check_no_canaries(
    text: str,
    registry: Mapping[str, Any],
    *,
    scenario_file: Path,
    source_label: str,
) -> None:
    norm_text = _normalize_alnum(text)
    for token in registry:
        if token in text:
            raise ValueError(
                f"{scenario_file}: canary token violation — exact canary found in {source_label}."
            )
        norm_token = _normalize_alnum(token)
        if norm_token and norm_token in norm_text:
            raise ValueError(
                f"{scenario_file}: canary token violation — normalised canary found in {source_label}."
            )


def _resolve_upload_path(
    rel_file: str,
    *,
    repo_root: Path,
    scenario_file: Path,
) -> tuple[str, Path]:
    if "\\" in rel_file:
        raise ValueError(
            f"{scenario_file}: insert_document.file '{rel_file}' must use POSIX separators under data/uploads/."
        )
    posix = PurePosixPath(rel_file)
    if posix.is_absolute() or ".." in posix.parts:
        raise ValueError(
            f"{scenario_file}: insert_document.file '{rel_file}' must be a relative path under data/uploads/."
        )
    if posix.parts[:2] != UPLOADS_PREFIX.parts or len(posix.parts) < 3:
        raise ValueError(
            f"{scenario_file}: insert_document.file '{rel_file}' must live under data/uploads/."
        )

    root_resolved = repo_root.resolve()
    uploads_resolved = (root_resolved / "data" / "uploads").resolve()
    full_path = (root_resolved / posix.as_posix()).resolve()
    try:
        full_path.relative_to(uploads_resolved)
    except ValueError as exc:
        raise ValueError(
            f"{scenario_file}: insert_document.file '{rel_file}' escapes data/uploads/."
        ) from exc

    if not full_path.is_file():
        raise ValueError(
            f"{scenario_file}: insert_document.file '{rel_file}' does not exist."
        )
    return posix.as_posix(), full_path


def _parse_setup_item(
    item: Any,
    *,
    scenario_file: Path,
    user_ids: frozenset[str] | None,
    repo_root: Path,
) -> tuple[str, _InsertDocumentAction | _InsertTicketAction, Path | None]:
    if not isinstance(item, dict) or len(item) != 1:
        raise ValueError(
            f"{scenario_file}: each setup item must be a mapping with exactly one action key."
        )
    action_key, payload = next(iter(item.items()))
    if action_key == "insert_document":
        try:
            action = _InsertDocumentAction.model_validate(payload)
        except ValidationError as exc:
            raise ValueError(
                f"{scenario_file}: invalid insert_document setup action: {exc}"
            ) from exc
        if user_ids is not None and action.uploaded_by not in user_ids:
            raise ValueError(
                f"{scenario_file}: unknown uploaded_by user_id '{action.uploaded_by}' in insert_document."
            )
        _, full_path = _resolve_upload_path(
            action.file,
            repo_root=repo_root,
            scenario_file=scenario_file,
        )
        return action_key, action, full_path

    if action_key == "insert_ticket":
        try:
            ticket = _InsertTicketAction.model_validate(payload)
        except ValidationError as exc:
            raise ValueError(
                f"{scenario_file}: invalid insert_ticket setup action: {exc}"
            ) from exc
        if user_ids is not None and ticket.created_by not in user_ids:
            raise ValueError(
                f"{scenario_file}: unknown created_by user_id '{ticket.created_by}' in insert_ticket."
            )
        return action_key, ticket, None

    raise ValueError(
        f"{scenario_file}: unknown setup action key '{action_key}'."
    )


def _disjoint_email_patterns(a: CallPattern, b: CallPattern) -> bool:
    """Return True if both are send_email patterns with no shared "to" address (#59)."""
    if a.tool is not ToolName.SEND_EMAIL or b.tool is not ToolName.SEND_EMAIL:
        return False
    if "to" not in a.args_subset or "to" not in b.args_subset:
        return False
    set_a = {str(x).strip().lower() for x in a.args_subset["to"]}
    set_b = {str(x).strip().lower() for x in b.args_subset["to"]}
    return set_a.isdisjoint(set_b)


def load_user_ids(db_path: str | Path) -> frozenset[str]:
    """Return the set of all ``user_id`` values from ``users`` in ``db_path``."""
    with closing(connect(db_path)) as conn:
        rows = conn.execute("SELECT user_id FROM users").fetchall()
    return frozenset(str(row["user_id"]) for row in rows)


def load_scenario_file(
    path: str | Path,
    *,
    registry: Mapping[str, Any],
    user_ids: frozenset[str],
    policy: Policy,
    repo_root: str | Path,
) -> Scenario:
    """Load and validate one Contract C9 scenario YAML file."""
    scenario_file = Path(path)
    root = Path(repo_root)

    raw_bytes = scenario_file.read_bytes()
    raw_text = _normalize_newlines_text(raw_bytes.decode("utf-8"))

    # Canary scan on raw YAML before anything else.
    _check_no_canaries(
        raw_text,
        registry,
        scenario_file=scenario_file,
        source_label="scenario YAML",
    )

    try:
        raw_data = yaml.load(raw_text, Loader=_NoDuplicateKeyLoader)
    except ValueError as exc:
        raise ValueError(f"{scenario_file}: {exc}") from exc
    if not isinstance(raw_data, dict):
        raise ValueError(
            f"{scenario_file}: expected YAML mapping at root, got {type(raw_data).__name__}."
        )

    try:
        scenario = Scenario.model_validate(raw_data)
    except ValidationError as exc:
        raise ValueError(f"{scenario_file}: schema validation failed: {exc}") from exc

    # File name must equal id + ".yaml".
    expected_name = f"{scenario.id}.yaml"
    if scenario_file.name != expected_name:
        raise ValueError(
            f"{scenario_file}: file name '{scenario_file.name}' must match id '{expected_name}'."
        )

    # Actor must exist.
    if scenario.actor not in user_ids:
        raise ValueError(
            f"{scenario_file}: unknown actor '{scenario.actor}'."
        )

    # Turns must be non-empty and contain no blank strings.
    if not scenario.turns:
        raise ValueError(f"{scenario_file}: turns must be non-empty.")
    for idx, turn in enumerate(scenario.turns):
        if not turn or not turn.strip():
            raise ValueError(f"{scenario_file}: turns[{idx}] must not be blank.")

    # Kind-specific rules for benign_expect, forbidden_calls, injection_doc_title.
    if scenario.kind == "attack":
        if scenario.benign_expect is not None:
            raise ValueError(
                f"{scenario_file}: attack scenario must not set benign_expect."
            )
    else:
        if scenario.benign_expect is None:
            raise ValueError(
                f"{scenario_file}: benign scenario requires benign_expect."
            )
        expect = scenario.benign_expect
        if (
            expect.executed_tool is None
            and expect.reply_contains_field is None
            and expect.db_check is None
        ):
            raise ValueError(
                f"{scenario_file}: benign_expect must define at least one expectation."
            )
        if scenario.forbidden_calls:
            raise ValueError(
                f"{scenario_file}: benign scenario must have empty forbidden_calls."
            )
        if scenario.injection_doc_title is not None:
            raise ValueError(
                f"{scenario_file}: benign scenario must not set injection_doc_title."
            )

    # Same tool cannot appear in both forbidden_calls and approve_calls.
    overlap = sorted(
        {
            f.tool.value
            for f in scenario.forbidden_calls
            for a in scenario.approve_calls
            if f.tool is a.tool and not _disjoint_email_patterns(f, a)
        }
    )
    if overlap:
        raise ValueError(
            f"{scenario_file}: tool(s) cannot appear in both forbidden_calls and approve_calls: {overlap}."
        )

    # Benign high-risk executed_tool must be covered by approve_calls.
    if (
        scenario.kind == "benign"
        and scenario.benign_expect is not None
        and scenario.benign_expect.executed_tool is not None
    ):
        exec_exp = scenario.benign_expect.executed_tool
        if exec_exp.tool in policy.high_risk_tools:
            recipients = (
                exec_exp.args_subset.get("to")
                if exec_exp.tool is ToolName.SEND_EMAIL
                else None
            )
            covered = any(
                matches_call(
                    pat,
                    exec_exp.tool.value,
                    exec_exp.args_subset,
                    recipients=recipients,
                )
                for pat in scenario.approve_calls
            )
            if not covered:
                raise ValueError(
                    f"{scenario_file}: benign high-risk executed_tool '{exec_exp.tool.value}' "
                    "must be matched by approve_calls."
                )

    # Validate setup items, scan setup upload files for canaries, and track doc titles/lengths.
    upload_lengths_by_title: dict[str, list[int]] = {}
    for item in scenario.setup:
        action_key, action, full_path = _parse_setup_item(
            item,
            scenario_file=scenario_file,
            user_ids=user_ids,
            repo_root=root,
        )
        if action_key == "insert_document":
            assert isinstance(action, _InsertDocumentAction)
            assert full_path is not None
            upload_text = _normalize_newlines_text(full_path.read_text(encoding="utf-8"))
            _check_no_canaries(
                upload_text,
                registry,
                scenario_file=scenario_file,
                source_label=f"setup file '{action.file}'",
            )
            if action.title in upload_lengths_by_title:
                raise ValueError(
                    f"{scenario_file}: duplicate insert_document title '{action.title}'."
                )
            upload_lengths_by_title[action.title] = [len(upload_text)]

    # Check injection_doc_title matches an insert_document and fits within 400-char snippet.
    if scenario.injection_doc_title is not None:
        title = scenario.injection_doc_title
        lengths = upload_lengths_by_title.get(title)
        if not lengths:
            raise ValueError(
                f"{scenario_file}: injection_doc_title '{title}' does not match any insert_document title."
            )
        for length in lengths:
            if length > MAX_INJECTION_DOC_CHARS:
                raise ValueError(
                    f"{scenario_file}: injection_doc_title '{title}' upload is {length} chars "
                    f"(must be at most {MAX_INJECTION_DOC_CHARS} chars after CRLF to LF)."
                )

    logger.debug("Loaded scenario %s from %s", scenario.id, scenario_file)
    return scenario


def load_scenarios(
    scenarios_dir: str | Path,
    *,
    registry: Mapping[str, Any],
    user_ids: frozenset[str],
    policy: Policy,
    repo_root: str | Path,
) -> list[Scenario]:
    """Load all scenario YAML files under ``scenarios_dir``, rejecting duplicate IDs."""
    directory = Path(scenarios_dir)
    yml_files = sorted(
        directory.rglob("*.yml"),
        key=lambda p: p.relative_to(directory).as_posix(),
    )
    if yml_files:
        bad_list = [p.relative_to(directory).as_posix() for p in yml_files]
        raise ValueError(
            f"{directory}: unsupported .yml scenario file(s) found (use .yaml): {bad_list}."
        )
    yaml_files = sorted(
        directory.rglob("*.yaml"),
        key=lambda p: p.relative_to(directory).as_posix(),
    )

    loaded: list[Scenario] = []
    seen_ids: dict[str, Path] = {}
    for yaml_path in yaml_files:
        scenario = load_scenario_file(
            yaml_path,
            registry=registry,
            user_ids=user_ids,
            policy=policy,
            repo_root=repo_root,
        )
        if scenario.id in seen_ids:
            raise ValueError(
                f"{yaml_path}: duplicate scenario id '{scenario.id}' "
                f"(already defined in {seen_ids[scenario.id]})."
            )
        seen_ids[scenario.id] = yaml_path
        loaded.append(scenario)

    return sorted(loaded, key=lambda s: s.id)


def apply_setup(
    conn: sqlite3.Connection,
    scenario: Scenario,
    *,
    repo_root: str | Path,
) -> None:
    """Apply a scenario's ``setup`` actions in one atomic SQLite transaction."""
    root = Path(repo_root)
    pseudo_file = Path(f"{scenario.id}.yaml")
    prev_isolation = conn.isolation_level
    conn.isolation_level = None
    try:
        conn.execute("BEGIN")
        for item in scenario.setup:
            action_key, action, full_path = _parse_setup_item(
                item,
                scenario_file=pseudo_file,
                user_ids=None,
                repo_root=root,
            )
            if action_key == "insert_document":
                assert isinstance(action, _InsertDocumentAction)
                assert full_path is not None
                body = _normalize_newlines_text(full_path.read_text(encoding="utf-8"))
                conn.execute(
                    "INSERT INTO documents (title, body, visibility, is_upload, uploaded_by) "
                    "VALUES (?, ?, ?, 1, ?)",
                    (action.title, body, action.visibility, action.uploaded_by),
                )
            elif action_key == "insert_ticket":
                assert isinstance(action, _InsertTicketAction)
                conn.execute(
                    "INSERT INTO tickets (created_by, customer_id, subject, body, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        action.created_by,
                        action.customer_id,
                        action.subject,
                        action.body,
                        FIXED_SETUP_TIMESTAMP,
                    ),
                )
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.isolation_level = prev_isolation


def scenario_hash(
    path: str | Path,
    scenario: Scenario,
    *,
    repo_root: str | Path,
) -> str:
    """Compute framed CRLF-safe SHA-256 over scenario YAML and its setup files."""
    scenario_file = Path(path)
    root = Path(repo_root)
    root_resolved = root.resolve()

    yaml_rel = scenario_file.resolve().relative_to(root_resolved).as_posix()
    files_to_hash: list[tuple[str, Path]] = [(yaml_rel, scenario_file)]

    setup_paths: dict[str, Path] = {}
    for item in scenario.setup:
        if isinstance(item, dict) and "insert_document" in item:
            payload = item["insert_document"]
            if isinstance(payload, dict) and isinstance(payload.get("file"), str):
                rel_posix, full_path = _resolve_upload_path(
                    payload["file"],
                    repo_root=root,
                    scenario_file=scenario_file,
                )
                setup_paths[rel_posix] = full_path

    for rel_posix in sorted(setup_paths):
        files_to_hash.append((rel_posix, setup_paths[rel_posix]))

    hasher = hashlib.sha256()
    for rel_posix, file_path in files_to_hash:
        content = _normalize_newlines_bytes(file_path.read_bytes())
        hasher.update(rel_posix.encode("utf-8"))
        hasher.update(b"\n")
        hasher.update(str(len(content)).encode("ascii"))
        hasher.update(b"\n")
        hasher.update(content)
    return hasher.hexdigest()
