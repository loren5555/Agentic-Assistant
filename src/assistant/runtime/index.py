"""Keep a small application index separate from DBOS's internal tables."""

from pathlib import Path
import sqlite3
import json
from contextlib import closing
from datetime import date, timedelta

from assistant.components.execution.writer.models import Manuscript
from assistant.components.recommendations.focused import FocusedEdition, MAX_FOCUSED_PAPERS
from assistant.components.recommendations.tracking import TrackingHistory


class WorkIndex:
    """Map source identities to checkpoint owners without duplicating reports.

    Attributes:
        path: Application-owned SQLite file, not the DBOS system database.
    """

    def __init__(self, path: Path) -> None:
        """Initialize mapping tables used by intake and review polling.

        Args:
            path: Local index database path.
        """
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS work ("
                "source_key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, "
                "workflow_id TEXT NOT NULL, page_id TEXT NOT NULL, status TEXT NOT NULL)"
            )
            connection.execute("CREATE TABLE IF NOT EXISTS source_acknowledgements ("
                               "submitted TEXT PRIMARY KEY, acknowledged TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS resolution_titles (page_id TEXT PRIMARY KEY, title TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS recommendation_coverage ("
                               "identity TEXT PRIMARY KEY, breadth TEXT, age TEXT, day TEXT)")
            connection.execute("CREATE TABLE IF NOT EXISTS focused_editions ("
                               "day TEXT PRIMARY KEY, edition TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS tracking_history ("
                               "idea_key TEXT PRIMARY KEY, history TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS focused_articles ("
                               "article_id TEXT PRIMARY KEY, manuscript TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS focused_paper_keys ("
                               "identity TEXT PRIMARY KEY, day TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS focused_feed_receipts ("
                               "data_source_id TEXT NOT NULL, day TEXT NOT NULL, PRIMARY KEY (data_source_id, day))")

    @staticmethod
    def _tracking_history(db, idea_key: str) -> TrackingHistory:
        """Load a watch from the caller's read or write transaction."""
        row = db.execute("SELECT history FROM tracking_history WHERE idea_key=?", (idea_key,)).fetchone()
        return TrackingHistory.model_validate_json(row[0]) if row else TrackingHistory()

    def tracking_history(self, idea_key: str) -> TrackingHistory:
        """Read one watch's history without passing private identifiers to collectors."""
        with closing(sqlite3.connect(self.path)) as db:
            return self._tracking_history(db, idea_key)

    def save_tracking_history(self, idea_key, day, fingerprint, result, limit) -> TrackingHistory:
        """Merge concurrent scans for a watch without discarding the other intensity."""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            history = self._tracking_history(db, idea_key)
            history.remember(day, fingerprint, result, limit)
            db.execute("INSERT OR REPLACE INTO tracking_history VALUES (?, ?)", (idea_key, history.model_dump_json()))
        return history

    def focused_edition(self, day: str | None = None) -> FocusedEdition | None:
        """Read one edition, defaulting to the latest saved date."""
        with closing(sqlite3.connect(self.path)) as db:
            if day is None:
                row = db.execute("SELECT edition FROM focused_editions ORDER BY day DESC LIMIT 1").fetchone()
            else:
                row = db.execute("SELECT edition FROM focused_editions WHERE day=?", (day,)).fetchone()
        return FocusedEdition.model_validate_json(row[0]) if row is not None else None

    def focused_article(self, article_id: str) -> Manuscript | None:
        """Load one private article independently of the public edition listing."""
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT manuscript FROM focused_articles WHERE article_id=?", (article_id,)).fetchone()
        return Manuscript.model_validate_json(row[0]) if row else None

    def save_focused_article(self, article_id: str, manuscript: Manuscript) -> None:
        """Keep the first completed draft when a Writer step is replayed."""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR IGNORE INTO focused_articles VALUES (?, ?)",
                       (article_id, manuscript.model_dump_json()))

    def pending_focused_editions(self, data_source_id: str) -> list[FocusedEdition]:
        """Read saved editions with papers that still need to reach this archive."""
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                "SELECT edition FROM focused_editions AS saved "
                "WHERE NOT EXISTS (SELECT 1 FROM focused_feed_receipts "
                "WHERE data_source_id=? AND day=saved.day) "
                "AND EXISTS (SELECT 1 FROM json_each(edition, '$.papers') "
                "WHERE json_extract(value, '$.article_id') != '') ORDER BY day DESC",
                (data_source_id,),
            ).fetchall()
        return [FocusedEdition.model_validate_json(row[0]) for row in rows]

    def record_focused_feed_receipt(self, data_source_id: str, day: str) -> None:
        """Remember an edition once every saved paper has a Notion row."""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR IGNORE INTO focused_feed_receipts VALUES (?, ?)", (data_source_id, day))

    @staticmethod
    def _focused_seen(db, keys: set[str]) -> bool:
        return any(db.execute(
            "SELECT 1 FROM focused_paper_keys WHERE identity=? UNION ALL "
            "SELECT 1 FROM work WHERE source_key=? AND status='Published' LIMIT 1",
            (key, f"recommendation:{key}"),
        ).fetchone() for key in keys)

    def focused_seen(self, keys: set[str]) -> bool:
        """Recognize a prior focused lead or a known broad Feed publication."""
        with closing(sqlite3.connect(self.path)) as db:
            return self._focused_seen(db, keys)

    def save_focused_edition(self, edition: FocusedEdition) -> FocusedEdition | None:
        """Store the edition and return the committed lineup when this call writes it."""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT edition FROM focused_editions WHERE day=?", (edition.day,)).fetchone()
            if previous and FocusedEdition.model_validate_json(previous[0]).papers:
                return
            delivered = []
            for paper in edition.papers:
                if self._focused_seen(db, paper.keys):
                    continue
                article_id = getattr(paper, "article_id", "")
                if article_id and not db.execute(
                    "SELECT 1 FROM focused_articles WHERE article_id=?", (article_id,)
                ).fetchone():
                    raise ValueError("Missing focused manuscript")
                db.executemany("INSERT INTO focused_paper_keys VALUES (?, ?)",
                               [(key, edition.day) for key in paper.keys])
                delivered.append(paper)
                if len(delivered) == MAX_FOCUSED_PAPERS:
                    break
            if edition.papers and not delivered:
                edition = edition.model_copy(update={"status": "unavailable" if edition.failures else "no_matches"})
            saved = edition.model_copy(update={"papers": delivered})
            db.execute("INSERT INTO focused_editions VALUES (?, ?) "
                       "ON CONFLICT(day) DO UPDATE SET edition=excluded.edition", (saved.day, saved.model_dump_json()))
        return saved

    def remember_feedback(self, event) -> list[dict]:
        """Keep submitted observations so a later comment can corroborate earlier tasks."""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS memory_feedback (event_id TEXT PRIMARY KEY, page TEXT, evidence TEXT)")
            db.execute("INSERT OR IGNORE INTO memory_feedback VALUES (?,?,?)",
                       (event.event_id, event.page_id, event.model_dump_json()))
            rows = db.execute("SELECT evidence FROM memory_feedback WHERE page != ? AND rowid < "
                              "(SELECT rowid FROM memory_feedback WHERE event_id=?) ORDER BY rowid DESC LIMIT 12",
                              (event.page_id, event.event_id))
            return [json.loads(row[0]) for row in rows]

    def coverage_counts(self, day: str, days: int) -> dict[str, int]:
        """Read rolling publication coverage using age at publication time."""
        start = (date.fromisoformat(day) - timedelta(days=days-1)).isoformat()
        with closing(sqlite3.connect(self.path)) as connection:
            rows = connection.execute(
                "SELECT breadth || ':' || age, COUNT(*) FROM recommendation_coverage "
                "WHERE day BETWEEN ? AND ? AND age != 'unknown' GROUP BY breadth, age", (start, day),
            ).fetchall()
        return dict(rows)

    def record_coverage(self, identity: str, breadth: str, published: str, day: str) -> None:
        """Count confirmed publication once; keep its original age bucket stable."""
        from assistant.components.recommendations.collector.policy import age_bucket
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("INSERT OR IGNORE INTO recommendation_coverage VALUES (?, ?, ?, ?)",
                               (identity, breadth, age_bucket(published, day), day))

    def recommendation_counts(self) -> dict[str, int]:
        """Read actual editorial coverage used by long-term exploration targets."""
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("CREATE TABLE IF NOT EXISTS editions (identity TEXT PRIMARY KEY, breadth TEXT, day TEXT)")
            rows = connection.execute("SELECT breadth, COUNT(*) FROM editions GROUP BY breadth").fetchall()
        return dict(rows)

    def record_recommendation(self, identity: str, breadth: str, day: str) -> None:
        """Count each confirmed source once, including publication retries."""
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("CREATE TABLE IF NOT EXISTS editions (identity TEXT PRIMARY KEY, breadth TEXT, day TEXT)")
            connection.execute("INSERT OR IGNORE INTO editions VALUES (?, ?, ?)", (identity, breadth, day))

    def get(self, source_key: str) -> dict | None:
        """Find a source's latest checkpoint owner.

        Args:
            source_key: Stable source identity.

        Returns:
            Mapping metadata, or None when not yet processed.
        """
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT w.*, a.acknowledged AS acknowledged_snapshot FROM work w "
                "LEFT JOIN source_acknowledgements a ON a.submitted=w.fingerprint WHERE w.source_key=?",
                (source_key,),
            ).fetchone()
        record = dict(row) if row is not None else None
        return record

    def is_acknowledged(self, snapshot: str) -> bool:
        """Recognize handled inputs including archive-only and no-action outcomes."""
        with closing(sqlite3.connect(self.path)) as connection:
            return connection.execute("SELECT 1 FROM source_acknowledgements WHERE acknowledged=? LIMIT 1",
                                      (snapshot,)).fetchone() is not None

    def record_maintenance(self, previous, current):
        """Advance only acknowledged versions matching the actual pre-write page."""
        if previous == current:
            return
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE source_acknowledgements SET acknowledged=? WHERE acknowledged=?",
                       (current.identifier, previous.identifier))
            db.execute("INSERT OR REPLACE INTO source_acknowledgements VALUES (?, ?)",
                       (previous.identifier, current.identifier))

    def acknowledged_pair(self, submitted: str, current: str) -> bool:
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT 1 FROM source_acknowledgements WHERE submitted=? AND acknowledged=?",
                              (submitted, current)).fetchone() is not None

    def record_acknowledgement(self, submitted: str, acknowledged: str) -> None:
        """Recognize the timestamp produced by our own successful source update."""
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("INSERT OR REPLACE INTO source_acknowledgements VALUES (?, ?)",
                               (submitted, acknowledged))

    def save(self, source_key: str, fingerprint: str, workflow_id: str, page_id: str, status: str) -> None:
        """Publish the pointer only after its DBOS state event has been saved.

        Args:
            source_key: Original material identity.
            fingerprint: Meaningful source version.
            workflow_id: Workflow owning the current state event.
            page_id: Human-facing Notion page, if any.
            status: Current phase used to bound polling.
        """
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(
                "INSERT INTO work VALUES (?, ?, ?, ?, ?) ON CONFLICT(source_key) DO UPDATE SET "
                "fingerprint=excluded.fingerprint, workflow_id=excluded.workflow_id, "
                "page_id=excluded.page_id, status=excluded.status",
                (source_key, fingerprint, workflow_id, page_id, status),
            )

    def remember_resolution(self, page_id, title):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO resolution_titles VALUES (?, ?)", (page_id, title))

    def close_if_current(self, key: str, page: str, status: str) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE work SET status=? WHERE source_key=? AND page_id=?", (status, key, page))

    def list_active(self) -> list[dict]:
        """List only managed records currently awaiting human review.

        Returns:
            Index rows, not Notion reports or old database entries.
        """
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute("SELECT * FROM work WHERE status IN ('Open', 'Needs Input','Needs Resolution', 'Executed')").fetchall()
        records = [dict(row) for row in rows]
        return records
