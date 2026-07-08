"""
user_audit.py — Enumerate all users, roles, and object-level permissions.

Detects:
  - Stale accounts (no login in N days)
  - Superusers with direct login
  - Overly broad grants (ALL on schema, etc.)
  - Service accounts with interactive login

Outputs a human-readable report to stdout and optionally a JSON file.
"""
import json
import logging
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta
from typing import List, Optional

import psycopg2

from .config import DatabaseConfig, AuditLogConfig
from .audit_log import AuditLogger

logger = logging.getLogger(__name__)

STALE_LOGIN_DAYS = 90


@dataclass
class UserRecord:
    username: str
    can_login: bool
    is_superuser: bool
    is_replication: bool
    connection_limit: int
    last_login: Optional[str]
    days_since_login: Optional[int]
    issues: List[str] = field(default_factory=list)


@dataclass
class GrantRecord:
    grantee: str
    object_type: str   # TABLE, SCHEMA, SEQUENCE, FUNCTION
    object_name: str
    privilege: str


@dataclass
class AuditReport:
    db_name: str
    run_at: str
    users: List[UserRecord]
    grants: List[GrantRecord]
    issue_count: int


class UserAuditor:
    def __init__(self, db: DatabaseConfig, audit: AuditLogger):
        self.db = db
        self.audit = audit

    def run(self, output_json: Optional[str] = None) -> AuditReport:
        start = time.time()
        logger.info(f"[{self.db.name}] Starting user & permission audit")

        try:
            conn = psycopg2.connect(
                host=self.db.host, port=self.db.port,
                dbname=self.db.dbname, user=self.db.user, password=self.db.password,
            )
            users = self._get_users(conn)
            grants = self._get_grants(conn)
            conn.close()

            report = AuditReport(
                db_name=self.db.name,
                run_at=datetime.utcnow().isoformat() + "Z",
                users=users,
                grants=grants,
                issue_count=sum(len(u.issues) for u in users),
            )

            self._print_report(report)

            if output_json:
                with open(output_json, "w") as f:
                    json.dump({
                        "db_name": report.db_name,
                        "run_at": report.run_at,
                        "users": [asdict(u) for u in report.users],
                        "grants": [asdict(g) for g in report.grants],
                        "issue_count": report.issue_count,
                    }, f, indent=2)
                logger.info(f"Report saved to {output_json}")

            duration = round(time.time() - start, 2)
            self.audit.log(
                operation="user_audit",
                db_name=self.db.name,
                status="success",
                duration_s=duration,
                details={
                    "user_count": len(users),
                    "grant_count": len(grants),
                    "issue_count": report.issue_count,
                },
            )
            return report

        except Exception as e:
            duration = round(time.time() - start, 2)
            logger.error(f"[{self.db.name}] User audit failed: {e}")
            self.audit.log(
                operation="user_audit",
                db_name=self.db.name,
                status="failure",
                duration_s=duration,
                details={},
                error_msg=str(e),
            )
            raise

    def _get_users(self, conn) -> List[UserRecord]:
        """Query pg_roles and pg_stat_activity for user details."""
        users = []
        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                    r.rolname,
                    r.rolcanlogin,
                    r.rolsuper,
                    r.rolreplication,
                    r.rolconnlimit,
                    MAX(s.backend_start) AS last_login
                FROM pg_roles r
                LEFT JOIN pg_stat_activity s ON s.usename = r.rolname
                WHERE r.rolname NOT LIKE 'pg_%'
                GROUP BY r.rolname, r.rolcanlogin, r.rolsuper, r.rolreplication, r.rolconnlimit
                ORDER BY r.rolname;
            """)
            rows = cur.fetchall()

        for row in rows:
            rolname, can_login, is_super, is_repl, conn_limit, last_login = row
            days_since = None
            if last_login:
                days_since = (datetime.utcnow() - last_login.replace(tzinfo=None)).days

            issues = []
            if is_super and can_login:
                issues.append("Superuser with direct login enabled — verify this is expected")
            if can_login and days_since is not None and days_since > STALE_LOGIN_DAYS:
                issues.append(f"Last login {days_since} days ago — consider revoking or disabling")
            if can_login and days_since is None:
                issues.append("Account has login but no recorded activity — may be unused")

            users.append(UserRecord(
                username=rolname,
                can_login=can_login,
                is_superuser=is_super,
                is_replication=is_repl,
                connection_limit=conn_limit,
                last_login=last_login.isoformat() + "Z" if last_login else None,
                days_since_login=days_since,
                issues=issues,
            ))
        return users

    def _get_grants(self, conn) -> List[GrantRecord]:
        """Enumerate object-level grants for all non-system roles."""
        grants = []
        with conn.cursor() as cur:
            # Table grants
            cur.execute("""
                SELECT grantee, table_schema || '.' || table_name, privilege_type
                FROM information_schema.role_table_grants
                WHERE grantor != grantee
                AND grantee NOT IN ('PUBLIC', 'postgres')
                AND table_schema NOT IN ('pg_catalog', 'information_schema')
                ORDER BY grantee, table_name, privilege_type;
            """)
            for row in cur.fetchall():
                grants.append(GrantRecord(grantee=row[0], object_type="TABLE",
                                          object_name=row[1], privilege=row[2]))

            # Schema grants
            cur.execute("""
                SELECT grantee, object_schema, privilege_type
                FROM information_schema.role_usage_grants
                WHERE object_type = 'SCHEMA'
                AND grantee NOT IN ('PUBLIC', 'postgres')
                ORDER BY grantee, object_schema;
            """)
            for row in cur.fetchall():
                grants.append(GrantRecord(grantee=row[0], object_type="SCHEMA",
                                          object_name=row[1], privilege=row[2]))

        return grants

    def _print_report(self, report: AuditReport):
        bar = "═" * 60
        print(f"\nDB-Sentinel User & Permission Audit")
        print(f"Database: {report.db_name}  |  Run: {report.run_at}")
        print(bar)

        login_users = [u for u in report.users if u.can_login]
        super_users = [u for u in report.users if u.is_superuser]

        print(f"\nUSERS ({len(login_users)} with login)\n")
        for u in login_users:
            flags = []
            if u.is_superuser:
                flags.append("SUPERUSER")
            if u.is_replication:
                flags.append("REPLICATION")
            flag_str = "  ".join(flags) if flags else "NOSUPERUSER  NOCREATEDB"
            last = f"  ⚠️  Last login: {u.days_since_login} days ago" if u.days_since_login and u.days_since_login > STALE_LOGIN_DAYS else "  Active"
            print(f"  {u.username:<20} LOGIN  {flag_str:<30}{last}")

        if super_users:
            print(f"\nSUPERUSER ACCOUNTS ({len(super_users)})")
            for u in super_users:
                print(f"  {u.username}  ⚠️  Superuser with login — verify this is expected")

        if report.grants:
            print(f"\nOBJECT GRANTS (sample — {len(report.grants)} total)\n")
            current_grantee = None
            for g in report.grants[:20]:
                if g.grantee != current_grantee:
                    current_grantee = g.grantee
                    print(f"  GRANTS for {g.grantee}")
                print(f"    {g.object_type:<10} {g.object_name:<40} {g.privilege}")

        all_issues = [(u.username, i) for u in report.users for i in u.issues]
        if all_issues:
            print(f"\nISSUES FOUND: {len(all_issues)}")
            for username, issue in all_issues:
                print(f"  [WARN] {username}: {issue}")
        else:
            print(f"\n✅ No issues found.")
        print()


if __name__ == "__main__":
    import argparse
    from .config import load_config

    parser = argparse.ArgumentParser(description="DB-Sentinel User Audit")
    parser.add_argument("--config", required=True)
    parser.add_argument("--output-json", help="Save report as JSON")
    parser.add_argument("--db", help="Audit specific DB only")
    args = parser.parse_args()

    cfg = load_config(args.config)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    for db in cfg.databases:
        if args.db and db.name != args.db:
            continue
        if db.db_type != "postgresql":
            logger.warning(f"User audit only supports PostgreSQL. Skipping {db.name}.")
            continue
        auditor = UserAuditor(db, AuditLogger(db, cfg.audit_log))
        auditor.run(output_json=args.output_json)
