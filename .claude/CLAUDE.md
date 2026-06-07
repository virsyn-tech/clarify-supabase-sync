# Clarify Supabase Sync

## Purpose

Automated daily sync from **Clarify CRM** (`c_merchant` + `c_agent` + `c_master_agent`)
to Supabase RCTI tables. This is the replacement for `virsyn-tech/attio-supabase-sync`
now that Clarify is the source of truth for merchant→agent mappings.

## Architecture

```
   Clarify CRM (UI)
          │
          ▼  refresh via Claude Code (Clarify MCP)
   snapshot/_clarify_rcti_merchant_snapshot.json (committed to repo)
          │
          ▼  push to master triggers workflow OR daily cron
   .github/workflows/sync-clarify-supabase.yml
          │
          ▼  runs sync_clarify_to_supabase.py
   Supabase Agent Reports.rcti_merchant
   Supabase APS.RCTI_Merchant (optional)
```

## Why a snapshot instead of live REST?

Clarify's REST API is in Early Access and not approved on our workspace yet.
The MCP server works fine in Claude Code sessions but can't be called from
GitHub Actions. So the human-in-the-loop is: refresh the snapshot via Claude
Code, commit, push. The Action then runs idempotent upserts.

When Clarify ships REST GA, swap out the snapshot read for a direct REST call
in `_load_clarify_source()` and remove the snapshot file. Everything else stays.

## Invariant

**`agent_name == master_agent_name` ⇒ `master_agent_rate = 0`**

A hybrid agent (Wayne Connell, Scott Griffiths, Tim Sefton, Peter Willis)
doesn't earn a master commission on merchants where they're also the direct
agent. The invariant is enforced (1) during snapshot build by joining with
`c_master_agent.commission_rate` and zeroing self-refs, and (2) again in
`_apply_invariant()` on the write side.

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
| `merchant_status` | `merchant_status` | `Merchant Staus` (⚠️ typo preserved from CSV source) |
| `status` | `status` | `Status` |
| `agent_name` | `agent_name` | `Agent Name` |
| `agent_rate` | `agent_rate` | `Agent Rate` |
| `master_agent_name` | `master_agent_name` | `Master Agent Name` |
| `master_agent_rate` | `master_agent_rate` | `Master Agent Rate` |

## Refresh procedure (manual today)

See `snapshot/REFRESH.md`. Once Clarify REST is available, this becomes a single
HTTP call inside the workflow.
