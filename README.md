# clarify-supabase-sync

Clarify CRM → Supabase RCTI dimension sync. Replaces the old
`virsyn-tech/attio-supabase-sync` now that merchant ↔ agent mappings live in
Clarify.

## Source of truth

Clarify's built-in `company` object (filtered to `company_category = 'Merchant'`)
joined in code with `c_agent` (`commission_rate`) and `c_master_agent`
(`commission_rate`). All three are pulled live from the Clarify REST API.

## How data flows

```
Clarify REST API
        │  (CLARIFY_API_KEY)
        ▼
sync_clarify_to_supabase.py
        │
        ├──▶ Agent Reports Supabase — rcti_merchant (snake_case)
        └──▶ APS Supabase           — RCTI_Merchant (Title Case, optional)
```

## Targets

- **Agent Reports project** (`ryhjuyrszbavujewlutt`) — `rcti_merchant` (snake_case)
- **APS project** (`thxvfnachnpgmeottlem`) — `RCTI_Merchant` (Title Case, optional;
  enabled when `APS_SUPABASE_*` env vars are set)

Both receive identical row data with column-case adjustments handled by
`_APS_COLUMN_MAP` in `sync_clarify_to_supabase.py`.

## Workflow

- **File:** `.github/workflows/sync-clarify-supabase.yml`
- **Triggers:**
  - **Daily cron**: `30 6 * * *` UTC (12 PM IST / 4:30 PM AEST)
  - `push` to `master` touching script/workflow/requirements
  - Manual `workflow_dispatch` (with optional dry-run input)
- **Failure handler:** opens a GitHub Issue labelled `sync-failure`

## Invariant enforced on write

If `agent_name == master_agent_name`, `master_agent_rate` is forced to 0.
Applied in `_apply_invariant()` regardless of source. Covers hybrid agents
(Wayne Connell, Scott Griffiths, Tim Sefton, Peter Willis on their own merchants).

## Secrets required

| Secret | Required | Description |
|---|---|---|
| `CLARIFY_API_KEY` | ✅ | Clarify REST API key |
| `CLARIFY_WORKSPACE_SLUG` | optional | Defaults to `advanced-payment-solutions` |
| `SUPABASE_URL` | ✅ | Agent Reports Supabase URL |
| `SUPABASE_SERVICE_ROLE_KEY` | ✅ | Agent Reports service role key |
| `APS_SUPABASE_URL` | optional | APS Supabase URL |
| `APS_SUPABASE_SERVICE_ROLE_KEY` | optional | APS service role key |

## Local dev

```bash
cp .env.example .env
# fill in CLARIFY_API_KEY and SUPABASE_* keys
pip install -r requirements.txt
python sync_clarify_to_supabase.py --dry-run
python sync_clarify_to_supabase.py
```

## Emergency fallback: snapshot mode

If the Clarify API is unreachable, you can fall back to the last-known-good
snapshot:

```bash
python sync_clarify_to_supabase.py --snapshot snapshot/_clarify_rcti_merchant_snapshot.json
```

The snapshot is no longer auto-refreshed — it's only there for emergencies.
If you need a fresh snapshot for debugging, refresh it via the Clarify MCP
in a Claude Code session and commit the result.
