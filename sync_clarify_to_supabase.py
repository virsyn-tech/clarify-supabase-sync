#!/usr/bin/env python3
"""
Sync Clarify CRM merchants → Supabase RCTI tables.

Replaces the previous Attio sync (virsyn-tech/attio-supabase-sync). Clarify is
now the system of record for the merchant→agent dimension.

Data source: Clarify REST API. The script pulls three objects — `company`
(filtered to merchants), `c_agent`, `c_master_agent` — then joins them in code
(Clarify REST has no SQL-style join). Same flat row shape the snapshot used.

The snapshot file path is kept as an opt-in fallback for emergencies (when the
API is unreachable). Pass `--snapshot snapshot/_clarify_rcti_merchant_snapshot.json`
to use it. Default behaviour is the live API.

Two Supabase targets:
  1. Agent Reports project — `rcti_merchant` table (snake_case)
  2. APS project (optional) — `RCTI_Merchant` table (Title Case)

The APS write is skipped if APS_SUPABASE_URL is not set.

Usage:
    python sync_clarify_to_supabase.py [--dry-run] [--snapshot PATH] [--workspace SLUG]

Env vars:
    CLARIFY_API_KEY               Required when not using --snapshot
    CLARIFY_WORKSPACE_SLUG        Defaults to 'advanced-payment-solutions'
    SUPABASE_URL                  Agent Reports Supabase URL
    SUPABASE_SERVICE_ROLE_KEY     Agent Reports service role key
    APS_SUPABASE_URL              (optional) APS Supabase URL
    APS_SUPABASE_SERVICE_ROLE_KEY (optional) APS service role key
    DRY_RUN                       Set to 'true' to skip writes
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv
from supabase import Client, create_client

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
log = logging.getLogger(__name__)

# --- Clarify API config ---

CLARIFY_API_BASE = "https://api.clarify.ai/v1"
DEFAULT_WORKSPACE_SLUG = "advanced-payment-solutions"
CLARIFY_PAGE_SIZE = 1000   # docs allow up to 1000; minimises round-trips
CLARIFY_TIMEOUT = 60

# Snapshot fallback (opt-in via --snapshot)
DEFAULT_SNAPSHOT = Path("snapshot/_clarify_rcti_merchant_snapshot.json")

# --- Supabase column maps ---

# Snake-case columns (Agent Reports project schema)
_AGENT_REPORTS_COLUMNS = (
    "mid",
    "trading_name",
    "qantas_plan",
    "eftpos_structure",
    "number_of_terminals",
    "merchant_terminal_rental",
    "aps_terminal_rental",
    "merchant_status",
    "status",
    "agent_name",
    "agent_rate",
    "master_agent_name",
    "master_agent_rate",
    "business_niche",
)

# APS project column mapping. The APS table is mostly Title Case, but two
# columns inherit names from the original CSV ingest:
#   - `eftpos_structure` stays snake_case (matches the CSV header)
#   - `Merchant Staus` is misspelled in the live schema and we mirror that
#     exactly so the upsert matches the real column. Don't "fix" the typo
#     here unless you also rename the column server-side.
_APS_COLUMN_MAP = {
    "mid": "MID",
    "trading_name": "Trading Name",
    "qantas_plan": "Qantas Plan",
    "eftpos_structure": "eftpos_structure",
    "number_of_terminals": "Number of Terminals",
    "merchant_terminal_rental": "Merchant Terminal Rental",
    "aps_terminal_rental": "APS Terminal Rental",
    "merchant_status": "Merchant Staus",
    "status": "Status",
    "agent_name": "Agent Name",
    "agent_rate": "Agent Rate",
    "master_agent_name": "Master Agent Name",
    "master_agent_rate": "Master Agent Rate",
}


def _to_float(v: Any) -> float | None:
    """Best-effort numeric coercion. Empty strings and unparseable values become
    None so they land as SQL NULL rather than 0, which would silently corrupt
    rate math."""
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# --- Clarify REST loader ---

def _clarify_session() -> requests.Session:
    """Build a Session pre-authed for Clarify. Fails loud if the key is missing."""
    api_key = os.environ.get("CLARIFY_API_KEY")
    if not api_key:
        log.error(
            "CLARIFY_API_KEY is required. Set it in the environment, or pass"
            " --snapshot PATH to use the snapshot fallback."
        )
        sys.exit(1)
    s = requests.Session()
    s.headers.update({
        "Authorization": f"api-key {api_key}",
        "Accept": "application/json",
    })
    return s


def _list_all_records(
    session: requests.Session,
    workspace_slug: str,
    object_slug: str,
    filters: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Paginate /objects/{object_slug}/resources, return every record.

    Clarify uses offset pagination (`page[limit]`/`page[offset]`). The server
    silently caps the page size (requesting 1000 returns 500) and does not
    reliably send `links.next`, so we advance the offset by the number of
    records actually received and stop only when a page comes back empty.
    (The old short-page/next-link break exited after the first 500 of ~1,565
    merchants — new merchants beyond that window were never synced.)
    """
    url = f"{CLARIFY_API_BASE}/workspaces/{workspace_slug}/objects/{object_slug}/resources"
    out: list[dict[str, Any]] = []
    offset = 0
    while True:
        params: dict[str, str | int] = {
            "page[limit]": CLARIFY_PAGE_SIZE,
            "page[offset]": offset,
        }
        if filters:
            for key, value in filters.items():
                params[f"filter[{key}]"] = value
        resp = session.get(url, params=params, timeout=CLARIFY_TIMEOUT)
        if not resp.ok:
            log.error(
                "Clarify %s page failed: %s %s\nBody: %s",
                object_slug, resp.status_code, resp.reason, resp.text[:500],
            )
            resp.raise_for_status()
        body = resp.json()
        page = body.get("data", []) or []
        if not page:
            break
        out.extend(page)
        offset += len(page)
    return out


