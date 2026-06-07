# Refreshing the Clarify snapshot

The sync script reads from `snapshot/_clarify_rcti_merchant_snapshot.json`.
Until Clarify ships REST GA, that file is refreshed manually through a
Claude Code session that has the Clarify MCP connected.

## Steps

1. Open this repo in Claude Code with the Clarify MCP server attached.
2. Paginate `c_merchant` joined with `c_agent` and `c_master_agent`:

   ```sql
   SELECT m.mid,
          m.name              AS trading_name,
          m.qantas_plan,
          m.debit_eftpos_structure AS eftpos_structure,
          m.number_of_terminals,
          m.merchant_terminal_rental,
          m.aps_terminal_rental,
          m.merchant_status,
          m.contract_status   AS status,
          a.name              AS agent_name,
          a.commission_rate   AS agent_rate,
          ma.name             AS master_agent_name,
          ma.commission_rate  AS master_agent_rate
   FROM c_merchant m
   LEFT JOIN c_agent a         ON a._id  = m.agent_id
   LEFT JOIN c_master_agent ma ON ma._id = m.master_agent_id
   ORDER BY m.mid
   ```

   Use `limit: 25, offset: 0, 25, 50, ...` until a page returns fewer than 25 rows.

3. Write each page to `snapshot/raw_pages/page_<offset>.json` as a JSON array.

4. Merge into the canonical snapshot:

   ```bash
   python3 -c "import json, pathlib; out=[]; [out.extend(json.loads(p.read_text())) for p in sorted(pathlib.Path('snapshot/raw_pages').glob('*.json'))]; pathlib.Path('snapshot/_clarify_rcti_merchant_snapshot.json').write_text(json.dumps(out, indent=2))"
   ```

5. Sanity check locally:

   ```bash
   python sync_clarify_to_supabase.py --dry-run
   ```

6. Commit and push:

   ```bash
   git add snapshot/_clarify_rcti_merchant_snapshot.json
   git commit -m "snapshot: refresh from Clarify $(date -u +%Y-%m-%d)"
   git push origin master
   ```

   The GitHub Action triggers on push and runs the live sync.
