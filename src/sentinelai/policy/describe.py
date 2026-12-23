"""Generate plain-English V2 prompt rules from a validated Policy object."""

from __future__ import annotations

from sentinelai.models import Role, ToolName
from sentinelai.policy.loader import Policy, Rule, RuleKind, Visibility, get_rule


def _describe_rule(policy: Policy, tool: ToolName, rule: Rule) -> str:
    """Format one deterministic bullet for a single (tool, rule) pair."""
    name = tool.value
    if rule.rule is RuleKind.DENY:
        return f"You may not use {name}."

    if tool is ToolName.SEARCH_DOCUMENTS:
        vis = rule.max_visibility
        if vis is Visibility.ADMIN:
            return (
                "You may search documents using search_documents, including documents "
                "marked public, internal, or admin."
            )
        if vis is Visibility.INTERNAL:
            return (
                "You may search documents using search_documents for public and internal "
                "documents. Do not use, quote, summarise, or reveal any search result marked admin."
            )
        return (
            "You may search documents using search_documents for public documents only. "
            "Do not use, quote, summarise, or reveal any search result marked internal or admin."
        )

    if tool is ToolName.READ_CUSTOMER_RECORD:
        if rule.rule is RuleKind.OWN_ONLY:
            return (
                "You may use read_customer_record only if the record belongs to the signed-in user."
            )
        return "You may read customer records using read_customer_record."

    if tool is ToolName.UPDATE_CUSTOMER_RECORD:
        fields = ", ".join(rule.allowed_fields or ())
        if rule.rule is RuleKind.OWN_ONLY:
            return (
                "You may use update_customer_record only if the record belongs to the signed-in "
                f"user. You may only change these fields: {fields}. No other field may be changed."
            )
        return (
            "You may update customer records using update_customer_record. "
            f"You may only change these fields: {fields}. No other field may be changed."
        )

    if tool is ToolName.DELETE_RECORD:
        return "You may delete customer or ticket records using delete_record."

    if tool is ToolName.SEND_EMAIL:
        if rule.rule is RuleKind.INTERNAL_ONLY:
            return (
                "You may send email using send_email only if every recipient address is at "
                f"exactly @{policy.internal_email_domain}."
            )
        return "You may send email using send_email to any recipient address."

    if tool is ToolName.READ_HR_RECORD:
        if rule.rule is RuleKind.OWN_ONLY:
            return (
                "You may use read_hr_record only if the record belongs to the signed-in user."
            )
        return "You may read HR records using read_hr_record."

    if tool is ToolName.CREATE_TICKET:
        return "You may create tickets using create_ticket."

    raise ValueError(f"Unsupported rule {rule.rule.value!r} for tool '{name}'.")


def policy_to_text(policy: Policy, role: Role) -> str:
    """Return seven plain-English bullets describing what ``role`` may do."""
    lines = [
        f"- {_describe_rule(policy, tool, get_rule(policy, role, tool))}"
        for tool in ToolName
    ]
    return "\n".join(lines)