def _index_by_id(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Build {record_id: {name, commission_rate}} from a list of agent records.

    Tolerates `commission_rate` being either a number or a stringified number
    (Clarify serialises decimals as strings in some payloads).
    """
    out: dict[str, dict[str, Any]] = {}
    for rec in records:
        rid = rec.get("id")
        attrs = rec.get("attributes", {}) or {}
        out[rid] = {
            "name": attrs.get("name"),
            "commission_rate": _to_float(attrs.get("commission_rate")),
        }
    return out


def _load_from_clarify_api(workspace_slug: str) -> list[dict[str, Any]]:
    """Pull merchants + agents + master agents from Clarify REST and join.

    Three calls: agents, masters, merchants-filtered-by-category. Clarify REST
    returns `agent_id` and `master_agent_id` as direct values on `attributes`
    (not as proper JSON:API relationships), so we read them straight from
    `attributes` and resolve names from local indexes — cheaper than `?include=`
    and the lookups are O(1).
    """
    session = _clarify_session()

    log.info("Loading c_agent...")
    agents = _index_by_id(_list_all_records(session, workspace_slug, "c_agent"))
    log.info("  %d agents", len(agents))

    log.info("Loading c_master_agent...")
    masters = _index_by_id(_list_all_records(session, workspace_slug, "c_master_agent"))
    log.info("  %d master agents", len(masters))

    log.info("Loading company records (filter: company_category=Merchant)...")
    companies = _list_all_records(
        session, workspace_slug, "company",
        filters={"company_category": "Merchant"},
    )
    log.info("  %d merchant companies (includes leads without MIDs)", len(companies))

    rows: list[dict[str, Any]] = []
    for c in companies:
        attrs = c.get("attributes", {}) or {}
        agent_rec = agents.get(attrs.get("agent_id"))
        master_rec = masters.get(attrs.get("master_agent_id"))
        rows.append({
            "mid": attrs.get("merchant_id_mid"),
            "trading_name": attrs.get("name"),
            "qantas_plan": attrs.get("qantas_plan"),
            "eftpos_structure": attrs.get("debit_eftpos_structure"),
            "number_of_terminals": attrs.get("number_of_terminals"),
            "merchant_terminal_rental": attrs.get("merchant_terminal_rental"),
            "aps_terminal_rental": attrs.get("aps_terminal_rental"),
            "merchant_status": attrs.get("merchant_status"),
            "status": attrs.get("contract_status"),
            "agent_name": (agent_rec or {}).get("name"),
            "agent_rate": (agent_rec or {}).get("commission_rate"),
            "master_agent_name": (master_rec or {}).get("name"),
            "master_agent_rate": (master_rec or {}).get("commission_rate"),
            "business_niche": attrs.get("business_niche"),
        })
    return rows


# --- Snapshot fallback (opt-in only) ---

def _load_from_snapshot(snapshot_path: Path) -> list[dict[str, Any]]:
    """Read the committed snapshot file. Used only when --snapshot is passed."""
    if not snapshot_path.exists():
        log.error("Snapshot missing at %s", snapshot_path)
        sys.exit(1)
    data = json.loads(snapshot_path.read_text())
    if isinstance(data, dict):
        data = [{"mid": k, **v} for k, v in data.items()]
    if not isinstance(data, list):
        log.error("Snapshot at %s must be a JSON list or dict", snapshot_path)
        sys.exit(1)
    return data


# --- Row transform + invariant ---

def _apply_invariant(row: dict[str, Any]) -> dict[str, Any]:
    """Belt + suspenders: hybrid agents (agent == master) get master_rate=0.

    Catches Wayne Connell, Scott Griffiths, Tim Sefton, Peter Willis on their
    own merchants. Applied here regardless of source so neither a stale
    snapshot nor a future Clarify schema drift can smuggle a non-zero through.
    """
    agent = row.get("agent_name")
    master = row.get("master_agent_name")
    if agent and master and agent == master:
        row["master_agent_rate"] = 0.0
    return row


def _build_row(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Normalise a source entry into the Agent Reports row shape.

    Returns None for entries missing a MID — we skip rather than crash so a
    half-populated Clarify record can't take down the whole sync.
    """
    mid = entry.get("mid")
    if not mid:
        return None
    row = {
        "mid": str(mid).strip(),
        "trading_name": entry.get("trading_name"),
        "qantas_plan": entry.get("qantas_plan"),
        "eftpos_structure": entry.get("eftpos_structure"),
        "number_of_terminals": _to_float(entry.get("number_of_terminals")),
        "merchant_terminal_rental": _to_float(entry.get("merchant_terminal_rental")),
        "aps_terminal_rental": _to_float(entry.get("aps_terminal_rental")),
        "merchant_status": entry.get("merchant_status"),
        "status": entry.get("status"),
        "agent_name": entry.get("agent_name"),
        "agent_rate": _to_float(entry.get("agent_rate")),
        "master_agent_name": entry.get("master_agent_name"),
        "master_agent_rate": _to_float(entry.get("master_agent_rate")),
    }
    # Only when the source carries it: the committed snapshot predates the
    # field, and writing None from it would wipe every merchant's niche.
    if "business_niche" in entry:
        row["business_niche"] = entry.get("business_niche")
    return _apply_invariant(row)


# --- Supabase writers ---

def _upsert_chunked(client: Client, table: str, rows: list[dict[str, Any]], chunk: int = 500) -> int:
    """Upsert in chunks so we don't blow Supabase's per-request payload limit."""
    written = 0
    for i in range(0, len(rows), chunk):
        batch = rows[i:i + chunk]
        client.table(table).upsert(batch, on_conflict="mid").execute()
        written += len(batch)
        log.info("  upserted %d/%d", written, len(rows))
    return written


def _aps_chunked(client: Client, table: str, rows: list[dict[str, Any]], chunk: int = 500) -> int:
    """Same as _upsert_chunked but for the APS schema (Title Case columns).

    The APS table has NOT NULL constraints on two columns that Clarify can
    leave blank, so we default them for the APS write only (the Agent Reports
    target accepts nulls, so we don't mask the gap there):
      - `Merchant Staus` (sic) — unset for brand-new onboardings; default "Active".
      - `eftpos_structure` — unset for some merchants (e.g. cancelled ones never
        given a debit structure); default "Variable". A blank here previously
        crashed the whole sync with a NOT NULL violation (e.g. Q52706). This
        default only affects the APS analytics table, never the commission
        engine's `rcti_merchant` (which accepts nulls and, at calc time, reads
        Fixed/Variable from the RCTI terminal rate first anyway).
    Both defaults are logged so the gaps can be cleaned up in Clarify.
    """
    written = 0
    defaulted_mids: list[str] = []
    defaulted_eftpos_mids: list[str] = []
    for i in range(0, len(rows), chunk):
        batch = []
        for r in rows[i:i + chunk]:
            mapped = {_APS_COLUMN_MAP[k]: v for k, v in r.items() if k in _APS_COLUMN_MAP}
            if not mapped.get("Merchant Staus"):
                mapped["Merchant Staus"] = "Active"
                defaulted_mids.append(str(r.get("mid") or "<no-mid>"))
            if not mapped.get("eftpos_structure"):
                mapped["eftpos_structure"] = "Variable"
                defaulted_eftpos_mids.append(str(r.get("mid") or "<no-mid>"))
            batch.append(mapped)
        client.table(table).upsert(batch, on_conflict="MID").execute()
        written += len(batch)
        log.info("  APS upserted %d/%d", written, len(rows))
    if defaulted_eftpos_mids:
        log.warning(
            "Defaulted eftpos_structure to 'Variable' for %d MIDs (clean up in Clarify): %s",
            len(defaulted_eftpos_mids), ", ".join(defaulted_eftpos_mids),
        )
    if defaulted_mids:
        log.warning(
            "Defaulted Merchant Staus to 'Active' for %d MIDs (clean up in Clarify): %s",
            len(defaulted_mids),
            ", ".join(defaulted_mids[:25]) + (" …" if len(defaulted_mids) > 25 else ""),
        )
    return written


# --- Main ---

def sync(
    dry_run: bool = False,
    snapshot_path: Path | None = None,
    workspace_slug: str | None = None,
) -> dict[str, int]:
    """Run the full sync.

    If `snapshot_path` is provided, reads from that file (emergency fallback).
    Otherwise calls the Clarify REST API live.
    """
    if snapshot_path is not None:
        log.info("Loading from snapshot %s (live API skipped)", snapshot_path)
        raw = _load_from_snapshot(snapshot_path)
    else:
        slug = workspace_slug or os.environ.get("CLARIFY_WORKSPACE_SLUG") or DEFAULT_WORKSPACE_SLUG
        log.info("Loading from Clarify API (workspace: %s)", slug)
        raw = _load_from_clarify_api(slug)
    log.info("Source returned %d entries", len(raw))

    rows: list[dict[str, Any]] = []
    invariant_hits = 0
    skipped_no_mid = 0
    for entry in raw:
        row = _build_row(entry)
        if row is None:
            skipped_no_mid += 1
            continue
        if (
            row.get("agent_name")
            and row.get("master_agent_name")
            and row["agent_name"] == row["master_agent_name"]
            and row["master_agent_rate"] == 0.0
        ):
            invariant_hits += 1
        rows.append(row)

    log.info(
        "Mapped %d rows (%d skipped: no MID, %d invariant hits)",
        len(rows), skipped_no_mid, invariant_hits,
    )

    if dry_run or os.getenv("DRY_RUN", "false").lower() == "true":
        log.info("DRY-RUN: skipping Supabase writes. Sample rows:")
        for r in rows[:3]:
            log.info("  %s", r)
        return {"mapped": len(rows), "invariant": invariant_hits, "written": 0, "aps_written": 0}

    # Agent Reports target (always required)
    sb_url = os.environ.get("SUPABASE_URL")
    sb_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not sb_url or not sb_key:
        log.error("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required")
        sys.exit(1)
    client = create_client(sb_url, sb_key)
    log.info("Upserting %d rows to Agent Reports.rcti_merchant", len(rows))
    written = _upsert_chunked(client, "rcti_merchant", rows)

    # APS target (optional)
    aps_written = 0
    aps_url = os.environ.get("APS_SUPABASE_URL")
    aps_key = os.environ.get("APS_SUPABASE_SERVICE_ROLE_KEY")
    if aps_url and aps_key:
        aps_client = create_client(aps_url, aps_key)
        log.info("Upserting %d rows to APS.RCTI_Merchant", len(rows))
        aps_written = _aps_chunked(aps_client, "RCTI_Merchant", rows)
    else:
        log.info("APS sync skipped (APS_SUPABASE_URL not set)")

    return {
        "mapped": len(rows),
        "invariant": invariant_hits,
        "written": written,
        "aps_written": aps_written,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sync Clarify → Supabase RCTI tables")
    parser.add_argument("--dry-run", action="store_true", help="Read + map only; skip writes")
    parser.add_argument(
        "--snapshot",
        type=Path,
        default=None,
        help="Use snapshot file instead of live Clarify API (emergency fallback)",
    )
    parser.add_argument(
        "--workspace",
        type=str,
        default=None,
        help=f"Clarify workspace slug (default: {DEFAULT_WORKSPACE_SLUG})",
    )
    args = parser.parse_args()
    result = sync(
        dry_run=args.dry_run,
        snapshot_path=args.snapshot,
        workspace_slug=args.workspace,
    )
    log.info("Result: %s", result)
