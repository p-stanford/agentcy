# Agentcy Ingestion Service — Project Notes

_Last updated: 2026-12-03_

Running log of decisions and progress so work can continue on any machine.
See `README.md` for the architecture and design rationale.

---

## Goal

Take the HubSpot ingestion service from "works locally against synthetic events"
to a **deployed service processing real HubSpot portals**, with the headline
metrics (first-pass validation rate, records/month, connected portals)
computed from the production job log rather than estimated.

## Locked decisions

| Decision | Choice |
|---|---|
| LLM provider | Claude (Anthropic) via LangChain `init_chat_model` |
| Database | Neon Postgres via the Vercel Marketplace (free tier), resource `agentcy-db` |
| Hosting | Vercel, team `Agentcy` (`agentcy5`), project `agentcy-api` |
| Worker | Vercel Schedule draining the queue (`run_once`) every minute — keeps the `SKIP LOCKED` queue design |
| DB endpoint | Direct (unpooled) Neon endpoint — asyncpg's prepared-statement cache is incompatible with PgBouncer transaction pooling |

## Current status

- ✅ Tests: 25 passing, including the Postgres-backed idempotency tests.
- ✅ Neon database provisioned; migrations `0001` + `0002` applied (Postgres 18.7).
- ⏳ API not deployed yet.
- ⏳ **Known gap:** real HubSpot webhooks carry only `eventId` / `objectId` /
  changed property — not the record's properties or notes. Extraction currently
  reads `payload["properties"]` / `payload["notes"]`, which only synthetic events
  include. The worker must fetch the full record from the HubSpot API (OAuth per
  portal) before extracting.

## Next steps

1. HubSpot OAuth install flow + per-portal token storage (with refresh).
2. Worker: fetch the contact + associated notes from HubSpot before extraction.
3. `GET /metrics` — first-pass rate, repaired rate, failure rate, records/month,
   connected portals — computed from `job_log_entries`.
4. Install `langchain-anthropic`; configure Claude as the extraction model.
5. Deploy API to Vercel; add the queue-drain schedule.
6. HubSpot developer account + test portal; end-to-end run on real data.

---

## Update — 2026-12-03 (database provisioned, config for hosted Postgres)

**What was done**
- Linked the repo to Vercel project `agentcy5/agentcy-api`.
- Provisioned Neon Postgres (`agentcy-db`) through the Vercel Marketplace; its
  env vars are attached to all Vercel environments.
- `config.py`: `database_url` now falls back to Neon's `DATABASE_URL_UNPOOLED`
  when `AGENTCY_DATABASE_URL` is unset, and `to_asyncpg_url()` normalizes
  libpq-style URLs (`postgresql://…?sslmode=require&channel_binding=require`)
  into the `postgresql+asyncpg://…?ssl=require` form asyncpg accepts.
- Ran `alembic upgrade head` against Neon.

**Verified**
- `tests/test_config.py` (5 new tests): URL normalization, precedence of
  `AGENTCY_DATABASE_URL`, fallback to the Neon variable.
- Neon has all 4 tables and all 7 `ix_*` indexes, including the partial queue
  index created `CONCURRENTLY`.

**Gotchas**
- **Hidden `.pth` on macOS:** in an iCloud-synced folder, macOS can flag the
  editable install's `_editable_impl_agentcy.pth` as hidden, and Python 3.12
  skips hidden `.pth` files → `ModuleNotFoundError: agentcy`. Fixed for tests
  with `pythonpath = ["src"]` in `pyproject.toml`; for other commands run
  `chflags nohidden .venv/lib/python3.12/site-packages/*.pth` or set `PYTHONPATH=src`.
- `vercel link` / `vercel integration add` append `.env*` to `.gitignore`;
  `.gitignore` now has `.env*` followed by `!.env.example` so the example file
  stays tracked. `.env.local` (pulled secrets) and `.vercel/` are ignored.
- To run migrations against Neon locally:
  `set -a; source .env.local; set +a; PYTHONPATH=src alembic upgrade head`.
