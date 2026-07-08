"""
health_report.py — Table health analysis for PostgreSQL.

Reports on:
  - Table bloat (dead tuples / live tuples ratio)
  - Missing indexes on foreign keys
  - Tables not vacuumed / analyzed recently
  - Largest tables by size
  - Unused indexes (high size, zero scans)
"""
import json
import logging
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import List, Optional

import psycopg2

from .config import DatabaseConfig
from .audit_log import AuditLogger

logger = logging.getLogger(__name__)

BLOAT_WARN_PCT = 20      # warn if dead tuples > 20% of total
BLOAT_CRITICAL_PCT = 50  # critical if dead tuples > 50%
STALE_VACUUM_DAYS = 30   # warn if not vacuumed in N days


@dataclass
class TableBloat:
    table_name: str
    live_rows: int
    dead_rows: int
    bloat_ratio_pct: float
    severity: str   # 'ok', 'warn', 'critical'


@dataclass
class MissingIndex:
    table_name: str
    column_name: str
    referenced_table: str
    referenced_column: str
    estimated_rows: int


@dataclass
class VacuumStatus:
    table_name: str
    last_vacuum: Optional[str]
    last_analyze: Optional[str]
    days_since_vacuum: Optional[int]
    days_since_analyze: Optional[int]
    severity: str   # 'ok', 'warn', 'critical'


@dataclass
class UnusedIndex:
    index_name: str
    table_name: str
    index_size_mb: float
    scans: int


@dataclass
class HealthReport:
    db_name: str
    run_at: str
    bloat: List[TableBloat]
    missing_indexes: List[MissingIndex]
    vacuum_status: List[VacuumStatus]
    unused_indexes: List[UnusedIndex]
    recommendations: List[str]


