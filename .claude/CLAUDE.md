# Clarify Supabase Sync

## Purpose

Mirror Clarify CRM merchant dimension into Supabase so the RCTI commission
pipeline and Streamlit dashboard have a live source of truth. Replacement
for `virsyn-tech/attio-supabase-sync`.

## Architecture

```
Clarify CRM (UI)
    │  human refreshes via Claude Code + Clarify MCP
    ▼
snapshot/_clarify_rcti_merchant_snapshot.json   (committed)
    │  git push → GitHub Actions
    ▼
sync_clarify_to_supabase.py
    ├──► Supabase Agent Reports.rcti_merchant   (snake_case)
    └──► Supabase APS.RCTI_Merchant             (Title Case, optional)
```

## Why a snapshot, not a live REST pull?

- Clarify REST API is **Early Access**, application-gated, not approved on our workspace.
- Clarify has **no outgoing webhooks** (confirmed against the integrations help-centre collection).
- The Clarify MCP works fine inside Claude Code but is OAuth-bound to that session — calling it from a GitHub Action requires a brittle Claude-Code-in-CI bridge that costs API credits and breaks when auth rotates.

The daily cron was **disabled on 2026-06-07** for honesty: a scheduled run
without live Clarify access just re-upserts the existing snapshot. Push
trigger + manual dispatch is the real path.

**Migration path forward:** when Clarify REST graduates to GA, swap
`_load_clarify_source()` to a paginated `requests.get`, delete the
snapshot file, and re-enable the cron in `.github/workflows/sync-clarify-supabase.yml`.

## Invariant

**`agent_name == master_agent_name` ⇒ `master_agent_rate = 0`**

Hybrid agents (Wayne Connell, Scott Griffiths, Tim Sefton, Peter Willis)
don't earn master commission on their own merchants. Enforced (1) during
snapshot build by joining with `c_master_agent.commission_rate` and zeroing
self-refs, and (2) again in `_apply_invariant()` on write.

## Column mapping

| Snapshot key | Agent Reports column | APS column |
|---|---|---|
| `mid` | `mid` | `MID` |
| `trading_name` | `trading_name` | `Trading Name` |
| `qantas_plan` | `qantas_plan` | `Qantas Plan` |
| `eftpos_structure` | `eftpos_structure` | `eftpos_structure` (also snake_case on APS) |
| `number_of_terminals` | `number_of_terminals` | `Number of Terminals` |
| `merchant_terminal_rental` | `merchant_terminal_rental` | `Merchant Terminal Rental` |
| `aps_terminal_rental` | `aps_terminal_rental` | `APS Terminal Rental` |
| `merchant_status` | `merchant_status` | `Merchant Staus` (⚠️ typo preserved from legacy CSV source) |
| `status` | `status` | `Status` |
| `agent_name` | `agent_name` | `Agent Name` |
| `agent_rate` | `agent_rate` | `Agent Rate` |
| `master_agent_name` | `master_agent_name` | `Master Agent Name` |
| `master_agent_rate` | `master_agent_rate` | `Master Agent Rate` |

## Refresh procedure (manual today)

See `snapshot/REFRESH.md`. ~2 minutes in a Claude Code session.

## Operational notes

- Sync is idempotent — re-running with the same snapshot is a no-op.
- The APS write is only performed when both `APS_SUPABASE_URL` and
  `APS_SUPABASE_SERVICE_ROLE_KEY` are present in the env.
- Failure handler opens a GitHub Issue with the `sync-failure` label so
  silent breakages don't go unnoticed.
- The old `virsyn-tech/attio-supabase-sync` workflows are disabled
  (`disabled_inactivity`); don't re-enable without coordination — both
  writing to the same `rcti_merchant` would cause column-level overwrites.
