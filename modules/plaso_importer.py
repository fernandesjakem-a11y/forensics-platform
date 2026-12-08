"""Normalize Plaso JSON Lines and retain the complete source record for each event."""

import json
from datetime import datetime, timedelta, timezone

from modules.paths import PROJECT_ROOT


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class PlasoImportError(ValueError):
    """A malformed export record that prevents a reliable timeline import."""


def load_plaso_events(jsonl_path):
    return list(iter_plaso_events(jsonl_path))


def iter_plaso_events(jsonl_path):
    """Yield events one at a time to bound memory usage when importing large exports."""
    path = PROJECT_ROOT / jsonl_path

    with path.open("rb") as file:
        for line_number, line in enumerate(file, start=1):
            if not line.strip():
                continue

            try:
                raw_event = json.loads(line.decode("utf-8"))
            except (ValueError, RecursionError) as exc:
                raise PlasoImportError(f"Invalid JSON in Plaso output on line {line_number}.") from exc
            yield normalize_event(raw_event, line_number)


def normalize_event(raw_event, line_number):
    """Map a raw Plaso object to the event-store fields, preserving its original timestamp."""
    if not isinstance(raw_event, dict):
        raise PlasoImportError(f"Expected a Plaso event object on line {line_number}.")

    timestamp_us = raw_event.get("timestamp")
    timestamp_utc = None

    if timestamp_us is not None:
        # JSON booleans are Python int subclasses. Only numeric timestamps are meaningful.
        if type(timestamp_us) not in (int, float):
            raise PlasoImportError(f"Invalid Plaso timestamp on line {line_number}.")
        try:
            timestamp_utc = (EPOCH + timedelta(microseconds=timestamp_us)).isoformat()
        except (OverflowError, ValueError) as exc:
            raise PlasoImportError(f"Plaso timestamp is outside the supported range on line {line_number}.") from exc

    filename = raw_event.get("filename")
    if filename is not None and not isinstance(filename, str):
        raise PlasoImportError(f"Invalid Plaso filename on line {line_number}.")

    # Only /work paths describe case files mounted by the extractor. Other
    # filenames can identify files inside an image and retain their original form.
    relative_path = None
    if filename and filename.startswith("/work/"):
        relative_path = filename.removeprefix("/work/")

    return {
        "timestamp_utc": timestamp_utc,
        "original_timestamp": timestamp_us,
        "timestamp_unit": "microseconds",
        "timestamp_desc": raw_event.get("timestamp_desc"),
        "event_type": raw_event.get("data_type"),
        "source_tool": "Plaso",
        "parser": raw_event.get("parser"),
        "source_file": filename,
        "evidence_relative_path": relative_path,
        "description": raw_event.get("message"),
        "file_size": raw_event.get("file_size"),
        "plaso_sha256": raw_event.get("sha256_hash"),
        "raw_event": raw_event
    }
