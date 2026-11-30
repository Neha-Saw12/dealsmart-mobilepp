"""Postgres triggers that make ledger/audit tables append-only (UPDATE/DELETE raise)."""
from sqlalchemy import event

from app.core.db import Base

APPEND_ONLY_TABLES = ("inventory_movements", "audit_events")  # frozen: imported by migration 0002
# Later tables get their trigger in their own migration (0006 for trip_milestones); create_all installs all of them.
LATER_APPEND_ONLY_TABLES = (
    "trip_milestones", "order_status_events", "payment_events", "invoices", "invoice_items", "subscription_events", "return_events",
    "ai_analysis_logs", "support_messages", "customer_delivery_events", "pos_events", "mobile_run_events",
    "robot_mission_events", "robot_telemetry", "external_price_observations",
)

FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION forbid_mutation() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION USING MESSAGE = TG_TABLE_NAME || ' is append-only';
END;
$$ LANGUAGE plpgsql;
"""
# Tables with a retention policy: UPDATE is always refused; DELETE only inside a retention purge transaction that set
# `SET LOCAL dealsmart.retention_purge = 'on'` (scripts.purge_ai_logs). Migration 0015 installs this for ai_analysis_logs.
RETENTION_TABLES = ("ai_analysis_logs", "robot_telemetry")
RETENTION_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION forbid_mutation_except_retention() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' AND coalesce(current_setting('dealsmart.retention_purge', true), '') = 'on' THEN
    RETURN OLD;
  END IF;
  RAISE EXCEPTION USING MESSAGE = TG_TABLE_NAME || ' is append-only';
END;
$$ LANGUAGE plpgsql;
"""


def trigger_sql(table: str) -> str:
    fn = "forbid_mutation_except_retention" if table in RETENTION_TABLES else "forbid_mutation"
    return (f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION {fn}();")


@event.listens_for(Base.metadata, "after_create")
def _install(target, connection, **kw):
    if connection.dialect.name != "postgresql":
        return
    connection.exec_driver_sql(FUNCTION_SQL)
    connection.exec_driver_sql(RETENTION_FUNCTION_SQL)
    for table in (*APPEND_ONLY_TABLES, *LATER_APPEND_ONLY_TABLES):
        connection.exec_driver_sql(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
        connection.exec_driver_sql(trigger_sql(table))
