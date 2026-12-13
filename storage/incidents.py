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
            # Dynamic schema migrations
            cursor = conn.execute("PRAGMA table_info(incidents)")
            columns = [row["name"] for row in cursor.fetchall()]
            if "confidence_score" not in columns:
                conn.execute(
                    "ALTER TABLE incidents ADD COLUMN confidence_score INTEGER"
                )
            if "critique" not in columns:
                conn.execute("ALTER TABLE incidents ADD COLUMN critique TEXT")
            if "planned_action" not in columns:
                conn.execute("ALTER TABLE incidents ADD COLUMN planned_action TEXT")

    def save(self, incident: IncidentState):
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO incidents (
                    incident_id, metric_json, severity, root_cause,
                    recommended_action, action_taken, status,
                    slack_message_ts, human_approved, created_at, updated_at,
                    confidence_score, critique, planned_action
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(incident_id) DO UPDATE SET
                    root_cause=excluded.root_cause,
                    recommended_action=excluded.recommended_action,
                    planned_action=excluded.planned_action,
                    action_taken=excluded.action_taken,
                    status=excluded.status,
                    slack_message_ts=excluded.slack_message_ts,
                    human_approved=excluded.human_approved,
                    updated_at=excluded.updated_at,
                    confidence_score=excluded.confidence_score,
                    critique=excluded.critique
            """,
                (
                    incident["incident_id"],
                    json.dumps(incident["metric"]),
                    incident["severity"],
                    incident.get("root_cause"),
                    incident.get("recommended_action"),
                    incident.get("action_taken"),
                    incident["status"],
                    incident.get("slack_message_ts"),
                    (
                        int(incident["human_approved"])
                        if incident.get("human_approved") is not None
                        else None
                    ),
                    incident["created_at"],
                    incident["updated_at"],
                    incident.get("confidence_score"),
                    incident.get("critique"),
                    incident.get("planned_action"),
                ),
            )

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
        row_keys = row.keys()
        confidence = row["confidence_score"] if "confidence_score" in row_keys else None
        critique = row["critique"] if "critique" in row_keys else None
        planned = row["planned_action"] if "planned_action" in row_keys else None

        return IncidentState(
            incident_id=row["incident_id"],
            metric=json.loads(row["metric_json"]),
            severity=row["severity"],
            root_cause=row["root_cause"],
            recommended_action=row["recommended_action"],
            planned_action=planned,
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
            confidence_score=confidence,
            critique=critique,
        )
