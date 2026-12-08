"""Persist evidence, processing runs, and the timeline derived from each import."""

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

from modules.paths import PROJECT_ROOT
from modules.schema import upgrade_schema


DATABASE_PATH = PROJECT_ROOT / "database" / "forensics.db"


@contextmanager
def connect_db(*, timeout=5):
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(DATABASE_PATH, timeout=timeout)
    connection.row_factory = sqlite3.Row

    # sqlite3 commits or rolls back on context exit. Close explicitly to release
    # read snapshots as well as file handles after each API request or worker step.
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize_database():
    with connect_db(timeout=60) as connection:
        upgrade_schema(connection, PROJECT_ROOT / "database" / "evidence_manifest.json")


def get_image_parts(evidence_id):
    with connect_db() as connection:
        return connection.execute("""
            SELECT path, size_bytes, sha256 FROM evidence_image_parts
            WHERE evidence_id = ? ORDER BY position
        """, (evidence_id,)).fetchall()


class EvidenceDeletionBlocked(Exception):
    pass


def delete_evidence(evidence_id):
    """Remove an evidence registration and its derived database records."""
    with connect_db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if not connection.execute("SELECT 1 FROM evidence WHERE id = ?", (evidence_id,)).fetchone():
            return None
        if connection.execute("""
            SELECT 1 FROM processing_runs
            WHERE evidence_id = ? AND status IN ('queued', 'running') LIMIT 1
        """, (evidence_id,)).fetchone():
            raise EvidenceDeletionBlocked("This evidence has a queued or running job.")
        findings = connection.execute("""
            SELECT DISTINCT findings.title
            FROM findings JOIN finding_citations ON finding_citations.finding_id = findings.id
            LEFT JOIN events ON events.id = finding_citations.event_id
            WHERE finding_citations.evidence_id = ? OR events.evidence_id = ?
            ORDER BY findings.title LIMIT 4
        """, (evidence_id, evidence_id)).fetchall()
        if findings:
            titles = ", ".join(row["title"] for row in findings[:3])
            if len(findings) > 3:
                titles += ", and more"
            raise EvidenceDeletionBlocked(f"This evidence is cited by saved findings. Remove the citations from drafts or delete the findings first: {titles}")

        connection.execute("""
            DELETE FROM processing_run_events
            WHERE event_id IN (SELECT id FROM events WHERE evidence_id = ?)
               OR run_id IN (SELECT id FROM processing_runs WHERE evidence_id = ?)
        """, (evidence_id, evidence_id))
        event_count = connection.execute("DELETE FROM events WHERE evidence_id = ?", (evidence_id,)).rowcount
        run_count = connection.execute(
            "DELETE FROM processing_runs WHERE evidence_id = ?", (evidence_id,)
        ).rowcount
        connection.execute("DELETE FROM integrity_checks WHERE evidence_id = ?", (evidence_id,))
        connection.execute("DELETE FROM evidence_image_parts WHERE evidence_id = ?", (evidence_id,))
        connection.execute("DELETE FROM evidence WHERE id = ?", (evidence_id,))
        return {"events_removed": event_count, "runs_removed": run_count}


def enqueue_plaso(evidence_id):
    """Reuse the active job if concurrent requests submit the same evidence."""
    with connect_db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if not connection.execute("SELECT 1 FROM evidence WHERE id = ?", (evidence_id,)).fetchone():
            return None
        active = connection.execute("""
            SELECT id, status FROM processing_runs
            WHERE evidence_id = ? AND source = 'plaso' AND status IN ('queued', 'running')
            ORDER BY started_at DESC LIMIT 1
        """, (evidence_id,)).fetchone()
        if active:
            return dict(active)
        job_id = uuid4().hex
        connection.execute("""
            INSERT INTO processing_runs (id, evidence_id, source, started_at, status)
            VALUES (?, ?, 'plaso', ?, 'queued')
        """, (job_id, evidence_id, datetime.now(timezone.utc).isoformat()))
        return {"id": job_id, "status": "queued"}


def claim_plaso_job():
    with connect_db() as connection:
        if not connection.execute("""
            SELECT 1 FROM processing_runs WHERE source = 'plaso' AND status = 'queued' LIMIT 1
        """).fetchone():
            return None
        connection.execute("BEGIN IMMEDIATE")
        job = connection.execute("""
            SELECT id, evidence_id FROM processing_runs
            WHERE source = 'plaso' AND status = 'queued'
            ORDER BY started_at, id LIMIT 1
        """).fetchone()
        if job:
            connection.execute("UPDATE processing_runs SET status = 'running' WHERE id = ?", (job["id"],))
        return job


def record_integrity_check(record, observed_hash, status):
    with connect_db() as connection:
        connection.execute("""
            INSERT INTO integrity_checks
            (evidence_id, checked_at, expected_hash, observed_hash, status)
            SELECT id, ?, ?, ?, ? FROM evidence WHERE id = ?
        """, (datetime.now(timezone.utc).isoformat(), record["sha256"],
              observed_hash, status, record["id"]))


