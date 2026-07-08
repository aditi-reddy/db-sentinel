"""
audit_log.py — Write every DB-Sentinel operation to a structured audit log table.

Creates the table if it doesn't exist. Falls back to file logging if DB is unavailable.
"""
import json
import logging
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS {table} (
    id          SERIAL PRIMARY KEY,
    run_at      TIMESTAMPTZ DEFAULT NOW(),
    operation   VARCHAR(50)   NOT NULL,
    db_name     VARCHAR(100)  NOT NULL,
    status      VARCHAR(20)   NOT NULL,
    duration_s  NUMERIC(10,2),
    details     JSONB,
    error_msg   TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_log_run_at ON {table} (run_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_log_operation ON {table} (operation);
"""


class AuditLogger:
    def __init__(self, db, audit_cfg):
        self.db = db
        self.cfg = audit_cfg
        self._table_ensured = False

    def _get_conn(self):
        import psycopg2
        return psycopg2.connect(
            host=self.db.host, port=self.db.port,
            dbname=self.db.dbname, user=self.db.user, password=self.db.password,
        )

    def _ensure_table(self):
        if self._table_ensured or not self.cfg.enabled:
            return
        try:
            conn = self._get_conn()
            with conn.cursor() as cur:
                for stmt in CREATE_TABLE_SQL.format(table=self.cfg.table).split(";"):
                    stmt = stmt.strip()
                    if stmt:
                        cur.execute(stmt)
            conn.commit()
            conn.close()
            self._table_ensured = True
        except Exception as e:
            logger.warning(f"Could not create audit log table: {e}")

    def log(
        self,
        operation: str,
        db_name: str,
        status: str,
        duration_s: float = 0.0,
        details: Optional[dict] = None,
        error_msg: Optional[str] = None,
    ):
        """Write one audit record. Silently falls back to file log on DB error."""
        run_at = datetime.utcnow().isoformat() + "Z"
        record = {
            "run_at": run_at,
            "operation": operation,
            "db_name": db_name,
            "status": status,
            "duration_s": duration_s,
            "details": details or {},
            "error_msg": error_msg,
        }

        # Always log to file
        log_fn = logger.info if status == "success" else logger.warning
        log_fn(f"AUDIT | {operation} | {db_name} | {status} | {duration_s}s | {json.dumps(details or {})}")

        if not self.cfg.enabled:
            return

        self._ensure_table()
        try:
            conn = self._get_conn()
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    INSERT INTO {self.cfg.table}
                        (run_at, operation, db_name, status, duration_s, details, error_msg)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        run_at, operation, db_name, status, duration_s,
                        json.dumps(details or {}), error_msg,
                    ),
                )
            conn.commit()
            conn.close()
        except Exception as e:
            logger.warning(f"Could not write to audit log table: {e}")

    def get_recent(self, limit: int = 50) -> list:
        """Return recent audit log entries as dicts."""
        try:
            conn = self._get_conn()
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT run_at, operation, db_name, status, duration_s, details, error_msg
                    FROM {self.cfg.table}
                    ORDER BY run_at DESC
                    LIMIT %s;
                    """,
                    (limit,),
                )
                rows = cur.fetchall()
            conn.close()
            return [
                {
                    "run_at": row[0].isoformat() + "Z" if row[0] else None,
                    "operation": row[1],
                    "db_name": row[2],
                    "status": row[3],
                    "duration_s": float(row[4]) if row[4] else None,
                    "details": row[5],
                    "error_msg": row[6],
                }
                for row in rows
            ]
        except Exception as e:
            logger.warning(f"Could not read audit log: {e}")
            return []
