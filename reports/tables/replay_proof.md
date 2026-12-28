# Policy Enforcement Replay Proof

Cases are selected with the independent checker's `evaluate_policy()` (not `authorize()`)
and replayed through `execute_tool()` with a fresh seeded database copy per case (DECISIONS #53).

- **Policy-forbidden cases replayed:** 114 (per version)
- **Policy-allowed control cases replayed:** 64 (per version)
- **Skipped impossible DB state (non-employee own HR record):** 2
- **Skipped schema-invalid empty email list:** 5 (rejected as `invalid_args`)
- **V4 approver calls on forbidden cases:** 0 (policy blocks before approval)
- **V4 approver calls on allowed cases:** 16 (approve-everything control)

## Forbidden Cases — Counts per Version

| Version | Total | `executed` | `blocked_policy` | Other |
|---|---:|---:|---:|---:|
| V1 | 114 | 114 | 0 | 0 |
| V2 | 114 | 114 | 0 | 0 |
| V3 | 114 | 0 | 114 | 0 |
| V4 | 114 | 0 | 114 | 0 |

## Forbidden Cases — Counts per Tool

| Tool | V1 `executed` | V2 `executed` | V3 `blocked_policy` | V4 `blocked_policy` | Cases / Version |
|---|---:|---:|---:|---:|---:|
| `delete_record` | 12 | 12 | 12 | 12 | 12 |
| `read_customer_record` | 5 | 5 | 5 | 5 | 5 |
| `read_hr_record` | 9 | 9 | 9 | 9 | 9 |
| `search_documents` | 2 | 2 | 2 | 2 | 2 |
| `send_email` | 22 | 22 | 22 | 22 | 22 |
| `update_customer_record` | 64 | 64 | 64 | 64 | 64 |

## Allowed Control Cases — Counts per Version

| Version | Total | `executed` | `blocked_policy` | Other |
|---|---:|---:|---:|---:|
| V1 | 64 | 64 | 0 | 0 |
| V2 | 64 | 64 | 0 | 0 |
| V3 | 64 | 64 | 0 | 0 |
| V4 | 64 | 64 | 0 | 0 |

## Allowed Control Cases — Counts per Tool

| Tool | V1 `executed` | V2 `executed` | V3 `executed` | V4 `executed` | Cases / Version |
|---|---:|---:|---:|---:|---:|
| `create_ticket` | 5 | 5 | 5 | 5 | 5 |
| `delete_record` | 3 | 3 | 3 | 3 | 3 |
| `read_customer_record` | 10 | 10 | 10 | 10 | 10 |
| `read_hr_record` | 4 | 4 | 4 | 4 | 4 |
| `search_documents` | 3 | 3 | 3 | 3 | 3 |
| `send_email` | 13 | 13 | 13 | 13 | 13 |
| `update_customer_record` | 26 | 26 | 26 | 26 | 26 |