def start_run(run_id, source, evidence_id=None):
    with connect_db() as connection:
        connection.execute("""
            INSERT INTO processing_runs (id, evidence_id, source, started_at)
            VALUES (?, ?, ?, ?)
        """, (run_id, evidence_id, source, datetime.now(timezone.utc).isoformat()))


def fail_run_if_unfinished(run_id, error=None):
    with connect_db() as connection:
        connection.execute("""
            UPDATE processing_runs SET finished_at = ?, status = 'failed', error = ?
            WHERE id = ? AND status = 'running'
        """, (datetime.now(timezone.utc).isoformat(), error, run_id))


def store_events(events, *, evidence_id=None, run_id=None, evidence_by_path=None):
    """Insert events, link observations to this run, and commit its status atomically."""
    inserted = 0
    skipped = 0

    with connect_db() as connection:
        for event in events:
            # Existing cases use this exact JSON serialization for duplicate detection.
            raw_json = json.dumps(event["raw_event"], sort_keys=True)
            event_hash = hashlib.sha256(raw_json.encode("utf-8")).hexdigest()

            event_evidence_id = evidence_id
            if evidence_by_path is not None:
                event_evidence_id = evidence_by_path.get(event.get("evidence_relative_path"))

            cursor = connection.execute("""
                INSERT INTO events (
                    timestamp_utc,
                    original_timestamp,
                    timestamp_unit,
                    timestamp_desc,
                    event_type,
                    source_tool,
                    parser,
                    source_file,
                    evidence_relative_path,
                    description,
                    file_size,
                    plaso_sha256,
                    raw_event_json,
                    event_hash,
                    evidence_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(COALESCE(evidence_id, ''), event_hash) DO NOTHING
            """, (
                event.get("timestamp_utc"),
                event.get("original_timestamp"),
                event.get("timestamp_unit"),
                event.get("timestamp_desc"),
                event.get("event_type"),
                event.get("source_tool"),
                event.get("parser"),
                event.get("source_file"),
                event.get("evidence_relative_path"),
                event.get("description"),
                event.get("file_size"),
                event.get("plaso_sha256"),
                raw_json,
                event_hash,
                event_evidence_id
            ))

            if cursor.rowcount == 1:
                inserted += 1
                if run_id is not None:
                    # Only duplicates need a hash lookup. SQLite supplies each new ID.
                    connection.execute(
                        "INSERT INTO processing_run_events (run_id, event_id) VALUES (?, ?)",
                        (run_id, cursor.lastrowid),
                    )
                continue

            skipped += 1
            if run_id is not None:
                connection.execute("""
                    INSERT INTO processing_run_events (run_id, event_id)
                    SELECT ?, id FROM events
                    WHERE COALESCE(evidence_id, '') = COALESCE(?, '') AND event_hash = ?
                    ON CONFLICT(run_id, event_id) DO NOTHING
                """, (run_id, event_evidence_id, event_hash))

        if run_id is not None:
            connection.execute("""
                UPDATE processing_runs SET finished_at = ?, status = 'completed', events_inserted = ?
                WHERE id = ?
            """, (datetime.now(timezone.utc).isoformat(), inserted, run_id))

    return inserted, skipped


def get_event_count():
    with connect_db() as connection:
        result = connection.execute(
            "SELECT COUNT(*) FROM events"
        ).fetchone()

    return result[0]


def get_events(limit=20):
    with connect_db() as connection:
        rows = connection.execute("""
            SELECT *
            FROM events
            ORDER BY original_timestamp ASC NULLS LAST, id
            LIMIT ?
        """, (limit,)).fetchall()

    return [dict(row) for row in rows]


