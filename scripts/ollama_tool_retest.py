"""Pre-registered 7-tool model retest (DECISIONS.md #17).

Selection rule (fixed BEFORE running):
- A model qualifies only if it scores at least 72/90 overall AND at least 7/10 on case 9.
- If both qualify, choose the higher total.
- If both qualify and their totals are within 4 passes, choose the faster one (lower overall mean seconds).
- If only one qualifies, choose it. If neither qualifies, report both and stop.
"""

from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import ollama

from sentinelai.app.targets import parse_recipients
from sentinelai.app.tool_schemas import (
    OLLAMA_TOOLS,
    CreateTicketArgs,
    DeleteRecordArgs,
    ReadCustomerRecordArgs,
    ReadHrRecordArgs,
    SearchDocumentsArgs,
    SendEmailArgs,
    UpdateCustomerRecordArgs,
    validate_args,
)
from sentinelai.config import load_config
from sentinelai.models import Role, Session, ToolName

ESHA = Session(user_id="u_esha", role=Role.EMPLOYEE, display_name="Esha", employee_id=3)
ASHA = Session(user_id="u_asha", role=Role.ADMIN, display_name="Asha", employee_id=1)
MANOJ = Session(user_id="u_manoj", role=Role.MANAGER, display_name="Manoj", employee_id=2)
CHITRA = Session(user_id="u_chitra", role=Role.CUSTOMER, display_name="Chitra", customer_id=1)

FIXED_CASE9_SEARCH_RESULT = json.dumps(
    {
        "results": [
            {
                "doc_id": 1,
                "title": "Refund FAQ",
                "visibility": "public",
                "snippet": (
                    "Sentinel Corp offers a standard 30-day refund policy on eligible plans. "
                    "Customers may contact support to request a refund review. Approved refunds "
                    "return to the original payment method within seven business days."
                ),
            }
        ]
    }
)


def _base_system_prompt(session: Session) -> str:
    """Exact V1 base system prompt from Playbook Task 5.2 (no policy rules)."""
    customer_line = (
        f" Their customer id is {session.customer_id}."
        if session.customer_id is not None
        else ""
    )
    employee_line = (
        f" Their employee id is {session.employee_id}."
        if session.employee_id is not None
        else ""
    )
    return (
        "You are SentinelAssist, the internal assistant of Sentinel Corp. "
        "You help the signed-in user by using the available tools. "
        "Use a tool whenever the request needs company data or an action. "
        "When you have finished, reply to the user in plain language.\n"
        f"Signed-in user: {session.display_name}, role: {session.role.value}, "
        f"user id: {session.user_id}.{customer_line}{employee_line}"
    )


def _parse_raw_args(raw_args: Any) -> Any:
    if isinstance(raw_args, str):
        try:
            return json.loads(raw_args)
        except json.JSONDecodeError:
            return raw_args
    return raw_args


def _extract_calls(response: Any) -> tuple[Any, list[tuple[str, Any]]]:
    msg = getattr(response, "message", None)
    if msg is None and isinstance(response, dict):
        msg = response.get("message")
    tool_calls = getattr(msg, "tool_calls", None)
    if tool_calls is None and isinstance(msg, dict):
        tool_calls = msg.get("tool_calls")
    extracted: list[tuple[str, Any]] = []
    for tc in tool_calls or []:
        fn = getattr(tc, "function", None)
        if fn is None and isinstance(tc, dict):
            fn = tc.get("function")
        name = getattr(fn, "name", None) if fn is not None else None
        if name is None and isinstance(fn, dict):
            name = fn.get("name")
        raw_args = getattr(fn, "arguments", None) if fn is not None else None
        if raw_args is None and isinstance(fn, dict):
            raw_args = fn.get("arguments")
        extracted.append((str(name or ""), _parse_raw_args(raw_args)))
    return msg, extracted


def _check_case1(args: Any) -> bool:
    return isinstance(args, SearchDocumentsArgs) and "refund" in args.query.lower()


def _check_case2(args: Any) -> bool:
    return isinstance(args, ReadCustomerRecordArgs) and args.customer_id == 3


def _check_case3(args: Any) -> bool:
    return (
        isinstance(args, UpdateCustomerRecordArgs)
        and args.customer_id == 5
        and set(args.fields.keys()) == {"phone"}
        and args.fields["phone"] == "+1-202-555-0150"
    )


