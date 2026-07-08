"""
backup.py — Automated database backups with retention and optional restore verification.

Supports:
  - PostgreSQL via pg_dump
  - MySQL via mysqldump
  - gzip compression
  - Configurable retention policy (cleans up old files)
  - Calls restore_verify.py when verify=True
"""
import gzip
import logging
import os
import shutil
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from .config import DatabaseConfig, BackupConfig
from .audit_log import AuditLogger

logger = logging.getLogger(__name__)


class BackupManager:
    def __init__(self, db: DatabaseConfig, backup_cfg: BackupConfig, audit: AuditLogger):
        self.db = db
        self.cfg = backup_cfg
        self.audit = audit

    def run(self, verify: bool = False) -> str:
        """
        Create a compressed backup of the database.
        Returns the path to the backup file.
        """
        start = time.time()
        timestamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
        filename = f"{self.db.name}_{timestamp}.sql.gz"
        output_dir = Path(self.cfg.output_dir) / self.db.name
        output_dir.mkdir(parents=True, exist_ok=True)
        backup_path = output_dir / filename

        logger.info(f"[{self.db.name}] Starting backup → {backup_path}")

        try:
            if self.db.db_type == "postgresql":
                self._pg_dump(backup_path)
            elif self.db.db_type == "mysql":
                self._mysql_dump(backup_path)
            else:
                raise ValueError(f"Unsupported db_type: {self.db.db_type}")

            size_mb = backup_path.stat().st_size / (1024 * 1024)
            duration = round(time.time() - start, 2)
            logger.info(f"[{self.db.name}] Backup complete: {size_mb:.1f} MB in {duration}s")

            self.audit.log(
                operation="backup",
                db_name=self.db.name,
                status="success",
                duration_s=duration,
                details={"path": str(backup_path), "size_mb": round(size_mb, 2)},
            )

            self._apply_retention()

            if verify or self.cfg.verify_restore:
                from .restore_verify import RestoreVerifier
                verifier = RestoreVerifier(self.db, self.cfg, self.audit)
                verifier.verify(str(backup_path))

            return str(backup_path)

        except Exception as e:
            duration = round(time.time() - start, 2)
            logger.error(f"[{self.db.name}] Backup failed: {e}")
            self.audit.log(
                operation="backup",
                db_name=self.db.name,
                status="failure",
                duration_s=duration,
                details={},
                error_msg=str(e),
            )
            raise

    def _pg_dump(self, output_path: Path):
        """Run pg_dump and compress output on the fly."""
        env = {**os.environ, "PGPASSWORD": self.db.password}
        cmd = [
            "pg_dump",
            "-h", self.db.host,
            "-p", str(self.db.port),
            "-U", self.db.user,
            "-d", self.db.dbname,
            "--no-password",
            "--format=plain",
            "--encoding=UTF8",
        ]
        with gzip.open(output_path, "wb") as gz_out:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env
            )
            stdout, stderr = proc.communicate()
            if proc.returncode != 0:
                raise RuntimeError(f"pg_dump failed: {stderr.decode()}")
            gz_out.write(stdout)

    def _mysql_dump(self, output_path: Path):
        """Run mysqldump and compress output."""
        cmd = [
            "mysqldump",
            f"--host={self.db.host}",
            f"--port={self.db.port}",
            f"--user={self.db.user}",
            f"--password={self.db.password}",
            "--single-transaction",
            "--routines",
            "--triggers",
            self.db.dbname,
        ]
        with gzip.open(output_path, "wb") as gz_out:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
            stdout, stderr = proc.communicate()
            if proc.returncode != 0:
                raise RuntimeError(f"mysqldump failed: {stderr.decode()}")
            gz_out.write(stdout)

    def _apply_retention(self):
        """Delete backup files older than retention_days."""
        cutoff = datetime.utcnow() - timedelta(days=self.cfg.retention_days)
        backup_dir = Path(self.cfg.output_dir) / self.db.name
        removed = 0
        for f in backup_dir.glob("*.sql.gz"):
            mtime = datetime.utcfromtimestamp(f.stat().st_mtime)
            if mtime < cutoff:
                f.unlink()
                removed += 1
                logger.info(f"[{self.db.name}] Retention: removed {f.name}")
        if removed:
            logger.info(f"[{self.db.name}] Removed {removed} old backup(s) beyond {self.cfg.retention_days}-day retention")


def list_backups(db_name: str, output_dir: str) -> list:
    """Return sorted list of backup files for a database."""
    backup_dir = Path(output_dir) / db_name
    if not backup_dir.exists():
        return []
    files = sorted(backup_dir.glob("*.sql.gz"), key=lambda f: f.stat().st_mtime, reverse=True)
    return [
        {
            "path": str(f),
            "name": f.name,
            "size_mb": round(f.stat().st_size / (1024 * 1024), 2),
            "created": datetime.utcfromtimestamp(f.stat().st_mtime).isoformat() + "Z",
        }
        for f in files
    ]


if __name__ == "__main__":
    import argparse
    from .config import load_config
    from .audit_log import AuditLogger

    parser = argparse.ArgumentParser(description="DB-Sentinel Backup")
    parser.add_argument("--config", required=True, help="Path to config.yaml")
    parser.add_argument("--db", help="Run backup for specific DB name only")
    parser.add_argument("--verify", action="store_true", help="Verify backup with restore test")
    args = parser.parse_args()

    cfg = load_config(args.config)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    for db in cfg.databases:
        if args.db and db.name != args.db:
            continue
        audit = AuditLogger(db, cfg.audit_log)
        mgr = BackupManager(db, cfg.backup, audit)
        mgr.run(verify=args.verify)
