# PayFlow · Step 1

Single-currency simulator schema for Python 3.12+ and Docker Compose v2.
Run from this directory with port 5432 available.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
docker compose up -d --wait
alembic upgrade head
alembic check
python -m pytest -q
```

The default local URL is postgresql://payflow:payflow@127.0.0.1:5432/payflow.
Override DATABASE_URL to use a separate disposable database. The application
selects asyncpg and migrations select psycopg. Compose credentials are for local
development only. Run docker compose stop to stop PostgreSQL and retain data.

## Schema contract

- app/db.py provides an async Session factory. Use one session per task.
- app/models.py maps accounts, idempotency keys, payments, ledger entries and
  mock bank charges. Money uses Decimal and NUMERIC(19,4). Future request
  validation must reject excess precision before PostgreSQL rounds it.
- migrations/versions/0001_initial.py installs transition guards and deferred
  posting checks. Use Alembic since metadata.create_all omits these triggers.
  An initiated payment must pass through processing. Only success permits
  postings and requires exactly one matching debit and credit. Ordinary
  updates and deletes of ledger rows fail at constraint check time.
- The simulated bank owns independent records keyed by payment UUID without
  a local payment foreign key. Future bank calls must commit independently.
- tests/test_schema.py forces deferred checks before rolling back fixtures.
  It tests posting integrity only. Balance synchronization, atomic key
  reservation, retry behavior and recovery require the later service layers.
