import sqlite3
import json
from contextlib import contextmanager
from datetime import datetime, UTC
from typing import Iterator, Optional, List
from agent.state import IncidentState

# Statuses from which a human decision may still be applied.
_DECIDABLE_STATUS = "awaiting_approval"

# Upper bound on how many resolved incidents the similarity search scans.
_SIMILARITY_SCAN_LIMIT = 500

# Columns added after the original schema (applied as additive migrations).
_MIGRATED_COLUMNS = {
    "confidence_score": "INTEGER",
    "critique": "TEXT",
    "planned_action": "TEXT",
    "root_cause_category": "TEXT",
    "evidence_json": "TEXT",
    "prompt_version": "TEXT",
    "llm_input_tokens": "INTEGER",
    "llm_output_tokens": "INTEGER",
}


class IncidentStore:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Open a connection, commit on success, and ALWAYS close it.

        (``with sqlite3.connect(...)`` only manages the transaction — it never
        closes the connection.) The store is used from the monitor loop and
        from Slack/Telegram listener threads, so a busy timeout is set too.
        """
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self):
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS incidents (
                    incident_id TEXT PRIMARY KEY,
                    metric_json TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    root_cause TEXT,
                    recommended_action TEXT,
                    action_taken TEXT,
                    status TEXT NOT NULL,
                    slack_message_ts TEXT,
                    human_approved INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            # Additive migrations: add any column the table doesn't have yet.
            cursor = conn.execute("PRAGMA table_info(incidents)")
            existing = {row["name"] for row in cursor.fetchall()}
            for column, sql_type in _MIGRATED_COLUMNS.items():
                if column not in existing:
                    conn.execute(
                        f"ALTER TABLE incidents ADD COLUMN {column} {sql_type}"
                    )

    def save(self, incident: IncidentState):
        approved = incident.get("human_approved")
        row = {
            "incident_id": incident["incident_id"],
            "metric_json": json.dumps(incident["metric"]),
            "severity": incident["severity"],
            "root_cause": incident.get("root_cause"),
            "recommended_action": incident.get("recommended_action"),
            "action_taken": incident.get("action_taken"),
            "status": incident["status"],
            "slack_message_ts": incident.get("slack_message_ts"),
            "human_approved": int(approved) if approved is not None else None,
            "created_at": incident["created_at"],
            "updated_at": incident["updated_at"],
            "confidence_score": incident.get("confidence_score"),
            "critique": incident.get("critique"),
            "planned_action": incident.get("planned_action"),
            "root_cause_category": incident.get("root_cause_category"),
            "evidence_json": json.dumps(incident.get("evidence") or []),
            "prompt_version": incident.get("prompt_version"),
            "llm_input_tokens": incident.get("llm_input_tokens") or 0,
            "llm_output_tokens": incident.get("llm_output_tokens") or 0,
        }
        columns = list(row)
        # Identity/creation columns are immutable once the row exists.
        updatable = [
            c
            for c in columns
            if c not in ("incident_id", "metric_json", "severity", "created_at")
        ]
        sql = (
            f"INSERT INTO incidents ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)}) "
            "ON CONFLICT(incident_id) DO UPDATE SET "
            + ", ".join(f"{c}=excluded.{c}" for c in updatable)
        )
        with self._connect() as conn:
            conn.execute(sql, [row[c] for c in columns])

    def get(self, incident_id: str) -> Optional[IncidentState]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM incidents WHERE incident_id=?", (incident_id,)
            ).fetchone()
        if row is None:
            return None
        return self._row_to_state(row)

    def list_recent(self, limit: int = 20) -> List[IncidentState]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM incidents ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_state(r) for r in rows]

    def get_similar_resolved(
        self, source: str, name: str, limit: int = 3
    ) -> List[IncidentState]:
        """
        Retrieves past resolved incidents ranked using a custom NLP TF Cosine Similarity search
        to ensure semantic match over raw text.
        """
        import re
        import math
        from collections import Counter

        def tokenize(text: str) -> list:
            if not text:
                return []
            # Split on anything that isn't a letter, so snake_case metric names
            # like "slow_query" yield ["slow", "query"]. (A \b-anchored pattern
            # treats "_" as a word character and drops these names entirely.)
            words = re.findall(r"[a-z]{3,}", text.lower())
            stop_words = {
                "the",
                "and",
                "for",
                "with",
                "this",
                "that",
                "from",
                "was",
                "were",
            }
            return [w for w in words if w not in stop_words]

        # Fetch the most recent resolved incidents to perform search locally
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM incidents WHERE status='resolved' "
                "ORDER BY updated_at DESC LIMIT ?",
                (_SIMILARITY_SCAN_LIMIT,),
            ).fetchall()

        all_incidents = [self._row_to_state(r) for r in rows]
        if not all_incidents:
            return []

        # Current incident target query tokens
        query_text = f"{source} {name}"
        query_tokens = tokenize(query_text)
        if not query_tokens:
            return []

        c_query = Counter(query_tokens)
        sum_q = sum(val**2 for val in c_query.values())
        if sum_q == 0:
            return []

        scored_incidents = []
        for inc in all_incidents:
            # Build document representation
            doc_text = (
                f"{inc['metric']['source']} {inc['metric']['name']} "
                f"{inc.get('root_cause') or ''}"
            )
            doc_tokens = tokenize(doc_text)
            if not doc_tokens:
                continue

            c_doc = Counter(doc_tokens)
            intersection = set(c_query.keys()) & set(c_doc.keys())
            numerator = sum(c_query[x] * c_doc[x] for x in intersection)
            sum_d = sum(val**2 for val in c_doc.values())

            denominator = math.sqrt(sum_q) * math.sqrt(sum_d)
            similarity = numerator / denominator if denominator else 0.0

            if similarity > 0.05:  # threshold
                scored_incidents.append((similarity, inc))

        # Rank by score descending, then return the top resolved
        scored_incidents.sort(key=lambda x: x[0], reverse=True)
        return [item[1] for item in scored_incidents[:limit]]

    def active_count_by_severity(self) -> dict:
        """Count incidents that are still open (not resolved/ignored), by severity."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT severity, COUNT(*) AS n FROM incidents "
                "WHERE status NOT IN ('resolved', 'ignored') "
                "GROUP BY severity"
            ).fetchall()
        return {row["severity"]: row["n"] for row in rows}

    def claim_decision(self, incident_id: str, approved: bool) -> bool:
        """Atomically record a human decision if the incident is still open.

        Moves ``awaiting_approval`` → ``acting`` (approve) or ``ignored`` and
        returns True. Returns False if the incident doesn't exist or a decision
        was already applied — so a double click, or approving on both Slack and
        Telegram, can never execute the remediation twice.
        """
        new_status = "acting" if approved else "ignored"
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE incidents SET status=?, human_approved=?, updated_at=? "
                "WHERE incident_id=? AND status=?",
                (
                    new_status,
                    int(approved),
                    datetime.now(UTC).isoformat(),
                    incident_id,
                    _DECIDABLE_STATUS,
                ),
            )
            return cur.rowcount == 1

    def set_slack_ts(self, incident_id: str, slack_message_ts: str) -> None:
        """Store the Slack message timestamp without touching any other column.

        A full read-modify-write here could overwrite a human decision that
        landed between posting the alert and recording its timestamp.
        """
        with self._connect() as conn:
            conn.execute(
                "UPDATE incidents SET slack_message_ts=? WHERE incident_id=?",
                (slack_message_ts, incident_id),
            )

    def update_status(self, incident_id: str, status: str, **kwargs):
        incident = self.get(incident_id)
        if incident is None:
            return
        incident["status"] = status
        incident["updated_at"] = datetime.now(UTC).isoformat()
        for k, v in kwargs.items():
            incident[k] = v
        self.save(incident)

    def _row_to_state(self, row) -> IncidentState:
        # Graceful retrieval for migrated fields
        row_keys = set(row.keys())

        def opt(column, default=None):
            return row[column] if column in row_keys else default

        return IncidentState(
            incident_id=row["incident_id"],
            metric=json.loads(row["metric_json"]),
            severity=row["severity"],
            root_cause=row["root_cause"],
            recommended_action=row["recommended_action"],
            planned_action=opt("planned_action"),
            root_cause_category=opt("root_cause_category"),
            evidence=json.loads(opt("evidence_json") or "[]"),
            prompt_version=opt("prompt_version"),
            llm_input_tokens=opt("llm_input_tokens") or 0,
            llm_output_tokens=opt("llm_output_tokens") or 0,
            diagnostics=None,
            action_taken=row["action_taken"],
            status=row["status"],
            slack_message_ts=row["slack_message_ts"],
            human_approved=(
                bool(row["human_approved"])
                if row["human_approved"] is not None
                else None
            ),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            confidence_score=opt("confidence_score"),
            critique=opt("critique"),
        )
