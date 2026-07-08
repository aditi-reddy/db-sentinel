"""
config.py — Load and validate DB-Sentinel configuration from YAML.
"""
import os
import re
import yaml
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class DatabaseConfig:
    name: str
    db_type: str       # 'postgresql' or 'mysql'
    host: str
    port: int
    dbname: str
    user: str
    password: str

    @property
    def dsn(self) -> str:
        if self.db_type == "postgresql":
            return f"host={self.host} port={self.port} dbname={self.dbname} user={self.user} password={self.password}"
        elif self.db_type == "mysql":
            return f"{self.user}:{self.password}@{self.host}:{self.port}/{self.dbname}"
        raise ValueError(f"Unsupported db_type: {self.db_type}")


@dataclass
class BackupConfig:
    output_dir: str = "/var/backups/db-sentinel"
    retention_days: int = 14
    compression: str = "gzip"
    verify_restore: bool = True
    temp_db_prefix: str = "sentinel_verify_"


@dataclass
class AlertingConfig:
    webhook_url: Optional[str] = None
    on_failure: bool = True
    on_success: bool = False


@dataclass
class AuditLogConfig:
    enabled: bool = True
    table: str = "public.db_sentinel_audit_log"


@dataclass
class SentinelConfig:
    databases: List[DatabaseConfig] = field(default_factory=list)
    backup: BackupConfig = field(default_factory=BackupConfig)
    alerting: AlertingConfig = field(default_factory=AlertingConfig)
    audit_log: AuditLogConfig = field(default_factory=AuditLogConfig)


def _resolve_env(value: str) -> str:
    """Replace ${VAR_NAME} placeholders with environment variable values."""
    pattern = re.compile(r"\$\{([^}]+)\}")
    def replacer(match):
        var = match.group(1)
        val = os.environ.get(var)
        if val is None:
            raise EnvironmentError(f"Required environment variable '{var}' is not set.")
        return val
    return pattern.sub(replacer, str(value))


def load_config(path: str) -> SentinelConfig:
    """Load config.yaml and return a SentinelConfig object."""
    with open(path, "r") as f:
        raw = yaml.safe_load(f)

    databases = []
    for db in raw.get("databases", []):
        databases.append(DatabaseConfig(
            name=db["name"],
            db_type=db["type"],
            host=db["host"],
            port=int(db.get("port", 5432 if db["type"] == "postgresql" else 3306)),
            dbname=db["dbname"],
            user=db["user"],
            password=_resolve_env(db["password"]),
        ))

    backup_raw = raw.get("backup", {})
    backup = BackupConfig(
        output_dir=backup_raw.get("output_dir", "/var/backups/db-sentinel"),
        retention_days=int(backup_raw.get("retention_days", 14)),
        compression=backup_raw.get("compression", "gzip"),
        verify_restore=bool(backup_raw.get("verify_restore", True)),
        temp_db_prefix=backup_raw.get("temp_db_prefix", "sentinel_verify_"),
    )

    alert_raw = raw.get("alerting", {})
    webhook_url = alert_raw.get("webhook_url")
    if webhook_url:
        webhook_url = _resolve_env(webhook_url)
    alerting = AlertingConfig(
        webhook_url=webhook_url,
        on_failure=bool(alert_raw.get("on_failure", True)),
        on_success=bool(alert_raw.get("on_success", False)),
    )

    log_raw = raw.get("audit_log", {})
    audit_log = AuditLogConfig(
        enabled=bool(log_raw.get("enabled", True)),
        table=log_raw.get("table", "public.db_sentinel_audit_log"),
    )

    return SentinelConfig(
        databases=databases,
        backup=backup,
        alerting=alerting,
        audit_log=audit_log,
    )
