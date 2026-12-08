"""SQLite schema creation and ordered migrations for existing case databases."""

import json
from uuid import uuid4

# Keep the browse predicates identical to their SQLite expression and partial indexes.
SOURCE_PATH = """COALESCE(NULLIF(json_extract(raw_event_json, '$.pathspec.location'), ''),
                          NULLIF(source_file, ''))"""
INDEXED_FILE = """event_type = 'fs:stat' AND source_file IS NOT NULL
    AND json_extract(raw_event_json, '$.file_entry_type') = 'file'
    AND json_extract(raw_event_json, '$.is_allocated') = 1"""


def create_initial_schema(connection, manifest_path):
    """Seed evidence baselines and attach any unversioned events to their source paths."""
    connection.execute("""
        CREATE TABLE IF NOT EXISTS evidence (
            id TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            stored_path TEXT NOT NULL UNIQUE,
            sha256 TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            registered_at TEXT NOT NULL
        )
    """)
    if manifest_path.is_file():
        with manifest_path.open(encoding="utf-8") as manifest_file:
            manifest = json.load(manifest_file)
        connection.executemany("""
            INSERT INTO evidence VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(stored_path) DO NOTHING
        """, (
            (uuid4().hex, entry["filename"], entry["path"], entry["sha256"],
             entry["size_bytes"], entry["registered_at"])
            for entry in manifest["evidence"]
        ))

    legacy_events = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'events'"
    ).fetchone()
    if legacy_events:
        connection.execute("ALTER TABLE events RENAME TO legacy_events")
    connection.execute("""
        CREATE TABLE events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp_utc TEXT,
            original_timestamp INTEGER,
            timestamp_unit TEXT,
            timestamp_desc TEXT,
            event_type TEXT,
            source_tool TEXT,
            parser TEXT,
            source_file TEXT,
            evidence_relative_path TEXT,
            description TEXT,
            file_size INTEGER,
            plaso_sha256 TEXT,
            raw_event_json TEXT NOT NULL,
            event_hash TEXT NOT NULL,
            evidence_id TEXT REFERENCES evidence(id)
        )
    """)

    if legacy_events:
        connection.execute("""
            INSERT INTO events
            SELECT legacy_events.*, evidence.id
            FROM legacy_events
            LEFT JOIN evidence ON evidence.stored_path = legacy_events.evidence_relative_path
        """)
        connection.execute("DROP TABLE legacy_events")

    connection.execute("CREATE INDEX idx_events_timestamp ON events(timestamp_utc)")
    connection.execute("CREATE INDEX idx_events_source_file ON events(source_file)")
    connection.execute("""
        CREATE UNIQUE INDEX idx_events_evidence_hash
        ON events(COALESCE(evidence_id, ''), event_hash)
    """)
    connection.execute("""
        CREATE TABLE processing_runs (
            id TEXT PRIMARY KEY,
            evidence_id TEXT REFERENCES evidence(id),
            source TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT NOT NULL DEFAULT 'running'
        )
    """)
    connection.execute("""
        CREATE TABLE processing_run_events (
            run_id TEXT NOT NULL REFERENCES processing_runs(id),
            event_id INTEGER NOT NULL REFERENCES events(id),
            PRIMARY KEY (run_id, event_id)
        )
    """)
    connection.execute("""
        CREATE TABLE integrity_checks (
            id INTEGER PRIMARY KEY,
            evidence_id TEXT NOT NULL REFERENCES evidence(id),
            checked_at TEXT NOT NULL,
            expected_hash TEXT NOT NULL,
            observed_hash TEXT,
            status TEXT NOT NULL
        )
    """)
    connection.execute("CREATE INDEX idx_integrity_evidence ON integrity_checks(evidence_id, id)")


def migrate_processing_queue(connection):
    connection.execute("ALTER TABLE processing_runs ADD COLUMN error TEXT")
    connection.execute("ALTER TABLE processing_runs ADD COLUMN events_inserted INTEGER")
    connection.execute("""
        CREATE INDEX idx_processing_queue ON processing_runs(source, status, started_at)
    """)
    connection.execute("""
        CREATE INDEX idx_processing_evidence ON processing_runs(evidence_id, started_at)
    """)
    connection.execute("PRAGMA user_version = 2")


def migrate_timeline_index(connection):
    connection.execute("""
        CREATE INDEX idx_events_chronology
        ON events(original_timestamp IS NULL, original_timestamp, id)
    """)
    connection.execute("PRAGMA user_version = 3")


def migrate_local_images(connection):
    connection.execute("""
        CREATE TABLE evidence_image_parts (
            evidence_id TEXT NOT NULL REFERENCES evidence(id),
            position INTEGER NOT NULL,
            path TEXT NOT NULL UNIQUE,
            size_bytes INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            PRIMARY KEY (evidence_id, position)
        )
    """)
    connection.execute("PRAGMA user_version = 4")


def migrate_findings(connection):
    connection.execute("""
        CREATE TABLE findings (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            observation TEXT NOT NULL,
            hypothesis TEXT NOT NULL,
            model TEXT,
            created_at TEXT NOT NULL,
            approved_at TEXT
        )
    """)
    connection.execute("""
        CREATE TABLE finding_citations (
            finding_id TEXT NOT NULL REFERENCES findings(id),
            position INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('event', 'evidence', 'image_file')),
            event_id INTEGER REFERENCES events(id),
            evidence_id TEXT REFERENCES evidence(id),
            label TEXT NOT NULL,
            PRIMARY KEY (finding_id, position)
        )
    """)
    connection.execute("PRAGMA user_version = 5")


