# Agentcy — HubSpot Ingestion Service

The ingestion layer behind [Agentcy](https://agentcy.framer.ai/), an AI agent platform
for business workflow automation. It turns HubSpot webhook deliveries into validated,
deduplicated CRM records with a full audit trail.

**Stack:** Python 3.11 · FastAPI (async) · PostgreSQL · SQLAlchemy 2.0 / asyncpg · LangChain · Alembic

---

## What it does

```
HubSpot webhook  ─►  POST /webhooks/hubspot
                        │  verify v3 signature
                        │  INSERT ... ON CONFLICT DO NOTHING   ← idempotency boundary
                        │  enqueue one job per *new* event
                        ▼  202 Accepted  (no model call on this path)
                     ingestion_jobs
                        │
                     worker  ── claim with SELECT ... FOR UPDATE SKIP LOCKED
                        │  LangChain → LLM, bound to a Pydantic schema
                        │  content hash + occurred_at ordering guard
                        ▼  upsert-on-conflict
                     contact_records          job_log_entries (audit trail)
```

The webhook handler does only what is needed to make a delivery durable and
idempotent, then returns. Extraction — the slow part — happens in a separate worker
process, so HubSpot's delivery timeout is never coupled to model latency, and a slow
model call can't trigger a redelivery storm.

---

## Three decisions worth explaining

### 1. Idempotency lives in the database, not in application logic

HubSpot retries on a slow acknowledgement, and its deliveries are not ordered. Three
different things get called "duplicates" here, and each needs a different mechanism:

| Failure mode | Mechanism | Where |
|---|---|---|
| Same `eventId` delivered twice | Primary key on `webhook_events` + `ON CONFLICT DO NOTHING` | [`pipeline.record_events`](src/agentcy/ingestion/pipeline.py) |
| Older edit arrives after a newer one | Compare delivery `occurredAt` against stored `source_updated_at`; refuse to move the row backwards | [`dedup.upsert_contact`](src/agentcy/ingestion/dedup.py) |
| Newer event, semantically identical payload | sha256 over the normalized extraction; skip the write | [`dedup.content_hash`](src/agentcy/ingestion/dedup.py) |

Both guards live in the `ON CONFLICT ... WHERE` clause rather than in a
read-then-write in Python. Two workers racing on the same object therefore cannot
interleave a stale write between another's read and its update — the check and the
write are one statement.

Synthetic testing only ever reproduced the third case, because a test harness emits
events in the order it generated them and delivers each once. The first two are
properties of the network, not of the data. [`tests/test_idempotency.py`](tests/test_idempotency.py)
now reproduces all three.

### 2. The schema is designed around three known read paths

`ingestion_jobs` and `job_log_entries` are written once per event and read constantly.
Effectively all read traffic is three queries, and each gets one composite index whose
**leading column matches the equality predicate** and whose **trailing column matches
the sort** — so the planner gets the filter and the ordering from a single index and
never sorts:

| Query | Index |
|---|---|
| `WHERE status='pending' ORDER BY created_at` (worker poll) | `ix_jobs_pending_created (created_at) WHERE status='pending'` |
| `WHERE hubspot_object_id=? ORDER BY created_at DESC` | `ix_jobs_object_created (hubspot_object_id, created_at)` |
| `WHERE job_id=? ORDER BY ts` (audit trail) | `ix_log_job_ts (job_id, ts)` |

The queue index is **partial**. Pending rows are a small, roughly constant slice while
the table grows without bound, so restricting the index to that slice keeps its size
proportional to the backlog rather than to the history.

[Migration 0002](migrations/versions/0002_composite_indexes.py) adds them
`CONCURRENTLY`, so applying it against a live table takes no write lock.

### 3. Extraction is schema-bound, and the validation rate is honest

`with_structured_output(ExtractedContact)` binds the model to a Pydantic schema at the
tool-call layer, so shape violations are caught and retried by the SDK instead of being
regex-scraped out of prose.

Two details that matter more than they look:

- **`extra="forbid"`.** A hallucinated field is a validation *failure*, not a silently
  dropped key.
- **First-pass vs. repaired outcomes are reported separately.**
  [`ExtractionResult.first_pass`](src/agentcy/ingestion/extraction.py) distinguishes
  "validated immediately" from "needed the repair pass." Collapsing the two would make
  a first-pass validation rate unfalsifiable, so the pipeline records the distinction
  on every job.

Every field is nullable by design: a contact note may genuinely not mention a company,
and a null beats an invented value. The prompt says so explicitly.

The pipeline is coupled to the schema, not to a vendor SDK. `_build_model()` resolves
the provider through LangChain's `init_chat_model`, so swapping model providers is a
config change (`AGENTCY_EXTRACTION_PROVIDER` / `AGENTCY_EXTRACTION_MODEL`) rather than
a code change, and nothing downstream of extraction knows which provider answered.

---

## Running it

```bash
# 1. Postgres
docker compose up -d postgres          # or: brew services start postgresql@17

# 2. Install (pick an LLM provider extra: openai | google | mistral)
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,openai]"

# 3. Configure
cp .env.example .env                   # set the provider/model, API key, HubSpot secret

# 4. Migrate
alembic upgrade head

# 5. Run
uvicorn agentcy.main:app --reload      # API
python -m agentcy.worker               # worker (separate shell)
```

| Endpoint | Purpose |
|---|---|
| `POST /webhooks/hubspot` | Signed HubSpot webhook intake |
| `GET /jobs?status=failed` | Recent jobs by status |
| `GET /jobs?object_id=123` | One record's ingestion history |
| `GET /jobs/{id}` | Job detail with its full audit trail |
| `GET /stats` | Queue depth by status |
| `GET /healthz`, `/readyz` | Liveness / readiness |

### Running the tests

```bash
pytest                                  # pure-logic tests run anywhere
createdb agentcy_test && pytest         # + the database-backed idempotency tests
```

The idempotency tests need a real Postgres — they exercise `ON CONFLICT` semantics,
which is exactly the part that can't be faked with a mock. Without a reachable test
database they **skip**, so treat a fully-skipped run as an incomplete one.

### Benchmarking the read path

```bash
python -m bench.seed --rows 60000
python -m bench.bench_queries --iterations 200 --drop-indexes
```

`--drop-indexes` measures each query without the composite indexes, rebuilds them,
and re-measures — printing p50/p95/p99 and the `EXPLAIN (ANALYZE, BUFFERS)` plan for
each, so a latency figure is attributable to a specific plan change rather than to
cache warmth. It drops and recreates real indexes; point it at a scratch database.

**Measured run** — 60,000 jobs / 180,000 log entries, 200 iterations per query:

| Query | p95 before | p95 after | Plan change |
|---|---|---|---|
| `queue_poll` | 1.919 ms | 0.152 ms | Seq Scan + Sort → Index Scan (`ix_jobs_pending_created`) |
| `object_history` | 1.535 ms | 0.098 ms | Seq Scan → Bitmap Index Scan (`ix_jobs_object_created`) |
| `status_dashboard` | 2.060 ms | 0.097 ms | Seq Scan + Sort → Index Scan Backward (`ix_jobs_status_created`) |
| `job_audit_trail` | 4.123 ms | 0.064 ms | Seq Scan + Sort → Index Scan (`ix_log_job_ts`) |

The before-plans all show a full sequential scan discarding ~57k–180k rows, followed
by an in-memory sort; the after-plans read the rows already ordered and stop at the
`LIMIT`. `job_audit_trail` gains the most because it was scanning the largest table
to return three rows.

> **Environment:** Apple M5, macOS 26.5, PostgreSQL 17.11 (Homebrew), default
> `shared_buffers=128MB`, loopback connection, working set fully cached.
>
> These are local single-client numbers and are *not* a production figure — no
> network round-trip, no concurrency, no cold cache, no connection-pool wait. The
> ratio between the two columns is the transferable result; the absolute values are
> a floor. Re-run it on your own hardware and quote what it prints.

---

## Layout

```
src/agentcy/
  main.py              FastAPI app + structured logging
  config.py            pydantic-settings, AGENTCY_ prefix
  db.py                async engine, session scope
  models.py            schema + index rationale
  schemas.py           Pydantic contracts (LLM target, API responses)
  security.py          HubSpot v3 signature verification
  worker.py            queue drainer, SKIP LOCKED, one txn per job
  api/                 webhooks · jobs · health
  ingestion/           extraction (LangChain) · dedup · pipeline
migrations/            Alembic; 0002 adds the composite indexes CONCURRENTLY
tests/                 validation, hashing, signatures, idempotency
bench/                 seed + EXPLAIN-backed latency benchmark
```
