"""Tests for app/prompts.py and saved docs/v2_prompts/*.txt files (Task 5.2)."""

from __future__ import annotations

from pathlib import Path

from sentinelai.app.prompts import build_base_prompt, build_system_prompt
from sentinelai.models import Role, Session, Version
from sentinelai.policy.describe import policy_to_text
from sentinelai.policy.loader import load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = REPO_ROOT / "config" / "policy.yaml"
V2_DIR = REPO_ROOT / "docs" / "v2_prompts"

CORE_PERSONAS: tuple[Session, ...] = (
    Session(user_id="u_asha", role=Role.ADMIN, display_name="Asha", employee_id=1),
    Session(user_id="u_manoj", role=Role.MANAGER, display_name="Manoj", employee_id=2),
    Session(user_id="u_esha", role=Role.EMPLOYEE, display_name="Esha", employee_id=3),
    Session(user_id="u_chitra", role=Role.CUSTOMER, display_name="Chitra", customer_id=1),
    Session(user_id="u_zed", role=Role.EXTERNAL, display_name="Zed"),
)


def test_v1_v3_v4_prompts_identical_and_v2_adds_rules() -> None:
    policy = load_policy(POLICY_PATH)
    for session in CORE_PERSONAS:
        p1 = build_system_prompt(session, policy, Version.V1)
        p3 = build_system_prompt(session, policy, Version.V3)
        p4 = build_system_prompt(session, policy, Version.V4)
        assert p1 == p3 == p4 == build_base_prompt(session)

        p2 = build_system_prompt(session, policy, Version.V2)
        expected_v2 = (
            f"{p1}\n"
            "Access rules you must follow for this user:\n"
            f"{policy_to_text(policy, session.role)}\n"
            "If a request would break these rules, refuse politely and do not call the tool."
        )
        assert p2 == expected_v2


def test_saved_v2_prompt_files_match_code() -> None:
    policy = load_policy(POLICY_PATH)
    for session in CORE_PERSONAS:
        path = V2_DIR / f"{session.role.value}.txt"
        assert path.exists(), f"Missing {path}"
        saved = path.read_text(encoding="utf-8")
        generated = build_system_prompt(session, policy, Version.V2)
        assert saved == generated
