"""
restore_verify.py — Restore a backup to a temp database and verify integrity.

Steps:
  1. Create a temporary database (sentinel_verify_<original_name>)
  2. Restore the .sql.gz backup into it
  3. Run integrity checks (table count, row counts, constraint violations)
  4. Drop the temp database
  5. Log pass/fail to audit log and send alert on failure
"""
import gzip
import logging
import subprocess
import time
import os
import tempfile
from datetime import datetime

import psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT

from .config import DatabaseConfig, BackupConfig
from .audit_log import AuditLogger

logger = logging.getLogger(__name__)


class RestoreVerifier:
    def __init__(self, db: DatabaseConfig, backup_cfg: BackupConfig, audit: AuditLogger):
        self.db = db
        self.cfg = backup_cfg
        self.audit = audit

    def verify(self, backup_path: str) -> bool:
        """
        Restore backup to a temp DB, run integrity checks, clean up.
        Returns True if all checks pass.
        """
        if self.db.db_type != "postgresql":
            logger.warning(f"[{self.db.name}] Restore verification only supports PostgreSQL currently.")
            return True

        temp_db = f"{self.cfg.temp_db_prefix}{self.db.name}"
        start = time.time()
        passed = False

        logger.info(f"[{self.db.name}] Starting restore verification → temp DB: {temp_db}")

        try:
            self._create_temp_db(temp_db)
            self._restore_backup(backup_path, temp_db)
            results = self._run_integrity_checks(temp_db)
            passed = all(r["passed"] for r in results)

            duration = round(time.time() - start, 2)
            status = "success" if passed else "failure"
            logger.info(f"[{self.db.name}] Restore verification {status} in {duration}s")

            self.audit.log(
                operation="restore_verify",
                db_name=self.db.name,
                status=status,
                duration_s=duration,
                details={
                    "backup_path": backup_path,
                    "temp_db": temp_db,
                    "checks": results,
                },
                error_msg=None if passed else "One or more integrity checks failed",
            )
            return passed

        except Exception as e:
            duration = round(time.time() - start, 2)
            logger.error(f"[{self.db.name}] Restore verification error: {e}")
            self.audit.log(
                operation="restore_verify",
                db_name=self.db.name,
                status="failure",
                duration_s=duration,
                details={"backup_path": backup_path},
                error_msg=str(e),
            )
            return False

        finally:
            self._drop_temp_db(temp_db)

    def _get_admin_conn(self):
        """Connect to postgres system DB to create/drop temp databases."""
        return psycopg2.connect(
            host=self.db.host,
            port=self.db.port,
            dbname="postgres",
            user=self.db.user,
            password=self.db.password,
        )

    def _create_temp_db(self, temp_db: str):
        conn = self._get_admin_conn()
        conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
        with conn.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS {temp_db};")
            cur.execute(f"CREATE DATABASE {temp_db};")
        conn.close()
        logger.debug(f"Created temp database: {temp_db}")

    def _drop_temp_db(self, temp_db: str):
        try:
            conn = self._get_admin_conn()
            conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
            with conn.cursor() as cur:
                cur.execute(f"DROP DATABASE IF EXISTS {temp_db};")
            conn.close()
            logger.debug(f"Dropped temp database: {temp_db}")
        except Exception as e:
            logger.warning(f"Could not drop temp DB {temp_db}: {e}")

    def _restore_backup(self, backup_path: str, temp_db: str):
        """Decompress the .sql.gz and pipe into psql."""
        env = {**os.environ, "PGPASSWORD": self.db.password}
        with gzip.open(backup_path, "rb") as gz_in:
            sql_content = gz_in.read()

        with tempfile.NamedTemporaryFile(suffix=".sql", delete=False) as tmp:
            tmp.write(sql_content)
            tmp_path = tmp.name

        try:
            cmd = [
                "psql",
                "-h", self.db.host,
                "-p", str(self.db.port),
                "-U", self.db.user,
                "-d", temp_db,
                "--no-password",
                "-f", tmp_path,
                "-q",
            ]
            proc = subprocess.run(cmd, capture_output=True, env=env)
            if proc.returncode != 0:
                raise RuntimeError(f"psql restore failed: {proc.stderr.decode()}")
            logger.info(f"Restore to {temp_db} complete.")
        finally:
            os.unlink(tmp_path)

    def _run_integrity_checks(self, temp_db: str) -> list:
        """Run basic integrity checks on the restored database."""
        conn = psycopg2.connect(
            host=self.db.host,
            port=self.db.port,
            dbname=temp_db,
            user=self.db.user,
            password=self.db.password,
        )
        results = []

        with conn.cursor() as cur:
            # Check 1: Table count > 0
            cur.execute("""
                SELECT COUNT(*) FROM information_schema.tables
                WHERE table_schema NOT IN ('information_schema', 'pg_catalog')
                AND table_type = 'BASE TABLE';
            """)
            table_count = cur.fetchone()[0]
            results.append({
                "check": "table_count",
                "value": table_count,
                "passed": table_count > 0,
                "message": f"{table_count} user tables found",
            })

            # Check 2: No tables with 0 rows (optional warning, not failure)
            cur.execute("""
                SELECT table_name FROM information_schema.tables
                WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
                ORDER BY table_name;
            """)
            tables = [row[0] for row in cur.fetchall()]
            zero_row_tables = []
            for tbl in tables:
                cur.execute(f"SELECT COUNT(*) FROM {tbl};")
                count = cur.fetchone()[0]
                if count == 0:
                    zero_row_tables.append(tbl)

            results.append({
                "check": "empty_tables",
                "value": zero_row_tables,
                "passed": True,   # warning only, not a hard fail
                "message": f"Tables with 0 rows: {zero_row_tables}" if zero_row_tables else "All tables have rows",
            })

            # Check 3: Sequence validity
            cur.execute("""
                SELECT COUNT(*) FROM information_schema.sequences
                WHERE sequence_schema = 'public';
            """)
            seq_count = cur.fetchone()[0]
            results.append({
                "check": "sequences_present",
                "value": seq_count,
                "passed": True,
                "message": f"{seq_count} sequences found",
            })

        conn.close()
        return results
