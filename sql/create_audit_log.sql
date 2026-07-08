-- DB-Sentinel Audit Log Schema
-- Run this once to set up the audit log table manually.
-- (db_sentinel also creates this automatically on first run.)

CREATE TABLE IF NOT EXISTS public.db_sentinel_audit_log (
    id          SERIAL PRIMARY KEY,
    run_at      TIMESTAMPTZ DEFAULT NOW(),
    operation   VARCHAR(50)   NOT NULL,   -- 'backup', 'restore_verify', 'user_audit', 'health_report'
    db_name     VARCHAR(100)  NOT NULL,
    status      VARCHAR(20)   NOT NULL,   -- 'success', 'failure', 'warning'
    duration_s  NUMERIC(10,2),
    details     JSONB,
    error_msg   TEXT
);

CREATE INDEX IF NOT EXISTS idx_db_sentinel_audit_run_at
    ON public.db_sentinel_audit_log (run_at DESC);

CREATE INDEX IF NOT EXISTS idx_db_sentinel_audit_operation
    ON public.db_sentinel_audit_log (operation);

CREATE INDEX IF NOT EXISTS idx_db_sentinel_audit_status
    ON public.db_sentinel_audit_log (status);

-- View: recent failures only
CREATE OR REPLACE VIEW public.db_sentinel_failures AS
SELECT run_at, operation, db_name, duration_s, error_msg, details
FROM public.db_sentinel_audit_log
WHERE status = 'failure'
ORDER BY run_at DESC;

COMMENT ON TABLE public.db_sentinel_audit_log IS
    'Structured audit log for all DB-Sentinel operations (backups, audits, health checks).';
