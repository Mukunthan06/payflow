# PayFlow

A Python payment simulator for exploring retries, concurrent transfers, and double-entry accounting in PostgreSQL.

Imagine sending **25.0000** to another account. The bank accepts the charge, but the connection drops before the caller receives a receipt. The caller retries. How can the system finish the transfer without charging twice?

PayFlow's goal is **at most one financial effect per logical payment**, even when requests, callbacks, and recovery attempts overlap.

> **Current status · Milestone 1** — The database schema, migrations, and five integrity tests are available. The HTTP API, mock bank, reconciliation worker, and dashboard are planned. End-to-end retry safety and balance consistency under load remain unverified.

## Run the database and tests

Install Python 3.12 or later and Docker with Compose v2. Start Docker Desktop on Windows. Open a terminal in the folder containing `alembic.ini` and `docker-compose.yml`. Keep port 5432 available.

### Windows PowerShell

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
docker compose up -d --wait
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m pytest -v
```

### macOS and Linux

```bash
python3 --version
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
docker compose up -d --wait
python -m alembic upgrade head
python -m pytest -v
```

Expect **5 passed**. The tests accept a balanced pair and reject a missing credit, a mismatched credit, a duplicate debit, and a payment that skips processing. They force deferred checks before rolling back test data.

Compose starts PostgreSQL 18. The tests run on the host. The default connection is `postgresql://payflow:payflow@127.0.0.1:5432/payflow`. These credentials are for local demos only. Set `DATABASE_URL` to use a different disposable database. Check that variable before running migrations.

Use `docker compose ps` to check database health and `docker compose logs db` to diagnose startup issues. Run `docker compose stop` to stop PostgreSQL while keeping its data.

## What the database enforces

| Table | Role and constraints |
| --- | --- |
| `accounts` | Stores nonnegative balances in a single currency. |
| `idempotency_keys` | Stores a unique key, SHA-256 payload digest, processing status, and completed HTTP response. |
| `payments` | Links one payment to each used key at most. Requires distinct accounts, a positive amount, and valid state transitions. |
| `ledger_entries` | Stores signed postings with at most one debit and one credit per payment. Triggers reject updates and deletes. |
| `bank_charges` | Stores the simulated bank's decision independently, keyed by payment UUID. |

Money uses Python `Decimal` and PostgreSQL `NUMERIC(19,4)`. The planned API will reject excess fractional digits before PostgreSQL can round them.

```mermaid
stateDiagram-v2
    [*] --> INITIATED
    INITIATED --> PROCESSING
    PROCESSING --> SUCCEEDED
    PROCESSING --> FAILED
```

A successful payment must have two matching postings at commit. Every other state requires zero postings. Deferred constraint triggers let the transaction insert the two rows separately and check the final result together. **Use Alembic to install the triggers.** Creating tables from ORM metadata alone omits them.

| Example payment | Account | Entry | Signed amount |
| --- | --- | --- | ---: |
| P1 | Sender | DEBIT | -25.0000 |
| P1 | Recipient | CREDIT | +25.0000 |
| | | **Net** | **0.0000** |

### Inspect the ledger

Open a database shell with `docker compose exec db psql -U payflow -d payflow` and run the following queries. Enter `\q` to exit.

```sql
SELECT COUNT(*) AS entries,
       COALESCE(SUM(signed_amount), 0.0000) AS net
FROM ledger_entries;

SELECT p.id, COUNT(e.id) AS postings, SUM(e.signed_amount) AS net
FROM payments AS p
LEFT JOIN ledger_entries AS e ON e.payment_id = p.id
WHERE p.status = 'SUCCEEDED'
GROUP BY p.id
HAVING COUNT(e.id) <> 2 OR SUM(e.signed_amount) <> 0;
```

The first query should report a net of zero, including on an empty database. The second should return no rows. Checking each payment catches errors that could cancel out across transfers. Neither query proves account balances were updated correctly. That requires settlement and concurrency tests.

## Planned payment architecture

```mermaid
flowchart LR
    Client[Client or dashboard] --> API[FastAPI payment service]
    API --> DB[(PostgreSQL)]
    API -->|Charge by payment ID| Bank[Mock bank]
    Bank -->|Webhook| Settle[Settlement]
    API --> Settle
    Worker[Reconciliation worker] -->|Find stale payments| DB
    Worker -->|Check status| Bank
    Worker --> Settle
    Settle --> DB
```

1. **Reserve the request.** Require an `Idempotency-Key` header. Hash a canonical JSON payload with SHA-256. Use `INSERT ... ON CONFLICT DO NOTHING` and persist the new payment with its key in one transaction.
2. **Contact the bank.** Commit the transition to `PROCESSING` before calling the bank over HTTP. Reuse the payment UUID for every attempt. Never hold account locks during an HTTP call.
3. **Settle once.** The response handler, webhook, and worker share one settlement path. Lock the payment and check its state. For a successful transfer, lock both accounts in ascending ID order with `SELECT ... FOR UPDATE`, check funds, update balances, insert both postings, and save the terminal state and cached response in one transaction.
4. **Recover uncertain outcomes.** An asyncio task managed by FastAPI's lifespan will poll stale `PROCESSING` rows. A timeout after a charge leaves the outcome unknown. Query the bank before retrying. Record failure only when the outcome is definitive.

**Open design decision:** Two concurrent payments could both receive bank approval before local settlement exhausts the sender's balance. The design needs a durable funds reservation before charging or a compensating reversal after a failed settlement. A local PostgreSQL rollback cannot undo an external charge.

### Planned HTTP contract

| Method | Route | Purpose |
| --- | --- | --- |
| POST | `/api/payments` | Submit a transfer with an idempotency key. |
| POST | `/mock-bank/charge` | Simulate a charge keyed by payment UUID. |
| GET | `/mock-bank/status/{payment_id}` | Resolve an uncertain bank outcome. |
| POST | `/api/chaos/config` | Configure post-charge timeouts, transient 500 errors, and duplicate callbacks. |

For a reused key, compare the payload digest first. A mismatch returns **422**. With a matching digest, an in-progress request returns **409** and a completed request replays its saved status code and body.

## Implementation map

| Location | What to review |
| --- | --- |
| [app/db.py](app/db.py) | SQLAlchemy 2.0 async engine, asyncpg, and sessions with `expire_on_commit=False`. |
| [app/models.py](app/models.py) | Typed models, money columns, constraints, and reconciliation index. |
| [migrations/env.py](migrations/env.py) | Synchronous Alembic migrations using psycopg. |
| [Initial migration](migrations/versions/0001_initial.py) | Payment transition and deferred ledger triggers. |
| [Schema tests](tests/test_schema.py) | pytest and pytest-asyncio checks against PostgreSQL. |

## Roadmap

- [x] **1 · Database foundation** — Schema, migration, and integrity tests.
- [ ] **2 · Payment service** — FastAPI, Uvicorn, Pydantic v2, key reservation, and transactional settlement.
- [ ] **3 · Mock bank** — Durable charge decisions, fault injection, and duplicate callbacks.
- [ ] **4 · Reconciliation** — Recover stale payments after timeouts and process crashes.
- [ ] **5 · Dashboard** — Submit transfers, fire concurrent retries, adjust chaos rates, and inspect balances and ledger totals.
- [ ] **6 · Reliability tests** — Use HTTPX AsyncClient to race duplicate requests, competing withdrawals, and callbacks. Check bank charge counts, final balances, posting pairs, and recovery after restart.

PayFlow is an educational simulator. Use synthetic accounts and local test data only.
