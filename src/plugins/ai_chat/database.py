import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterator


PROJECT_ROOT = Path(__file__).resolve().parents[3]
DATABASE_PATH = PROJECT_ROOT / "data" / "chatbot.db"
SCHEMA_VERSION = "9"
_DATABASE_PATH_OVERRIDE: ContextVar[Path | None] = ContextVar(
    "ai_chat_database_path_override",
    default=None,
)


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def current_database_path() -> Path:
    return _DATABASE_PATH_OVERRIDE.get() or DATABASE_PATH


def archive_messages(connection, session_key: str, start_id: int = 1, end_id: int = 2**63 - 1) -> None:
    connection.execute(
        """INSERT INTO archived_messages
           (id, session_key, message_type, user_id, group_id, role, content, created_at, occurred_at, time_kind)
           SELECT id, session_key, message_type, user_id, group_id, role, content, created_at, occurred_at, time_kind
           FROM messages WHERE session_key = ? AND id BETWEEN ? AND ?""",
        (session_key, start_id, end_id),
    )


def current_persona_memory_id() -> str:
    path = current_database_path().resolve()
    if path == DATABASE_PATH.resolve():
        return ""
    return path.stem


@contextmanager
def database_path_scope(path: Path) -> Iterator[None]:
    """Temporarily route existing persistence functions to another DB file.

    Context variables are task-local and are copied into ``asyncio`` child
    tasks and ``to_thread`` calls, so concurrent persona chats cannot switch
    one another's database path.
    """

    token = _DATABASE_PATH_OVERRIDE.set(Path(path))
    try:
        yield
    finally:
        _DATABASE_PATH_OVERRIDE.reset(token)


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    path = current_database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 5000")
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


@contextmanager
def connect_read_only() -> Iterator[sqlite3.Connection]:
    database_uri = current_database_path().resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(database_uri, uri=True, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 5000")
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
    finally:
        connection.close()


def _ensure_reliability_event_schema(connection: sqlite3.Connection) -> None:
    # The Python event contract and SQLite constraints must share one registry.
    # Import lazily: reliability_events imports this module's connection helpers.
    from .reliability_events import CODE_CONTRACTS, COMPONENT_OPERATIONS

    def literal(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    operations = " OR ".join(
        f"(component = {literal(component)} AND operation IN ({', '.join(literal(op) for op in sorted(allowed))}))"
        for component, allowed in sorted(COMPONENT_OPERATIONS.items())
    )
    codes = ", ".join(literal(code) for code in sorted(CODE_CONTRACTS))
    schema_sql = f"""CREATE TABLE reliability_event_buckets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        schema_version INTEGER NOT NULL,
        bucket_start TEXT NOT NULL,
        runtime_id TEXT NOT NULL,
        component TEXT NOT NULL,
        operation TEXT NOT NULL,
        category TEXT NOT NULL,
        code TEXT NOT NULL,
        outcome TEXT NOT NULL,
        occurrence_count INTEGER NOT NULL,
        first_seen_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        CHECK (schema_version = 1),
        CHECK (length(runtime_id) = 36),
        CHECK ({operations}),
        CHECK (category IN ('', 'configuration', 'model', 'permission', 'network', 'data')),
        CHECK (code IN ({codes})),
        CHECK (outcome IN ('succeeded', 'failed', 'degraded', 'skipped')),
        CHECK (occurrence_count >= 1),
        CHECK (first_seen_at <= last_seen_at),
        UNIQUE (bucket_start, runtime_id, component, operation, category, code, outcome)
    )"""
    existing = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'reliability_event_buckets'"
    ).fetchone()
    if existing is None:
        connection.execute(schema_sql)
        return
    if existing[0].strip() == schema_sql.strip():
        return
    # Upgrade only the diagnostic table, preserving every row, ID and sequence.
    # A savepoint restores the old table if any row cannot be copied safely.
    sequence = connection.execute("SELECT seq FROM sqlite_sequence WHERE name = 'reliability_event_buckets'").fetchone()
    columns = "id, schema_version, bucket_start, runtime_id, component, operation, category, code, outcome, occurrence_count, first_seen_at, last_seen_at"
    connection.execute("SAVEPOINT reliability_contract_upgrade")
    try:
        connection.execute("ALTER TABLE reliability_event_buckets RENAME TO reliability_event_buckets_previous")
        connection.execute(schema_sql)
        connection.execute(f"INSERT INTO reliability_event_buckets ({columns}) SELECT {columns} FROM reliability_event_buckets_previous")
        connection.execute("DROP TABLE reliability_event_buckets_previous")
        if sequence is not None:
            updated = connection.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'reliability_event_buckets'", (sequence[0],))
            if not updated.rowcount:
                connection.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('reliability_event_buckets', ?)", (sequence[0],))
        connection.execute("RELEASE reliability_contract_upgrade")
    except Exception:
        connection.execute("ROLLBACK TO reliability_contract_upgrade")
        connection.execute("RELEASE reliability_contract_upgrade")
        raise


def _ensure_memory_time_schema(connection: sqlite3.Connection) -> None:
    """Upgrade atomically, holding a writer lock before inspecting columns."""
    connection.execute("SAVEPOINT memory_time_upgrade")
    try:
        # Serializes concurrent startup/writes before their PRAGMA snapshots.
        connection.execute("UPDATE messages SET id = id WHERE 0")
        for table, fields in {
            "messages": ("occurred_at", "time_kind"),
            "session_summaries": ("source_start_at", "source_end_at"),
            "gap_scene_summaries": ("source_start_at", "source_end_at"),
        }.items():
            columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            added = False
            for name in fields:
                if name not in columns:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} TEXT")
                    added = True
            if added and table != "messages":
                # Only exact session/ID matches can recover a source endpoint.
                for column, boundary in (("source_start_at", "message_start_id"), ("source_end_at", "message_end_id")):
                    connection.execute(f"""UPDATE {table} SET {column} = (
                        SELECT COALESCE(m.occurred_at, m.created_at) FROM messages m
                        WHERE m.session_key = {table}.session_key AND m.id = {table}.{boundary}
                    ) WHERE {column} IS NULL""")
        connection.execute("RELEASE memory_time_upgrade")
    except Exception:
        connection.execute("ROLLBACK TO memory_time_upgrade")
        connection.execute("RELEASE memory_time_upgrade")
        raise