def migrate_evidence_deletion_indexes(connection):
    connection.execute("CREATE INDEX idx_events_evidence ON events(evidence_id)")
    connection.execute("CREATE INDEX idx_run_events_event ON processing_run_events(event_id)")
    connection.execute("CREATE INDEX idx_finding_citations_event ON finding_citations(event_id)")
    connection.execute("CREATE INDEX idx_finding_citations_evidence ON finding_citations(evidence_id)")
    connection.execute("PRAGMA user_version = 6")


def migrate_workspace_pins(connection):
    connection.execute("""
        CREATE TABLE workspace_pins (
            kind TEXT NOT NULL CHECK (kind IN ('event', 'artifact')),
            event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
            line INTEGER NOT NULL DEFAULT 0,
            sha256 TEXT,
            label TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (kind, event_id, line),
            CHECK ((line = 0 AND sha256 IS NULL) OR
                   (kind = 'artifact' AND line > 0 AND sha256 IS NOT NULL))
        )
    """)
    connection.execute("CREATE INDEX idx_workspace_pins_event ON workspace_pins(event_id)")
    connection.execute("PRAGMA user_version = 7")


def migrate_pin_notes(connection):
    connection.execute("ALTER TABLE workspace_pins ADD COLUMN note TEXT NOT NULL DEFAULT ''")
    connection.execute("PRAGMA user_version = 8")


def migrate_citation_origins(connection):
    connection.execute("""
        ALTER TABLE finding_citations ADD COLUMN origin TEXT
        CHECK (origin IS NULL OR (kind = 'event' AND origin = 'artifact'))
    """)
    connection.execute("PRAGMA user_version = 9")


def migrate_browse_indexes(connection):
    connection.execute(f"CREATE INDEX idx_events_artifact_path ON events(evidence_id, {SOURCE_PATH})")
    connection.execute(f"""
        CREATE INDEX idx_events_image_path ON events(evidence_id, source_file) WHERE {INDEXED_FILE}
    """)
    connection.execute("DROP INDEX idx_events_chronology")
    connection.execute("CREATE INDEX idx_events_time ON events(original_timestamp)")
    connection.execute("DROP INDEX idx_events_evidence")
    connection.execute("CREATE INDEX idx_events_evidence_time ON events(evidence_id, original_timestamp)")
    connection.execute("CREATE INDEX idx_events_type_time ON events(event_type, original_timestamp)")
    connection.execute("PRAGMA user_version = 10")


def migrate_investigation_review(connection):
    # Source events own all derived annotations. Deleting evidence removes its
    # markers and breadcrumbs through the existing event deletion transaction.
    connection.execute("""
        CREATE TABLE review_progress (
            reviewer TEXT PRIMARY KEY,
            last_id INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT '',
            phase TEXT NOT NULL DEFAULT 'starting',
            skipped_batches INTEGER NOT NULL DEFAULT 0
        )
    """)
    connection.executemany("INSERT INTO review_progress (reviewer) VALUES (?)",
                           [("rules",), ("model",)])
    connection.execute("""
        CREATE TABLE investigation_leads (
            anchor_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
            priority TEXT NOT NULL CHECK (priority IN ('critical','review')),
            origin TEXT NOT NULL,
            title TEXT NOT NULL,
            observation TEXT NOT NULL,
            hypothesis TEXT NOT NULL,
            next_check TEXT NOT NULL
        )
    """)
    connection.execute("""
        CREATE TABLE lead_events (
            anchor_id INTEGER NOT NULL REFERENCES investigation_leads(anchor_id) ON DELETE CASCADE,
            event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
            PRIMARY KEY (anchor_id, event_id)
        )
    """)
    connection.execute("CREATE INDEX idx_lead_event ON lead_events(event_id)")
    connection.execute("CREATE INDEX idx_leads_priority ON investigation_leads(priority, (origin='Local rule'), anchor_id DESC)")
    connection.execute("PRAGMA user_version = 11")


# Starting with schema version 1, apply one migration per version increment.
# A new or unversioned database first creates the base tables from the manifest.
MIGRATIONS = (
    migrate_processing_queue,
    migrate_timeline_index,
    migrate_local_images,
    migrate_findings,
    migrate_evidence_deletion_indexes,
    migrate_workspace_pins,
    migrate_pin_notes,
    migrate_citation_origins,
    migrate_browse_indexes,
    migrate_investigation_review,
)
SCHEMA_VERSION = 1 + len(MIGRATIONS)


def upgrade_schema(connection, manifest_path):
    """Serialize startup migrations across Flask and worker processes in one transaction."""
    connection.execute("PRAGMA journal_mode = WAL")
    if connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION:
        return

    # A second process may have finished upgrading while we waited for the lock.
    connection.execute("BEGIN IMMEDIATE")
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if not 0 <= version <= SCHEMA_VERSION:
        raise RuntimeError(f"Unsupported database schema version: {version}")
    if version == 0:
        create_initial_schema(connection, manifest_path)
        version = 1
    for migrate in MIGRATIONS[version - 1:]:
        migrate(connection)
