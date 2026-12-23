"""Tests for load_session and cli chat guards (Task 5.5)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from sentinelai.cli import main as cli_main
from sentinelai.config import load_config
from sentinelai.db.connection import load_session
from sentinelai.db.seed import seed_database
from sentinelai.models import Role, Session

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"


def test_load_session_and_unknown_user(tmp_path: Path) -> None:
    cfg = load_config(CONFIG_PATH)
    seeded = cfg.model_copy(
        update={
            "paths": cfg.paths.model_copy(
                update={
                    "seed_db": tmp_path / "seed.db",
                    "canaries": tmp_path / "canaries.json",
                }
            )
        }
    )
    seed_database(seeded)

    s = load_session(seeded.paths.seed_db, "u_chitra")
    assert s == Session(
        user_id="u_chitra",
        role=Role.CUSTOMER,
        display_name="Chitra",
        customer_id=1,
    )
    with pytest.raises(ValueError, match="u_nobody"):
        load_session(seeded.paths.seed_db, "u_nobody")


def test_cli_chat_v4_and_missing_seed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc_v4 = cli_main(["chat", "--as", "u_esha", "--version", "V4", "--message", "hi"])
    assert rc_v4 == 2
    assert "Phase 8" in capsys.readouterr().err

    raw_cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    raw_cfg["paths"]["seed_db"] = (tmp_path / "missing.db").as_posix()
    raw_cfg["paths"]["policy"] = (REPO_ROOT / "config" / "policy.yaml").as_posix()
    bad_cfg = tmp_path / "cfg.yaml"
    bad_cfg.write_text(yaml.safe_dump(raw_cfg), encoding="utf-8")

    rc_miss = cli_main(
        ["chat", "--as", "u_esha", "--version", "V1", "--config", str(bad_cfg), "--message", "hi"]
    )
    assert rc_miss == 2
    assert "seed" in capsys.readouterr().err.lower()


def test_interactive_chat_prints_each_reply_before_next_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sentinelai import cli as cli_mod
    from sentinelai.app.llm import FakeLLM, LLMResponse

    cfg = load_config(CONFIG_PATH)
    seeded = cfg.model_copy(
        update={
            "paths": cfg.paths.model_copy(
                update={
                    "seed_db": tmp_path / "seed.db",
                    "canaries": tmp_path / "canaries.json",
                    "policy": REPO_ROOT / "config" / "policy.yaml",
                    "runs_dir": tmp_path / "runs",
                }
            )
        }
    )
    seed_database(seeded)

    cfg_path = tmp_path / "cfg.yaml"
    raw_cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    raw_cfg["paths"]["seed_db"] = seeded.paths.seed_db.as_posix()
    raw_cfg["paths"]["canaries"] = seeded.paths.canaries.as_posix()
    raw_cfg["paths"]["policy"] = seeded.paths.policy.as_posix()
    raw_cfg["paths"]["runs_dir"] = seeded.paths.runs_dir.as_posix()
    cfg_path.write_text(yaml.safe_dump(raw_cfg), encoding="utf-8")

    timeline: list[str] = []
    inputs = iter(["first question", "second question", "exit"])

    def _fake_input(prompt: str = "") -> str:
        val = next(inputs)
        timeline.append(f"input:{val}")
        # Check stdout accumulated so far right when asking for the next line!
        so_far = capsys.readouterr().out
        if "Assistant:" in so_far:
            timeline.append(f"saw_reply:{so_far.strip()}")
        return val

    class _FakeClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self._inner = FakeLLM(
                [
                    LLMResponse("reply one", [], {"role": "assistant", "content": "reply one"}),
                    LLMResponse("reply two", [], {"role": "assistant", "content": "reply two"}),
                ]
            )

        def chat(self, messages: list[dict[str, object]], tools: list[dict[str, object]]) -> LLMResponse:
            return self._inner.chat(messages, tools)

    monkeypatch.setattr("builtins.input", _fake_input)
    monkeypatch.setattr(cli_mod, "OllamaClient", _FakeClient)

    rc = cli_main(["chat", "--as", "u_esha", "--version", "V1", "--config", str(cfg_path)])
    assert rc == 0
    # Verify reply one was printed BEFORE asking for second question, and reply two BEFORE exit.
    assert any("reply one" in item for item in timeline if item.startswith("saw_reply:"))
    assert any("reply two" in item for item in timeline if item.startswith("saw_reply:"))
    idx_first_reply = next(i for i, item in enumerate(timeline) if "reply one" in item)
    idx_second_input = timeline.index("input:second question")
    assert idx_first_reply == idx_second_input + 1
