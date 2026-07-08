# DB-Sentinel 🛡️

A database administration toolkit that automates the most time-consuming DBA tasks:
automated backups with retention policies, restore verification, user & permission audits,
table health reports, and webhook alerting — all with a structured audit log.

Built with Python, PostgreSQL, and MySQL. Designed for teams managing multiple database
instances without a dedicated 24/7 DBA team.

---

## Features

| Feature | Description |
|---|---|
| **Automated Backups** | pg_dump / mysqldump with gzip compression and configurable retention |
| **Restore Verification** | Restores backup to temp DB, runs integrity checks, reports pass/fail |
| **User & Permission Audit** | Lists all users, roles, and object-level grants in a readable report |
| **Table Health Report** | Detects bloat, missing indexes, row counts, last vacuum/analyze |
| **Webhook Alerting** | Sends JSON payloads to Slack/Teams/PagerDuty on failure |
| **Structured Audit Log** | Every action written to `audit_log` table with timestamp, result, and metadata |

---

## Architecture

```
db-sentinel/
├── db_sentinel/
│   ├── __init__.py
│   ├── config.py          # DB connection & retention settings
│   ├── backup.py          # pg_dump / mysqldump with retention cleanup
│   ├── restore_verify.py  # Restore to temp DB + integrity check
│   ├── user_audit.py      # User, role, and permission enumeration
│   ├── health_report.py   # Table bloat, index gaps, vacuum stats
│   ├── alerting.py        # Webhook delivery (Slack / Teams / generic)
│   └── audit_log.py       # Structured logging to PostgreSQL audit table
├── sql/
│   ├── create_audit_log.sql
│   └── health_check_queries.sql
├── tests/
│   ├── test_backup.py
│   ├── test_user_audit.py
│   └── test_health_report.py
├── config.example.yaml
├── requirements.txt
├── Dockerfile
└── README.md
```

---

## Quick Start

```bash
# 1. Clone and install
git clone https://github.com/aditi-reddy/db-sentinel.git
cd db-sentinel
pip install -r requirements.txt

# 2. Configure
cp config.example.yaml config.yaml
# Edit config.yaml with your DB credentials and webhook URL

# 3. Run a full audit
python -m db_sentinel.user_audit --config config.yaml

# 4. Run a backup with verification
python -m db_sentinel.backup --config config.yaml --verify

# 5. Generate health report
python -m db_sentinel.health_report --config config.yaml --output report.html
```

---

## Configuration

```yaml
# config.example.yaml
databases:
  - name: prod_postgres
    type: postgresql
    host: localhost
    port: 5432
    dbname: mydb
    user: db_sentinel_ro    # read-only for audits
    password: "${DB_PASSWORD}"

  - name: prod_mysql
    type: mysql
    host: localhost
    port: 3306
    dbname: appdb
    user: db_sentinel_ro
    password: "${MYSQL_PASSWORD}"

backup:
  output_dir: /var/backups/db-sentinel
  retention_days: 14
  compression: gzip
  verify_restore: true
  temp_db_prefix: sentinel_verify_

alerting:
  webhook_url: "${SLACK_WEBHOOK_URL}"
  on_failure: true
  on_success: false          # set true for daily digest

audit_log:
  enabled: true
  table: public.db_sentinel_audit_log
```

---

## Audit Log Schema

Every backup, restore verification, and audit run is recorded:

```sql
CREATE TABLE public.db_sentinel_audit_log (
    id          SERIAL PRIMARY KEY,
    run_at      TIMESTAMPTZ DEFAULT NOW(),
    operation   VARCHAR(50),   -- 'backup', 'restore_verify', 'user_audit', 'health_report'
    db_name     VARCHAR(100),
    status      VARCHAR(20),   -- 'success', 'failure', 'warning'
    duration_s  NUMERIC(10,2),
    details     JSONB,
    error_msg   TEXT
);
```

---

## Sample Output — User Audit

```
DB-Sentinel User & Permission Audit
Database: prod_postgres  |  Run: 2026-07-08 06:00:01 UTC
══════════════════════════════════════════════════════════

USERS (8 total)
  app_user        LOGIN  NOSUPERUSER  NOCREATEDB    Active
  reporting_ro    LOGIN  NOSUPERUSER  NOCREATEDB    Active
  etl_writer      LOGIN  NOSUPERUSER  NOCREATEDB    Active
  old_consultant  LOGIN  NOSUPERUSER  NOCREATEDB    ⚠️  Last login: 94 days ago

SUPERUSER ACCOUNTS (1)
  postgres        ⚠️  Superuser with login — verify this is expected

OBJECT GRANTS — reporting_ro
  SCHEMA public           USAGE
  TABLE public.orders     SELECT
  TABLE public.customers  SELECT
  TABLE public.products   SELECT

ISSUES FOUND: 2
  [WARN] old_consultant has not logged in for 94 days — consider revoking
  [WARN] postgres superuser has direct login enabled
```

---

## Sample Output — Table Health Report

```
DB-Sentinel Table Health Report
Database: prod_postgres  |  Run: 2026-07-08 06:01:14 UTC
══════════════════════════════════════════════════════════

TABLE BLOAT (top 5)
  orders           bloat_ratio: 34%   live_rows: 4,821,003   dead_rows: 2,449,891  ⚠️  VACUUM needed
  sessions         bloat_ratio: 61%   live_rows:   142,000   dead_rows:   216,000  🔴 URGENT

MISSING INDEXES (foreign keys without index)
  order_items.product_id  →  products.id     ⚠️  Sequential scan on 4.8M rows
  sessions.user_id        →  users.id        ⚠️  Sequential scan on 142K rows

LAST VACUUM / ANALYZE
  orders     last_vacuum: 2026-07-01  last_analyze: 2026-07-01  ✅
  sessions   last_vacuum: 2026-04-12  last_analyze: 2026-04-12  🔴  87 days ago

RECOMMENDATIONS
  1. Run VACUUM ANALYZE on `sessions` immediately
  2. Add index: CREATE INDEX CONCURRENTLY ON order_items(product_id);
  3. Schedule autovacuum tuning for high-churn tables
```

---

## Running with Docker

```bash
docker build -t db-sentinel .
docker run --env-file .env \
  -v /var/backups:/var/backups \
  db-sentinel python -m db_sentinel.backup --config config.yaml --verify
```

---

## Running Tests

```bash
pytest tests/ -v
```

Tests use a local PostgreSQL instance (via Docker Compose) — no mocking of DB calls.

---

## Roadmap

- [ ] Oracle (cx_Oracle) support
- [ ] AWS RDS / Aurora integration via boto3
- [ ] Slack block kit formatting for richer alerts
- [ ] HTML email digest mode
- [ ] Grafana-compatible metrics endpoint

---

## Tech Stack

- Python 3.11+, psycopg2, mysql-connector-python
- PostgreSQL 14+, MySQL 8+
- Docker, pytest
- YAML config, JSONB audit log

---

*Built by Aditi Malla — Database Support Administrator*
*[LinkedIn](https://linkedin.com/in/aditi-reddy-malla-275a70222)*
