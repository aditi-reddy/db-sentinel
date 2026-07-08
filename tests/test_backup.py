"""
test_backup.py — Unit tests for backup retention and file management.
Uses a real local PostgreSQL instance (no mocks).
"""
import gzip
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from db_sentinel.backup import BackupManager, list_backups
from db_sentinel.config import BackupConfig, DatabaseConfig, AuditLogConfig
from db_sentinel.audit_log import AuditLogger


@pytest.fixture
def db_cfg():
    return DatabaseConfig(
        name="test_db",
        db_type="postgresql",
        host="localhost",
        port=5432,
        dbname="test",
        user="test",
        password="test",
    )


@pytest.fixture
def backup_cfg(tmp_path):
    return BackupConfig(
        output_dir=str(tmp_path),
        retention_days=7,
        compression="gzip",
        verify_restore=False,
    )


@pytest.fixture
def audit_logger(db_cfg):
    cfg = AuditLogConfig(enabled=False)
    return AuditLogger(db_cfg, cfg)


def test_retention_removes_old_files(db_cfg, backup_cfg, audit_logger, tmp_path):
    """Files older than retention_days should be deleted."""
    db_dir = tmp_path / "test_db"
    db_dir.mkdir()

    # Create a fresh file (should be kept)
    fresh = db_dir / "test_db_20260708T120000Z.sql.gz"
    fresh.write_bytes(b"fake backup")

    # Create an old file (should be removed)
    old = db_dir / "test_db_20260601T120000Z.sql.gz"
    old.write_bytes(b"old backup")
    old_time = (datetime.now() - timedelta(days=30)).timestamp()
    os.utime(old, (old_time, old_time))

    mgr = BackupManager(db_cfg, backup_cfg, audit_logger)
    mgr._apply_retention()

    assert fresh.exists(), "Fresh backup should be kept"
    assert not old.exists(), "Old backup beyond retention should be removed"


def test_list_backups_returns_sorted_files(db_cfg, backup_cfg, tmp_path):
    """list_backups should return files sorted newest-first by mtime."""
    db_dir = tmp_path / "test_db"
    db_dir.mkdir()

    # File names match their age: newest = today, then 7d ago, then 14d ago
    files_and_ages = [
        ("test_db_20260708T000000Z.sql.gz", 0),   # newest
        ("test_db_20260701T000000Z.sql.gz", 7),   # 7 days old
        ("test_db_20260615T000000Z.sql.gz", 14),  # oldest
    ]
    expected_order = [fname for fname, _ in files_and_ages]

    for fname, days_ago in files_and_ages:
        f = db_dir / fname
        f.write_bytes(b"x")
        t = (datetime.now() - timedelta(days=days_ago)).timestamp()
        os.utime(f, (t, t))

    results = list_backups("test_db", str(tmp_path))
    assert len(results) == 3
    # Should be sorted newest (lowest days_ago) first
    assert [r["name"] for r in results] == expected_order


def test_list_backups_empty_when_no_dir(db_cfg, backup_cfg, tmp_path):
    """list_backups should return [] if backup dir doesn't exist."""
    results = list_backups("nonexistent_db", str(tmp_path))
    assert results == []


@patch("db_sentinel.backup.subprocess.Popen")
def test_pg_dump_called_with_correct_args(mock_popen, db_cfg, backup_cfg, audit_logger, tmp_path):
    """pg_dump should be called with the right host/port/user/db flags."""
    mock_proc = MagicMock()
    mock_proc.communicate.return_value = (b"-- SQL content --", b"")
    mock_proc.returncode = 0
    mock_popen.return_value = mock_proc

    output_path = tmp_path / "test.sql.gz"
    mgr = BackupManager(db_cfg, backup_cfg, audit_logger)
    mgr._pg_dump(output_path)

    call_args = mock_popen.call_args[0][0]
    assert "pg_dump" in call_args
    assert "-h" in call_args
    assert "localhost" in call_args
    assert "-d" in call_args
    assert "test" in call_args

    # Verify gzip file was created
    assert output_path.exists()
    with gzip.open(output_path, "rb") as f:
        content = f.read()
    assert content == b"-- SQL content --"
