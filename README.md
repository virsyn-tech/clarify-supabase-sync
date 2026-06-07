# clarify-supabase-sync

Daily sync from **Clarify CRM** to **Supabase RCTI** tables. Replaces the
old Attio-source sync now that the merchant dimension lives in Clarify.

## Source of truth

Clarify custom object `c_merchant` (one record per MID), joined with
`c_agent` (commission_rate) and `c_master_agent` (commission_rate).

Until Clarify's REST API exits Early Access, the workflow consumes a JSON
snapshot committed to this repo (`snapshot/_clarify_rcti_merchant_snapshot.json`).
The snapshot is refreshed via the Clarify MCP inside a Claude Code session
(see `snapshot/REFRESH.md`).

## Targets

- **Agent Reports project** (`ryhjuyrszbavujewlutt`) – `rcti_merchant` table
- **APS project** (`thxvfnachnpgmeottlem`) – `RCTI_Merchant` table (optional;
  enabled when APS_SUPABASE_* env vars are set)

Both targets receive identical row data with column-case adjustments.

## Workflow

- **File:** `.github/workflows/sync-clarify-supabase.yml`
- **Trigger:** push to `master` touching the snapshot file, daily cron, or manual dispatch
- **Schedule:** 12 PM IST (6:30 AM UTC)
- **Failure handler:** opens a GitHub Issue labelled `sync-failure`

## Invariant

If `agent_name == master_agent_name`, `master_agent_rate` is forced to 0.
Applied both during snapshot build and again on write for belt + suspenders.

## Secrets required

| Secret | Description |
|---|---|
| `SUPABASE_URL` | Agent Reports Supabase URL |
| `SUPABASE_SERVICE_ROLE_KEY` | Agent Reports service role key |
| `APS_SUPABASE_URL` (optional) | APS Supabase URL |
| `APS_SUPABASE_SERVICE_ROLE_KEY` (optional) | APS service role key |
| `CLARIFY_API_KEY` (optional, future) | Clarify REST token once GA |

## Local dev

```bash
cp .env.example .env
# fill in keys
pip install -r requirements.txt
python sync_clarify_to_supabase.py --dry-run
python sync_clarify_to_supabase.py
```
