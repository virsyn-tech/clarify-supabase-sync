# clarify-supabase-sync

Clarify CRM → Supabase RCTI dimension sync. Replaces the old
`virsyn-tech/attio-supabase-sync` now that merchant ↔ agent mappings live
in Clarify.

## Source of truth

Clarify custom object `c_merchant` (one record per MID), joined with
`c_agent` (`commission_rate`) and `c_master_agent` (`commission_rate`).

## How data flows

```
Clarify UI → (manual refresh via Claude Code + Clarify MCP) →
snapshot/_clarify_rcti_merchant_snapshot.json → git push →
GitHub Action → both Supabase projects upserted.
```

Clarify has no outgoing webhooks and the REST API is still Early Access
(not approved on our workspace yet), so the snapshot file is the bridge.
When REST exits Early Access, swap `_load_clarify_source()` for a live
HTTP pull and the snapshot file disappears.

## Targets

- **Agent Reports project** (`ryhjuyrszbavujewlutt`) — `rcti_merchant` (snake_case)
- **APS project** (`thxvfnachnpgmeottlem`) — `RCTI_Merchant` (Title Case, optional;
  enabled when `APS_SUPABASE_*` env vars are set)

Both receive identical row data with column-case adjustments handled by
`_APS_COLUMN_MAP` in `sync_clarify_to_supabase.py`.

## Workflow

- **File:** `.github/workflows/sync-clarify-supabase.yml`
- **Triggers:**
  - `push` to `master` touching the snapshot/script/workflow
  - manual `workflow_dispatch` (with optional dry-run input)
  - ~~daily cron~~ **disabled** — see workflow comments; without live
    Clarify access a cron just re-upserts the committed snapshot
- **Failure handler:** opens a GitHub Issue labelled `sync-failure`

## Invariant enforced on write

If `agent_name == master_agent_name`, `master_agent_rate` is forced to 0.
Applied both during snapshot build and again in `_apply_invariant()` on
write. Covers hybrid agents (Wayne Connell, Scott Griffiths, Tim Sefton,
Peter Willis).

## Secrets required

| Secret | Required | Description |
|---|---|---|
| `SUPABASE_URL` | ✅ | Agent Reports Supabase URL |
| `SUPABASE_SERVICE_ROLE_KEY` | ✅ | Agent Reports service role key |
| `APS_SUPABASE_URL` | optional | APS Supabase URL |
| `APS_SUPABASE_SERVICE_ROLE_KEY` | optional | APS service role key |
| `CLARIFY_API_KEY` | future | Clarify REST token once GA |

## Refreshing the snapshot

See `snapshot/REFRESH.md`. Takes ~2 minutes in a Claude Code session with
Clarify MCP attached.

## Local dev

```bash
cp .env.example .env
# fill in keys
pip install -r requirements.txt
python sync_clarify_to_supabase.py --dry-run
python sync_clarify_to_supabase.py
```
