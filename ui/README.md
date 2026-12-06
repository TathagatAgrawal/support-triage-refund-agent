# Support Triage UI

A customer portal and a reviewer console for the support triage agent (spec §13.3), built with Vite, React 19, TypeScript, and Meta's [Astryx](https://github.com/meta/astryx) components (neutral theme, pre-built CSS, no StyleX compiler).

## Run

Start the API from the repo root, then the dev server:

```bash
uv run triage --db demo.db serve --date 2026-12-01   # API on http://127.0.0.1:8000
cd ui && npm install && npm run dev                   # UI on http://localhost:5173
```

The dev server proxies `/api/*` to the API (`TRIAGE_API_URL` overrides the target), so the browser talks to one origin. Submitting a ticket, replying, and reviewing call the configured LLM profile; browsing does not.

## Screens

- **Customer:** Your orders → Get help (form; text optional) → Your requests → Request detail (outcome, order question, progress).
- **Reviewer:** Queue → Decision (proposal, rules, approve with amount / reject with override, audit trail) and All tickets.

Use the top-bar switch to change portals and the customer picker to act as another seeded customer. The sun/moon button cycles system, light, and dark modes.

## Code

- `src/api.ts`: typed client for the HTTP API.
- `src/router.ts`: hash routes; `src/context.ts`: app state (customer, metadata, refresh counter); `src/data.ts`: load/poll hooks.
- `src/format.ts`: money, dates, and the labels for problems, actions, reasons, and guardrail rules.
- `src/pages/`: one file per screen; `src/components/common.tsx`: shared pieces.

## Checks

```bash
npm run lint     # oxlint
npm run build    # type-check (tsc) and production build
```

`AGENTS.md` holds the Astryx component guide for coding agents (written by `npx astryx init`).
