"""Small, scoped browsing to-do queue. This is not QQ memory or viewing history."""
from __future__ import annotations

from contextlib import closing, contextmanager
from difflib import SequenceMatcher
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4

TTL_SECONDS = 48 * 3600
MAX_PENDING = 3
SEARCH_LIMIT = 3


def public_topic(value: object) -> str:
    """A short public search term, never a URL, account number or credential."""
    if not isinstance(value, str):
        raise ValueError("topic must be text")
    value = value.strip()
    if (not 1 <= len(value) <= 48 or re.search(r"[\x00-\x1f\x7f@:/\\=]", value)
            or re.search(r"\d{5,}|[A-Za-z0-9_-]{25,}", value)
            or any(k in value.casefold() for k in ("cookie", "sessdata", "bili_jct", "api_key", "password"))):
        raise ValueError("Only short public video keywords are allowed")
    return value


def _key(value):
    return re.sub(r"[^\w]", "", value.casefold())


class BrowseIntentStore:
    def __init__(self, home: Path, scope: str):
        self.path = home / "browse-intents.sqlite3"
        self.scope = scope

    @contextmanager
    def _transaction(self, *, now):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("CREATE TABLE IF NOT EXISTS intents (id TEXT PRIMARY KEY, scope TEXT NOT NULL, "
                       "topic TEXT NOT NULL, reason TEXT NOT NULL, source TEXT NOT NULL, "
                       "created_at REAL NOT NULL, updated_at REAL NOT NULL, expires_at REAL NOT NULL, "
                       "state TEXT NOT NULL, version INTEGER NOT NULL, bvid TEXT NOT NULL DEFAULT '')")
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE intents SET state='expired' WHERE scope=? AND state='pending' AND expires_at<=?",
                       (self.scope, now))
            db.execute("DELETE FROM intents WHERE scope=? AND state!='pending' AND updated_at<?",
                       (self.scope, now - 7 * 86400))
            yield db

    def pending(self, *, now=None):
        now = time.time() if now is None else now
        if not self.path.is_file():
            return []
        # Reading status never creates or changes storage.
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(
                "SELECT * FROM intents WHERE scope=? AND state='pending' AND expires_at>? "
                "ORDER BY CASE source WHEN 'owner' THEN 0 ELSE 1 END, created_at, id LIMIT 3",
                (self.scope, now))]

    def arrange(self, topic, reason, source, *, intent_id="", now=None):
        topic = public_topic(topic)
        if (source not in {"owner", "aike"} or not isinstance(reason, str)
                or not 1 <= len(reason.strip()) <= 100 or re.search(r"[\x00-\x1f\x7f]", reason)):
            raise ValueError("Invalid intent parameters")
        now = time.time() if now is None else now
        with self._transaction(now=now) as db:
            rows = db.execute("SELECT * FROM intents WHERE scope=? AND state='pending' ORDER BY created_at",
                              (self.scope,)).fetchall()
            target = next((r for r in rows if r['id'] == intent_id), None) if intent_id else next(
                (r for r in rows if SequenceMatcher(None, _key(r['topic']), _key(topic)).ratio() >= .85), None)
            if intent_id and target is None:
                return {"status": "not_found"}
            if target:
                # An autonomous choice cannot downgrade or replace an owner's explicit request.
                if target['source'] == 'owner' and source == 'aike':
                    return {"status": "already_pending", "intent_id": target['id']}
                db.execute("UPDATE intents SET topic=?,reason=?,source=?,updated_at=?,expires_at=?,version=version+1 "
                           "WHERE id=? AND scope=?", (topic, reason.strip(), source, now, now + TTL_SECONDS,
                                                     target['id'], self.scope))
                return {"status": "merged", "intent_id": target['id']}
            if len(rows) >= MAX_PENDING:
                return {"status": "queue_full", "limit": MAX_PENDING}
            key = uuid4().hex[:16]
            db.execute("INSERT INTO intents(id,scope,topic,reason,source,created_at,updated_at,expires_at,state,version) "
                       "VALUES(?,?,?,?,?,?,?,?,'pending',1)",
                       (key, self.scope, topic, reason.strip(), source, now, now, now + TTL_SECONDS))
            return {"status": "queued", "intent_id": key}

    def cancel(self, intent_id, *, now=None):
        now = time.time() if now is None else now
        with self._transaction(now=now) as db:
            changed = db.execute("UPDATE intents SET state='cancelled',updated_at=? "
                                 "WHERE scope=? AND id=? AND state='pending'", (now, self.scope, intent_id)).rowcount
            return {"status": "cancelled" if changed else "not_found"}

    def is_current(self, intent, *, now=None):
        return any(r['id'] == intent['id'] and r['version'] == intent['version'] for r in self.pending(now=now))

    def complete(self, intent, report, *, now=None):
        """Require real, validated understanding AND an explicit evidence-based topic match."""
        from .bilibili_browse import validate_content_evidence, validate_summary
        now = time.time() if now is None else now
        result = next((r for r in report.get('results', []) if r.get('intent_match') is True
                       and r.get('status') in {'summarized', 'not_recommended'}), None)
        if (not result or report.get('withdrawal_reason') or report.get('browse_intent', {}).get('id') != intent['id']):
            return {"status": "pending"}
        validate_content_evidence(result['evidence'], bvid=result['bvid'])
        summary = validate_summary(result['summary'], result['evidence'])
        if summary['content_alignment'] != 'consistent':
            return {"status": "pending"}
        with self._transaction(now=now) as db:
            changed = db.execute("UPDATE intents SET state='completed',updated_at=?,bvid=? WHERE scope=? AND id=? "
                                 "AND state='pending' AND expires_at>? AND version=?",
                                 (now, result['bvid'], self.scope, intent['id'], now, intent['version'])).rowcount
        return {"status": "completed" if changed else "invalidated", "bvid": result['bvid']}


def model_intent(intent):
    """Only public topic and the source are needed for video selection and understanding."""
    return {"topic": public_topic(intent['topic']), "source": intent['source']}
