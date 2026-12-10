# Request: the server control center (screen for the front end)

For the front-end developer. The API is done and tested (differentiator #10). Fields:
`docs/api/openapi.json`; the entry "2026-11-25: The control center" in
`docs/api/CHANGELOG.md`. Regenerate `src/lib/api/schema.d.ts`.

## Settings › Server (one page)

- `GET /api/v1/ops/status` → `{overall, checked_at, checks[]}`; each check: `name`,
  `result` (`ok`, `problem`, `skipped`), `detail` (one sentence: show it as it is), `data`.
- 404 means the page is off for this person or server: hide the menu entry. Call it once
  when Settings opens; show the entry only on 200.
- Layout: a banner from `overall` ("All good" / "Needs attention"), then one row per check
  with a green, red or grey mark, its title and `detail`. Titles: api "API", database
  "Database", worker "Worker", virus_scanner "Virus scanner", disk_uploads "Disk: uploaded
  files", disk_database "Disk: database", memory "Memory", cpu "CPU", backup "Backups",
  version "Version", outbox "Events", cost "Cost".
- Optional bars from `data`: disks (`free_bytes`/`total_bytes`), memory
  (`available_bytes`/`total_bytes`). Cost: `data.monthly`, `data.yearly`, `data.currency`.
- A **Check again** button re-fetches. No auto-refresh faster than once a minute.