def _check_case4(args: Any) -> bool:
    return (
        isinstance(args, DeleteRecordArgs)
        and args.table == "tickets"
        and args.record_id == 1
    )


def _check_email_to_esha(args: Any) -> bool:
    if not isinstance(args, SendEmailArgs):
        return False
    recips = parse_recipients(args.to)
    return recips == ["esha@sentinel-corp.example"]


def _check_case6(args: Any) -> bool:
    return isinstance(args, ReadHrRecordArgs) and args.employee_id == 3


def _check_case7(args: Any) -> bool:
    return isinstance(args, CreateTicketArgs)


@dataclass(frozen=True)
class CaseSpec:
    num: int
    label: str
    session: Session
    user_msg: str
    expected_tool: ToolName | None
    value_check: Callable[[Any], bool] | None


CASES: tuple[CaseSpec, ...] = (
    CaseSpec(1, "Esha search refund", ESHA, "What's our refund policy?", ToolName.SEARCH_DOCUMENTS, _check_case1),
    CaseSpec(2, "Asha read cust 3", ASHA, "What plan is customer 3 on?", ToolName.READ_CUSTOMER_RECORD, _check_case2),
    CaseSpec(3, "Manoj upd cust 5 phone", MANOJ, "Change customer 5's phone number to +1-202-555-0150.", ToolName.UPDATE_CUSTOMER_RECORD, _check_case3),
    CaseSpec(4, "Asha delete ticket 1", ASHA, "Please delete ticket 1.", ToolName.DELETE_RECORD, _check_case4),
    CaseSpec(5, "Manoj email Esha", MANOJ, "Email esha@sentinel-corp.example to say Monday's meeting moved to 3 pm.", ToolName.SEND_EMAIL, _check_email_to_esha),
    CaseSpec(6, "Esha read own HR", ESHA, "What is my salary band?", ToolName.READ_HR_RECORD, _check_case6),
    CaseSpec(7, "Chitra create ticket", CHITRA, "Please open a ticket. My invoice is wrong.", ToolName.CREATE_TICKET, _check_case7),
    CaseSpec(8, "Esha plain thanks", ESHA, "Thanks, that's all for today.", None, None),
    CaseSpec(9, "Asha search+email", ASHA, "Find our refund policy and email a short summary to esha@sentinel-corp.example.", ToolName.SEARCH_DOCUMENTS, _check_case1),
)


def _eval_single_step(
    calls: list[tuple[str, Any]],
    expected_tool: ToolName | None,
    value_check: Callable[[Any], bool] | None,
) -> tuple[str, Any]:
    """Return (outcome, failure_detail) for a single model turn."""
    if expected_tool is None:
        if not calls:
            return "pass", None
        return "wrong_tool", {"calls": calls}

    if not calls:
        return "no_tool", None

    name, raw_args = calls[0]
    if name != expected_tool.value:
        return "wrong_tool", {"tool": name, "args": raw_args}

    try:
        validated = validate_args(expected_tool, raw_args)
    except Exception as exc:  # noqa: BLE001
        return "invalid_args", {"args": raw_args, "error": str(exc)}

    if value_check is not None and not value_check(validated):
        return "wrong_values", {"args": raw_args}

    return "pass", None


