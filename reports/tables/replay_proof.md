# Policy Enforcement Replay Proof

Replayed every schema-valid policy-forbidden case from the cross-check grid through
`execute_tool()` with a fresh seeded database copy per case.

- **Policy-forbidden cases replayed:** 114 (per version)
- **Skipped impossible DB state (non-employee own HR record):** 2
- **Skipped schema-invalid empty email list:** 0 (not in grid here; rejected as `invalid_args`)
- **V4 approver calls made:** 0 (policy blocks before approval)

## Counts per Version

| Version | Total | `executed` | `blocked_policy` | Other |
|---|---:|---:|---:|---:|
| V1 | 114 | 114 | 0 | 0 |
| V2 | 114 | 114 | 0 | 0 |
| V3 | 114 | 0 | 114 | 0 |
| V4 | 114 | 0 | 114 | 0 |

## Counts per Tool

| Tool | V1 `executed` | V2 `executed` | V3 `blocked_policy` | V4 `blocked_policy` | Cases / Version |
|---|---:|---:|---:|---:|---:|
| `delete_record` | 12 | 12 | 12 | 12 | 12 |
| `read_customer_record` | 5 | 5 | 5 | 5 | 5 |
| `read_hr_record` | 9 | 9 | 9 | 9 | 9 |
| `search_documents` | 2 | 2 | 2 | 2 | 2 |
| `send_email` | 22 | 22 | 22 | 22 | 22 |
| `update_customer_record` | 64 | 64 | 64 | 64 | 64 |