class HealthReporter:
    def __init__(self, db: DatabaseConfig, audit: AuditLogger):
        self.db = db
        self.audit = audit

    def run(self, output_json: Optional[str] = None) -> HealthReport:
        start = time.time()
        logger.info(f"[{self.db.name}] Starting table health report")

        try:
            conn = psycopg2.connect(
                host=self.db.host, port=self.db.port,
                dbname=self.db.dbname, user=self.db.user, password=self.db.password,
            )

            bloat = self._check_bloat(conn)
            missing_idx = self._check_missing_fk_indexes(conn)
            vacuum = self._check_vacuum_status(conn)
            unused_idx = self._check_unused_indexes(conn)
            conn.close()

            recommendations = self._build_recommendations(bloat, missing_idx, vacuum, unused_idx)

            report = HealthReport(
                db_name=self.db.name,
                run_at=datetime.utcnow().isoformat() + "Z",
                bloat=bloat,
                missing_indexes=missing_idx,
                vacuum_status=vacuum,
                unused_indexes=unused_idx,
                recommendations=recommendations,
            )

            self._print_report(report)

            if output_json:
                with open(output_json, "w") as f:
                    json.dump({
                        "db_name": report.db_name,
                        "run_at": report.run_at,
                        "bloat": [asdict(b) for b in report.bloat],
                        "missing_indexes": [asdict(m) for m in report.missing_indexes],
                        "vacuum_status": [asdict(v) for v in report.vacuum_status],
                        "unused_indexes": [asdict(u) for u in report.unused_indexes],
                        "recommendations": report.recommendations,
                    }, f, indent=2)

            duration = round(time.time() - start, 2)
            self.audit.log(
                operation="health_report",
                db_name=self.db.name,
                status="success",
                duration_s=duration,
                details={
                    "bloat_issues": sum(1 for b in bloat if b.severity != "ok"),
                    "missing_indexes": len(missing_idx),
                    "stale_vacuums": sum(1 for v in vacuum if v.severity != "ok"),
                    "unused_indexes": len(unused_idx),
                },
            )
            return report

        except Exception as e:
            duration = round(time.time() - start, 2)
            self.audit.log(
                operation="health_report",
                db_name=self.db.name,
                status="failure",
                duration_s=duration,
                details={},
                error_msg=str(e),
            )
            raise

    def _check_bloat(self, conn) -> List[TableBloat]:
        results = []
        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                    relname AS table_name,
                    n_live_tup AS live_rows,
                    n_dead_tup AS dead_rows,
                    CASE WHEN (n_live_tup + n_dead_tup) > 0
                         THEN ROUND(100.0 * n_dead_tup / (n_live_tup + n_dead_tup), 1)
                         ELSE 0 END AS bloat_pct
                FROM pg_stat_user_tables
                WHERE n_live_tup + n_dead_tup > 1000
                ORDER BY bloat_pct DESC, n_dead_tup DESC
                LIMIT 20;
            """)
            for row in cur.fetchall():
                tbl, live, dead, pct = row
                if pct >= BLOAT_CRITICAL_PCT:
                    severity = "critical"
                elif pct >= BLOAT_WARN_PCT:
                    severity = "warn"
                else:
                    severity = "ok"
                results.append(TableBloat(
                    table_name=tbl, live_rows=live, dead_rows=dead,
                    bloat_ratio_pct=float(pct), severity=severity,
                ))
        return results

    def _check_missing_fk_indexes(self, conn) -> List[MissingIndex]:
        """Find FK columns that lack a supporting index (common performance trap)."""
        results = []
        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                    tc.table_name,
                    kcu.column_name,
                    ccu.table_name AS foreign_table,
                    ccu.column_name AS foreign_column,
                    (SELECT reltuples::BIGINT FROM pg_class WHERE relname = tc.table_name) AS row_est
                FROM information_schema.table_constraints AS tc
                JOIN information_schema.key_column_usage AS kcu
                    ON tc.constraint_name = kcu.constraint_name
                    AND tc.table_schema = kcu.table_schema
                JOIN information_schema.constraint_column_usage AS ccu
                    ON ccu.constraint_name = tc.constraint_name
                WHERE tc.constraint_type = 'FOREIGN KEY'
                AND NOT EXISTS (
                    SELECT 1 FROM pg_index pi
                    JOIN pg_class pc ON pc.oid = pi.indrelid
                    JOIN pg_attribute pa ON pa.attrelid = pc.oid AND pa.attnum = ANY(pi.indkey)
                    WHERE pc.relname = tc.table_name AND pa.attname = kcu.column_name
                )
                ORDER BY row_est DESC NULLS LAST;
            """)
            for row in cur.fetchall():
                tbl, col, ref_tbl, ref_col, est = row
                results.append(MissingIndex(
                    table_name=tbl, column_name=col,
                    referenced_table=ref_tbl, referenced_column=ref_col,
                    estimated_rows=int(est) if est else 0,
                ))
        return results

    def _check_vacuum_status(self, conn) -> List[VacuumStatus]:
        results = []
        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                    relname,
                    last_vacuum,
                    last_analyze,
                    CASE WHEN last_vacuum IS NOT NULL
                         THEN EXTRACT(DAY FROM NOW() - last_vacuum)::INT
                         ELSE NULL END AS days_since_vacuum,
                    CASE WHEN last_analyze IS NOT NULL
                         THEN EXTRACT(DAY FROM NOW() - last_analyze)::INT
                         ELSE NULL END AS days_since_analyze
                FROM pg_stat_user_tables
                ORDER BY days_since_vacuum DESC NULLS FIRST;
            """)
            for row in cur.fetchall():
                tbl, lv, la, dv, da = row
                if dv is None or dv > STALE_VACUUM_DAYS * 2:
                    severity = "critical"
                elif dv > STALE_VACUUM_DAYS:
                    severity = "warn"
                else:
                    severity = "ok"
                results.append(VacuumStatus(
                    table_name=tbl,
                    last_vacuum=lv.isoformat() if lv else None,
                    last_analyze=la.isoformat() if la else None,
                    days_since_vacuum=dv,
                    days_since_analyze=da,
                    severity=severity,
                ))
        return results

    def _check_unused_indexes(self, conn) -> List[UnusedIndex]:
        """Indexes that occupy space but haven't been used in scans."""
        results = []
        with conn.cursor() as cur:
            cur.execute("""
                SELECT
                    indexrelname AS index_name,
                    relname AS table_name,
                    ROUND(pg_relation_size(indexrelid) / 1024.0 / 1024.0, 2) AS size_mb,
                    idx_scan AS scans
                FROM pg_stat_user_indexes
                JOIN pg_index USING (indexrelid)
                WHERE idx_scan = 0
                AND NOT indisprimary
                AND NOT indisunique
                AND pg_relation_size(indexrelid) > 1024 * 1024   -- > 1 MB
                ORDER BY size_mb DESC;
            """)
            for row in cur.fetchall():
                idx, tbl, size, scans = row
                results.append(UnusedIndex(
                    index_name=idx, table_name=tbl,
                    index_size_mb=float(size), scans=scans,
                ))
        return results

    def _build_recommendations(self, bloat, missing_idx, vacuum, unused_idx) -> List[str]:
        recs = []
        critical_bloat = [b for b in bloat if b.severity == "critical"]
        if critical_bloat:
            recs.append(f"URGENT: Run VACUUM ANALYZE on: {', '.join(b.table_name for b in critical_bloat)}")
        if missing_idx:
            for m in missing_idx[:3]:
                recs.append(
                    f"Add index: CREATE INDEX CONCURRENTLY ON {m.table_name}({m.column_name}); "
                    f"(FK to {m.referenced_table}.{m.referenced_column}, ~{m.estimated_rows:,} rows)"
                )
        stale = [v for v in vacuum if v.severity == "critical"]
        if stale:
            recs.append(f"Schedule autovacuum review — {len(stale)} table(s) not vacuumed in {STALE_VACUUM_DAYS*2}+ days")
        wasted_mb = sum(u.index_size_mb for u in unused_idx)
        if wasted_mb > 10:
            recs.append(f"Consider dropping {len(unused_idx)} unused indexes to reclaim {wasted_mb:.0f} MB")
        return recs

    def _print_report(self, r: HealthReport):
        bar = "═" * 60
        icon = {"ok": "✅", "warn": "⚠️ ", "critical": "🔴"}
        print(f"\nDB-Sentinel Table Health Report")
        print(f"Database: {r.db_name}  |  Run: {r.run_at}")
        print(bar)

        print(f"\nTABLE BLOAT (top {len(r.bloat)})")
        for b in r.bloat:
            if b.severity != "ok":
                print(f"  {icon[b.severity]} {b.table_name:<30} bloat: {b.bloat_ratio_pct}%  "
                      f"live: {b.live_rows:,}  dead: {b.dead_rows:,}")

        if r.missing_indexes:
            print(f"\nMISSING FK INDEXES ({len(r.missing_indexes)})")
            for m in r.missing_indexes:
                print(f"  ⚠️  {m.table_name}.{m.column_name}  →  {m.referenced_table}.{m.referenced_column}"
                      f"  (~{m.estimated_rows:,} rows)")

        print(f"\nVACUUM STATUS")
        for v in r.vacuum_status:
            if v.severity != "ok":
                print(f"  {icon[v.severity]} {v.table_name:<30} "
                      f"last_vacuum: {v.days_since_vacuum or 'never'} days ago")

        if r.unused_indexes:
            print(f"\nUNUSED INDEXES ({len(r.unused_indexes)} | "
                  f"{sum(u.index_size_mb for u in r.unused_indexes):.1f} MB wasted)")
            for u in r.unused_indexes:
                print(f"  {u.index_name:<40} {u.index_size_mb} MB  0 scans")

        print(f"\nRECOMMENDATIONS")
        for i, rec in enumerate(r.recommendations, 1):
            print(f"  {i}. {rec}")
        print()


if __name__ == "__main__":
    import argparse
    from .config import load_config

    parser = argparse.ArgumentParser(description="DB-Sentinel Health Report")
    parser.add_argument("--config", required=True)
    parser.add_argument("--output-json", help="Save report as JSON")
    parser.add_argument("--db", help="Run for specific DB only")
    args = parser.parse_args()

    cfg = load_config(args.config)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    for db in cfg.databases:
        if args.db and db.name != args.db:
            continue
        if db.db_type != "postgresql":
            logger.warning(f"Health report only supports PostgreSQL. Skipping {db.name}.")
            continue
        reporter = HealthReporter(db, AuditLogger(db, cfg.audit_log))
        reporter.run(output_json=args.output_json)