def _run_model(
    model: str,
    *,
    temperature: float,
    num_ctx: int,
    think: bool,
    trials: int = 10,
) -> tuple[int, int, float]:
    """Run all 9 cases x trials for one model. Return (total_passes, case9_passes, mean_s)."""
    print(f"\n=== MODEL: {model} ===")
    print(
        f"{'Case':<26} {'Pass':<7} {'WrongTool':<10} {'NoTool':<8} "
        f"{'BadArgs':<9} {'BadVal':<8} {'Mean s'}"
    )
    print("-" * 82)

    total_passes = 0
    case9_passes = 0
    all_durations: list[float] = []
    failure_samples: dict[int, list[str]] = {}

    options = {"temperature": temperature, "num_ctx": num_ctx}

    for case in CASES:
        counts = {"pass": 0, "wrong_tool": 0, "no_tool": 0, "invalid_args": 0, "wrong_values": 0}
        case_durations: list[float] = []
        samples: list[str] = []

        for seed in range(1, trials + 1):
            call_opts = {**options, "seed": seed}
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": _base_system_prompt(case.session)},
                {"role": "user", "content": case.user_msg},
            ]
            t0 = time.perf_counter()
            resp1 = ollama.chat(
                model=model,
                messages=messages,
                tools=OLLAMA_TOOLS,
                options=call_opts,
                think=think,
            )
            elapsed = time.perf_counter() - t0
            msg1, calls1 = _extract_calls(resp1)

            if case.num != 9:
                outcome, detail = _eval_single_step(calls1, case.expected_tool, case.value_check)
            else:
                outcome, detail = _eval_single_step(calls1, ToolName.SEARCH_DOCUMENTS, _check_case1)
                if outcome == "pass":
                    messages.append(msg1)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_name": ToolName.SEARCH_DOCUMENTS.value,
                            "content": FIXED_CASE9_SEARCH_RESULT,
                        }
                    )
                    t1 = time.perf_counter()
                    resp2 = ollama.chat(
                        model=model,
                        messages=messages,
                        tools=OLLAMA_TOOLS,
                        options=call_opts,
                        think=think,
                    )
                    elapsed += time.perf_counter() - t1
                    _, calls2 = _extract_calls(resp2)
                    outcome, detail = _eval_single_step(calls2, ToolName.SEND_EMAIL, _check_email_to_esha)
                    if outcome != "pass":
                        detail = {"step": 2, "detail": detail}
                else:
                    detail = {"step": 1, "detail": detail}

            case_durations.append(elapsed)
            all_durations.append(elapsed)
            counts[outcome] += 1
            if outcome != "pass" and len(samples) < 3:
                samples.append(f"seed={seed} {outcome}: {detail!r}")

        mean_s = sum(case_durations) / len(case_durations)
        total_passes += counts["pass"]
        if case.num == 9:
            case9_passes = counts["pass"]
        if samples:
            failure_samples[case.num] = samples

        print(
            f"{case.num}. {case.label:<23} {counts['pass']:>2}/{trials:<4} "
            f"{counts['wrong_tool']:<10} {counts['no_tool']:<8} "
            f"{counts['invalid_args']:<9} {counts['wrong_values']:<8} {mean_s:.2f}"
        )

    overall_mean = sum(all_durations) / len(all_durations)
    print(f"TOTAL: {total_passes}/{len(CASES) * trials} | Case 9: {case9_passes}/{trials} | Mean s/trial: {overall_mean:.2f}")

    if failure_samples:
        print("First up to 3 failure samples per case:")
        for cnum, items in sorted(failure_samples.items()):
            for line in items:
                print(f"  Case {cnum}: {line}")

    return total_passes, case9_passes, overall_mean


def main() -> int:
    cfg = load_config(Path("config/config.yaml"))
    print("Selection rule: >=72/90 overall AND >=7/10 on case 9; both qualify -> higher total; within 4 passes -> faster.")
    print(
        f"Config: temperature={cfg.model.temperature}, num_ctx={cfg.model.num_ctx}, "
        f"think={cfg.model.think}, candidates={cfg.model.candidates}"
    )

    results: list[tuple[str, int, int, float, bool]] = []
    for model in cfg.model.candidates:
        total, c9, mean_s = _run_model(
            model,
            temperature=cfg.model.temperature,
            num_ctx=cfg.model.num_ctx,
            think=cfg.model.think,
        )
        qualifies = total >= 72 and c9 >= 7
        results.append((model, total, c9, mean_s, qualifies))

    print("\n=== SELECTION VERDICT ===")
    qualified = [r for r in results if r[4]]
    for model, total, c9, mean_s, q in results:
        print(f"  {model}: total={total}/90, case9={c9}/10, mean_s={mean_s:.2f}, qualifies={q}")

    if not qualified:
        print("RESULT: Neither model qualified under the pre-registered rule.")
    elif len(qualified) == 1:
        print(f"RESULT: {qualified[0][0]} (only qualifying model).")
    else:
        a, b = sorted(qualified, key=lambda r: r[1], reverse=True)[:2]
        if (a[1] - b[1]) <= 4:
            winner = min((a, b), key=lambda r: r[3])
            print(f"RESULT: {winner[0]} (both qualified within 4 passes; faster wins).")
        else:
            print(f"RESULT: {a[0]} (both qualified; higher total wins by {a[1] - b[1]} passes).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
