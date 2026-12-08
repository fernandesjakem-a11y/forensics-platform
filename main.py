"""Verify the bundled evidence files and import their sample Plaso timeline."""

from uuid import uuid4

from modules.evidence_integrity import calculate_sha256
from modules.event_store import (
    connect_db,
    fail_run_if_unfinished,
    get_event_count,
    initialize_database,
    record_integrity_check,
    start_run,
    store_events,
)
from modules.paths import EVIDENCE_ROOT, PROJECT_ROOT
from modules.plaso_importer import load_plaso_events


SAMPLE_EXPORT = "reports/plaso_test.jsonl"
SAMPLE_DIRECTORY = "evidence/plaso_test"


def verify_sample_sources(events):
    """Return source-to-evidence IDs only if every referenced file passes verification."""
    verified = {}
    failed = False
    # Multiple timeline events can describe one file. Verify and audit it once.
    sources = dict.fromkeys(event["evidence_relative_path"] for event in events)
    with connect_db() as connection:
        for source in sources:
            # Plaso also emits a directory metadata event. It has no file hash.
            if source == SAMPLE_DIRECTORY and (PROJECT_ROOT / SAMPLE_DIRECTORY).is_dir():
                continue
            record = connection.execute(
                "SELECT id, sha256 FROM evidence WHERE stored_path = ?", (source,)
            ).fetchone()
            if record is None:
                print(f"[FAILED] Source has no registered hash: {source}")
                failed = True
                continue

            path = (PROJECT_ROOT / source).resolve()
            if not path.is_relative_to(EVIDENCE_ROOT.resolve()):
                print(f"[FAILED] Invalid evidence path: {source}")
                failed = True
                continue
            try:
                observed_hash = calculate_sha256(path)
            except FileNotFoundError:
                observed_hash = None
                status = "missing"
            else:
                status = "verified" if observed_hash == record["sha256"] else "modified"
            record_integrity_check(record, observed_hash, status)
            print(f"[{status.upper()}] {source}")
            if status == "verified":
                verified[source] = record["id"]
            else:
                failed = True
    return {} if failed else verified


def main():
    # Keep the parsed sample so verification and insertion use the same records.
    events = load_plaso_events(SAMPLE_EXPORT)
    initialize_database()
    verified_sources = verify_sample_sources(events)
    if not verified_sources:
        print("Import blocked because evidence verification did not pass.")
        return 1

    run_id = uuid4().hex
    start_run(run_id, SAMPLE_EXPORT)
    try:
        inserted, skipped = store_events(events, run_id=run_id, evidence_by_path=verified_sources)
    finally:
        # A successful import marks itself complete in the event transaction.
        fail_run_if_unfinished(run_id)
    print(f"Inserted {inserted} events, skipped {skipped} duplicates, {get_event_count()} total.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