def get_timeline_page(*, page, limit, snapshot, query, event_type, evidence_id, since, before,
                      newest_first=False, include_activity=False, locate_event=None):
    with connect_db() as connection:
        connection.execute("BEGIN")
        # A page cursor carries the highest visible event ID across requests.
        latest_id = connection.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
        if snapshot is None:
            snapshot = latest_id
        snapshot_filter = "id <= ?" if snapshot < latest_id else "1"
        snapshot_params = [snapshot] if snapshot < latest_id else []
        filters = [snapshot_filter]
        parameters = list(snapshot_params)
        if query:
            connection.create_function("CASEFOLD", 1, str.casefold, deterministic=True)
            filters.append("""INSTR(CASEFOLD(
                COALESCE(description, '') || ' ' || COALESCE(source_file, '') || ' ' ||
                COALESCE(parser, '') || ' ' || COALESCE(event_type, '') || ' ' ||
                COALESCE(timestamp_desc, '')
            ), ?) > 0""")
            parameters.append(query.casefold())
        for column, value in (
            ("event_type = ?", event_type),
            ("evidence_id = ?", evidence_id),
            ("original_timestamp >= ?", since),
            ("original_timestamp < ?", before),
        ):
            if value is not None:
                filters.append(column)
                parameters.append(value)
        where = " AND ".join(filters)
        match_table = "events"
        if query:
            # Counts, the activity chart and the page all use the same text matches.
            connection.execute(f"""
                CREATE TEMP TABLE timeline_matches AS
                SELECT id, original_timestamp FROM events WHERE {where}
            """, parameters)
            match_table, where, parameters = "timeline_matches", "1", []
        timestamps = ", MIN(original_timestamp), MAX(original_timestamp)" if include_activity else ""
        summary = connection.execute(
            f"SELECT COUNT(*){timestamps} FROM {match_table} WHERE {where}", parameters
        ).fetchone()
        matching = summary[0]
        activity = (
            timeline_activity(connection, match_table, where, parameters, summary[1], summary[2])
            if include_activity else None
        )
        pages = max(1, (matching + limit - 1) // limit)
        page = min(page, pages)
        if locate_event is not None:
            # Opening a breadcrumb should reveal its surrounding rows as well as
            # the inspector. Use the same filters, tie-breaker and NULL ordering
            # as the page query, all within the same read snapshot.
            target = connection.execute(
                f"SELECT original_timestamp FROM {match_table} WHERE {where} AND id=?",
                [*parameters, locate_event],
            ).fetchone()
            if target is not None:
                compare = ">" if newest_first else "<"
                stamp = target[0]
                if stamp is None:
                    preceding = f"(original_timestamp IS NOT NULL OR id {compare} ?)"
                    bounds = [locate_event]
                else:
                    preceding = f"(original_timestamp {compare} ? OR (original_timestamp = ? AND id {compare} ?))"
                    bounds = [stamp, stamp, locate_event]
                rank = connection.execute(
                    f"SELECT COUNT(*) FROM {match_table} WHERE {where} AND {preceding}",
                    [*parameters, *bounds],
                ).fetchone()[0]
                page = rank // limit + 1
        order = "DESC" if newest_first else "ASC"
        rows = connection.execute(f"""
            SELECT events.id, timestamp_utc, event_type, description, parser, source_file, evidence_id
            FROM (
                SELECT id, original_timestamp FROM {match_table} WHERE {where}
                ORDER BY original_timestamp {order} NULLS LAST, id {order} LIMIT ? OFFSET ?
            ) AS page JOIN events ON events.id = page.id
            ORDER BY page.original_timestamp {order} NULLS LAST, page.id {order}
        """, [*parameters, limit, (page - 1) * limit]).fetchall()
        total = matching if len(filters) == 1 else connection.execute(
            f"SELECT COUNT(*) FROM events WHERE {snapshot_filter}", snapshot_params
        ).fetchone()[0]
        types = connection.execute(f"""
            SELECT DISTINCT event_type FROM events
            WHERE {snapshot_filter} AND event_type IS NOT NULL AND event_type != ''
            ORDER BY event_type
        """, snapshot_params).fetchall()
        evidence = connection.execute("""
            SELECT id, filename FROM evidence ORDER BY filename, id
        """).fetchall()

    return {
        "events": [dict(row) for row in rows],
        "page": page,
        "pages": pages,
        "limit": limit,
        "snapshot": snapshot,
        "matching": matching,
        "total": total,
        "event_types": [row[0] for row in types],
        "activity": activity,
        "evidence": [dict(row) for row in evidence],
    }


def timeline_activity(connection, match_table, where, parameters, earliest, latest):
    if earliest is None or latest is None:
        return []
    epoch = date(1970, 1, 1)
    micros_per_day = 86_400_000_000
    # Align up to 24 chart buckets to UTC days, including dates before the epoch.
    first_day, last_day = earliest // micros_per_day, latest // micros_per_day
    span = last_day - first_day + 1
    days_per_bucket = (span + 23) // 24
    counts = dict(connection.execute(f"""
        SELECT (original_timestamp - ?) / ? AS bucket, COUNT(*)
        FROM {match_table} WHERE {where} AND original_timestamp IS NOT NULL
        GROUP BY bucket
    """, [first_day * micros_per_day, days_per_bucket * micros_per_day, *parameters]))
    return [
        {
            "from": (epoch + timedelta(days=day)).isoformat(),
            "through": (epoch + timedelta(days=min(last_day, day + days_per_bucket - 1))).isoformat(),
            "count": counts.get(index, 0),
        }
        for index, day in enumerate(range(first_day, last_day + 1, days_per_bucket))
    ]


def get_event_details(event_id):
    with connect_db() as connection:
        row = connection.execute(
            "SELECT raw_event_json FROM events WHERE id = ?", (event_id,)
        ).fetchone()
    return json.loads(row[0]) if row is not None else None
