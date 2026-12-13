import logging
import re
from typing import List

from config import config

logger = logging.getLogger(__name__)

# Only ordinary client sessions in OUR database that have exceeded the
# threshold. Excludes background workers (autovacuum, replication, WAL sender,
# etc. — backend_type requires PostgreSQL 10+), other databases, and this
# monitoring connection itself.
_SLOW_QUERY_SQL = """
    SELECT pid, now() - query_start AS duration, query, state
    FROM pg_stat_activity
    WHERE state <> 'idle'
      AND backend_type = 'client backend'
      AND datname = current_database()
      AND pid <> pg_backend_pid()
      AND query_start IS NOT NULL
      AND now() - query_start > make_interval(secs => %s)
    ORDER BY duration DESC
"""


def get_slow_queries() -> List[dict]:
    """Return currently running slow queries."""
    if config.simulation_mode:
        from monitors.database import DatabaseMonitor

        return DatabaseMonitor().get_slow_queries()

    try:
        import psycopg2

        conn = psycopg2.connect(config.db_url)
        try:
            with conn.cursor() as cur:
                cur.execute(_SLOW_QUERY_SQL, (config.slow_query_threshold_ms / 1000.0,))
                rows = cur.fetchall()
        finally:
            conn.close()
        return [
            {
                "pid": r[0],
                "duration_ms": r[1].total_seconds() * 1000,
                "query": r[2],
                "state": r[3],
            }
            for r in rows
        ]
    except Exception as e:
        logger.error("get_slow_queries failed: %s", e)
        return []


def kill_slow_queries() -> str:
    """Terminate client queries exceeding the slow query threshold."""
    queries = get_slow_queries()
    if not queries:
        return "No slow queries found to kill."

    if config.simulation_mode:
        pids = [q["pid"] for q in queries]
        logger.info("[SIMULATION] Would kill PIDs: %s", pids)
        return f"[SIMULATION] Killed {len(pids)} slow queries with PIDs: {pids}"

    try:
        import psycopg2

        conn = psycopg2.connect(config.db_url)
        killed = []
        try:
            with conn.cursor() as cur:
                for q in queries:
                    cur.execute("SELECT pg_terminate_backend(%s)", (q["pid"],))
                    if cur.fetchone()[0]:
                        killed.append(q["pid"])
            conn.commit()
        finally:
            conn.close()
        return f"Killed {len(killed)} slow queries: PIDs {killed}"
    except Exception as e:
        logger.error("kill_slow_queries failed: %s", e)
        return f"Failed to kill queries: {e}"


_READ_QUERY_RE = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)


def explain_query(query: str, analyze: bool = False) -> str:
    """Return the query plan for a single read-only query.

    Only one SELECT/WITH statement is accepted, and it runs inside a READ ONLY
    transaction that is always rolled back — ``EXPLAIN ANALYZE`` really
    executes the statement, so it must never be able to modify data.
    """
    statement = (query or "").strip().rstrip(";").strip()
    if not statement or ";" in statement:
        return "EXPLAIN refused: exactly one statement is required."
    if not _READ_QUERY_RE.match(statement):
        return "EXPLAIN refused: only SELECT / WITH queries can be explained."

    if config.simulation_mode:
        return f"[SIMULATION] EXPLAIN for: {statement[:80]}...\nSeq Scan on orders (cost=0.00..45231.00 rows=1000000 width=8)\nMissing index on user_id column."
    try:
        import psycopg2

        conn = psycopg2.connect(config.db_url)
        try:
            conn.set_session(readonly=True)
            with conn.cursor() as cur:
                prefix = "EXPLAIN ANALYZE " if analyze else "EXPLAIN "
                cur.execute(prefix + statement)
                plan = "\n".join(row[0] for row in cur.fetchall())
            conn.rollback()
        finally:
            conn.close()
        return plan
    except Exception as e:
        return f"EXPLAIN failed: {e}"
