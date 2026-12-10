# Dashboard

SvelteKit dashboard for Workflow Audit, built on `server-ui v0.7.0` (shadcn-svelte,
LayerChart, `@sveltejs/adapter-bun`). It is read-only: every page asks the audit
engine (`workflow-audit dashboard-view`) for one JSON payload and renders it.

```sh
bun install
bun run dev            # http://localhost:5173
bun run build          # production bundle in build/
bun run check          # svelte-kit sync + strict svelte-check + page contract (scripts/check-pages.ts)
bun run lint           # prettier --check (bun run format writes)
bun run test           # page-contract unit test + Playwright desktop/phone + Axe
bun run fallow         # dead code and duplicates
```

Run the production build:

```sh
WORKFLOW_AUDIT_DATA_DIR=~/.local/share/workflow-audit-v3 PORT=4173 HOST=127.0.0.1 bun build/index.js
```

## Routes

All tabs share the filter bar (window `24h`/`7d`/`30d`/`alles`, project, harness, model)
and the Flythrough.

| Route        | Tab        | Content                                                                     |
| ------------ | ---------- | --------------------------------------------------------------------------- |
| `/`          | Reviews    | CLEAN staircase per round, scope creep per reviewer, longest review chains  |
| `/context`   | Kontext    | Failure rates per context band, 150k contrasts, sediment and limit slider   |
| `/worktrees` | Worktrees  | Close alerts, write-burst timeline, overlapping writes                      |
| `/files`     | Dateien    | Growth signals, session scatter, fix magnets, change coupling               |
| `/compare`   | Vergleiche | Driver ranking (Spearman ρ, not causal), models, implementer/reviewer pairs |
| `/graph`     | Graph      | Delegation tree and largest roots                                           |

`?thread=<id>` on any route opens the **Flythrough** for that thread: docked beside the
tab on desktop, a drawer on phones. It shows the thread's turns, tool calls, file writes
(with an optional diff) and linked threads. Excerpts come from `transcripts.local.sqlite`
in the data directory when the ingest sidecar wrote it.

Every finding carries an `explorativ` badge: the numbers describe what happened, they do
not prove a cause.

## Data

| Variable                       | Effect                                                                            |
| ------------------------------ | --------------------------------------------------------------------------------- |
| `WORKFLOW_AUDIT_DATA_DIR`      | Store the engine reads (`ingest.sqlite`, `transcripts.local.sqlite`)              |
| `WORKFLOW_AUDIT_BIN`           | Engine binary; default is the nearest `.venv/bin/workflow-audit`, then `PATH`     |
| `WORKFLOW_AUDIT_FIXTURE=1`     | Skip the engine and serve the anonymized sample in `fixtures/dashboard.json`      |
| `WORKFLOW_AUDIT_ALLOWED_HOSTS` | Extra `Host` names besides `localhost`, `127.0.0.1` and `[::1]` (comma-separated) |
| `PORT`, `HOST`                 | Listen address of `build/index.js`                                                |

Without a store the dashboard shows the sample with a "Beispieldaten" notice. A failed
engine call or a store that still needs a backfill gets its own alert instead of data.