def ensure_database() -> None:
    with connect() as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_key TEXT NOT NULL,
                message_type TEXT NOT NULL,
                user_id TEXT NOT NULL,
                group_id TEXT,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_messages_session_id
            ON messages (session_key, id)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS long_term_memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject_type TEXT NOT NULL,
                subject_id TEXT NOT NULL,
                memory_type TEXT NOT NULL,
                content TEXT NOT NULL,
                source_session_key TEXT,
                confidence REAL NOT NULL DEFAULT 1.0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_long_term_memories_subject
            ON long_term_memories (subject_type, subject_id, memory_type)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS memory_embeddings (
                memory_id INTEGER PRIMARY KEY,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                embedding_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(memory_id) REFERENCES long_term_memories(id)
                    ON DELETE CASCADE
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS session_summaries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_key TEXT NOT NULL,
                message_type TEXT NOT NULL,
                user_id TEXT,
                group_id TEXT,
                summary TEXT NOT NULL,
                message_start_id INTEGER NOT NULL,
                message_end_id INTEGER NOT NULL,
                source_message_count INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_session_summaries_session_id
            ON session_summaries (session_key, id)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS gap_scene_summaries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_key TEXT NOT NULL,
                slot INTEGER NOT NULL,
                summary TEXT NOT NULL,
                message_start_id INTEGER NOT NULL,
                message_end_id INTEGER NOT NULL,
                source_message_count INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(session_key, slot)
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_gap_scene_summaries_session_slot
            ON gap_scene_summaries (session_key, slot)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS rag_documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                namespace TEXT NOT NULL,
                source_type TEXT NOT NULL,
                source_id TEXT NOT NULL,
                source_version TEXT,
                subject_type TEXT,
                subject_id TEXT,
                session_key TEXT,
                message_type TEXT,
                user_id TEXT,
                group_id TEXT,
                visibility TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                chunk_index INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                deleted_at TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_rag_documents_unique_source_chunk
            ON rag_documents (namespace, source_type, source_id, chunk_index)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_rag_documents_namespace
            ON rag_documents (namespace, deleted_at)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_rag_documents_source
            ON rag_documents (source_type, source_id)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_rag_documents_scope
            ON rag_documents (subject_type, subject_id, session_key, visibility)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS rag_embeddings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                document_id INTEGER NOT NULL,
                embedding_provider TEXT NOT NULL,
                embedding_model TEXT NOT NULL,
                embedding_dimension INTEGER NOT NULL,
                embedding TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(document_id) REFERENCES rag_documents(id)
                    ON DELETE CASCADE
            )
            """
        )
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_rag_embeddings_document_model
            ON rag_embeddings (document_id, embedding_provider, embedding_model)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS private_trials (
                user_id TEXT PRIMARY KEY,
                used_count INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_key TEXT NOT NULL,
                user_id TEXT NOT NULL,
                title TEXT NOT NULL,
                goal TEXT NOT NULL,
                status TEXT NOT NULL,
                result TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_agent_tasks_session_status
            ON agent_tasks (session_key, status, id)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_agent_tasks_user_status
            ON agent_tasks (user_id, status, id)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_task_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                step_index INTEGER NOT NULL,
                kind TEXT NOT NULL,
                tool_name TEXT,
                input_json TEXT,
                output_summary TEXT,
                status TEXT NOT NULL,
                error TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(task_id) REFERENCES agent_tasks(id) ON DELETE CASCADE
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_agent_task_events_task_step
            ON agent_task_events (task_id, step_index, id)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_approvals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                tool_name TEXT NOT NULL,
                tool_input_json TEXT NOT NULL,
                risk_level TEXT NOT NULL,
                reason TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT,
                decided_at TEXT,
                FOREIGN KEY(task_id) REFERENCES agent_tasks(id) ON DELETE CASCADE
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_agent_approvals_task_status
            ON agent_approvals (task_id, status, id)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_agent_approvals_status_id
            ON agent_approvals (status, id)
            """
        )
        _ensure_memory_time_schema(connection)
        connection.execute(
            """CREATE TABLE IF NOT EXISTS archived_messages (
                id INTEGER PRIMARY KEY,
                session_key TEXT NOT NULL,
                message_type TEXT NOT NULL,
                user_id TEXT NOT NULL,
                group_id TEXT,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                occurred_at TEXT,
                time_kind TEXT
            )"""
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_archived_messages_session_id ON archived_messages (session_key, id)"
        )
        connection.execute(
            """CREATE VIEW IF NOT EXISTS chat_history AS
               SELECT id, session_key, message_type, role, content, created_at, occurred_at FROM messages
               UNION ALL
               SELECT id, session_key, message_type, role, content, created_at, occurred_at FROM archived_messages"""
        )
        _ensure_reliability_event_schema(connection)
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_reliability_event_buckets_window
            ON reliability_event_buckets (last_seen_at, component, operation)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_reliability_event_buckets_runtime
            ON reliability_event_buckets (runtime_id, component, operation, code)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO schema_meta (key, value)
            VALUES ('schema_version', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (SCHEMA_VERSION,),
        )
