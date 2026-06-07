#!/usr/bin/env python3
"""
Sync Clarify CRM merchants → Supabase RCTI tables.

Replaces the previous Attio sync (virsyn-tech/attio-supabase-sync) now that
Clarify is the system of record for the merchant→agent dimension.

Source: a JSON snapshot at `snapshot/_clarify_rcti_merchant_snapshot.json`.
The snapshot is refreshed manually via Claude Code (see snapshot/REFRESH.md)
until Clarify's REST API exits Early Access. After that, we can swap
`_load_clarify_source` to call REST directly; the rest of the script is unchanged.

Two Supabase targets:
  1. Agent Reports project — `rcti_merchant` table (snake_case)
  2. APS project (optional) — `RCTI_Merchant` table (Title Case)

The APS write is skipped if APS_SUPABASE_URL is not set.

Usage:
    python sync_clarify_to_supabase.py [--dry-run] [--snapshot PATH]

Env vars:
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

from dotenv import load_dotenv
from supabase import Client, create_client

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
log = logging.getLogger(__name__)

DEFAULT_SNAPSHOT = Path("snapshot/_clarify_rcti_merchant_snapshot.json")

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
    """Best-effort numeric coercion. Empty strings and unparseable values become None
    so they land as SQL NULL rather than 0, which would silently corrupt rate math."""
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _load_clarify_source(snapshot_path: Path) -> list[dict[str, Any]]:
    """Return a list of merchant rows.

    Today: reads from a committed JSON snapshot.
    Tomorrow (Clarify REST GA): call `https://api.clarify.ai/v1/records/c_merchant`
    with the appropriate joins and return the same list shape.
    """
    if not snapshot_path.exists():
        log.error("Snapshot missing at %s. See snapshot/REFRESH.md", snapshot_path)
        sys.exit(1)
    data = json.loads(snapshot_path.read_text())
    if isinstance(data, dict):
        # Tolerate the {mid: {...}} shape just in case a manual edit pivots it.
        data = [{"mid": k, **v} for k, v in data.items()]
    if not isinstance(data, list):
        log.error("Snapshot at %s must be a JSON list or dict", snapshot_path)
        sys.exit(1)
    return data


def _apply_invariant(row: dict[str, Any]) -> dict[str, Any]:
    """Belt + suspenders: hybrid agents (agent == master) get master_rate=0.

    Snapshot build already enforces this, but we re-apply at write time so any
    hand-edited snapshot can't smuggle a stale value into production.
    """
    agent = row.get("agent_name")
    master = row.get("master_agent_name")
    if agent and master and agent == master:
        row["master_agent_rate"] = 0.0
    return row


def _build_row(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Map a snapshot entry to a row dict keyed by snake_case columns.

    Returns None for entries missing a MID — we skip rather than crash so a
    half-written snapshot can't take down the whole sync.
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
    return _apply_invariant(row)


def _upsert_chunked(client: Client, table: str, rows: list[dict[str, Any]], chunk: int = 500) -> int:
    """Upsert in chunks so we don't blow Supabase's per-request payload limit.

    The PostgREST client doesn't paginate `upsert` itself; large payloads either
    silently truncate or 413. 500 rows per call is a known-safe ceiling.
    """
    written = 0
    for i in range(0, len(rows), chunk):
        batch = rows[i:i + chunk]
        client.table(table).upsert(batch, on_conflict="mid").execute()
        written += len(batch)
        log.info("  upserted %d/%d", written, len(rows))
    return written


def _aps_chunked(client: Client, table: str, rows: list[dict[str, Any]], chunk: int = 500) -> int:
    """Same as _upsert_chunked but for the APS schema (Title Case columns).

    The APS table uses 'MID' as the conflict key. We translate snake_case keys
    to Title Case right before sending.
    """
    written = 0
    for i in range(0, len(rows), chunk):
        batch = [
            {_APS_COLUMN_MAP[k]: v for k, v in r.items() if k in _APS_COLUMN_MAP}
            for r in rows[i:i + chunk]
        ]
        client.table(table).upsert(batch, on_conflict="MID").execute()
        written += len(batch)
        log.info("  APS upserted %d/%d", written, len(rows))
    return written


def sync(dry_run: bool = False, snapshot_path: Path = DEFAULT_SNAPSHOT) -> dict[str, int]:
    raw = _load_clarify_source(snapshot_path)
    log.info("Loaded %d entries from %s", len(raw), snapshot_path)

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
    parser = argparse.ArgumentParser(description="Sync Clarify snapshot → Supabase RCTI tables")
    parser.add_argument("--dry-run", action="store_true", help="Read + map only; skip writes")
    parser.add_argument("--snapshot", type=Path, default=DEFAULT_SNAPSHOT, help="Snapshot JSON path")
    args = parser.parse_args()
    result = sync(dry_run=args.dry_run, snapshot_path=args.snapshot)
    log.info("Result: %s", result)
