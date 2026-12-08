"""Browse indexed disk-image files and read NTFS file bytes without mounting."""

import json
import os
import selectors
import subprocess
import time

from modules.event_store import connect_db
from modules.local_images import ImageIntegrityError, file_version, resolve_local_path, scan_image
from modules.schema import INDEXED_FILE


class ImageReadError(Exception):
    pass


FILE_EVENTS = f"evidence_id = ? AND {INDEXED_FILE}"


def list_image_files(evidence_id, query, page):
    offset = (page - 1) * 50
    with connect_db() as connection:
        rows = connection.execute(f"""
            WITH paths AS (
                SELECT source_file AS path FROM events WHERE {FILE_EVENTS}
                  AND (? = '' OR INSTR(LOWER(source_file), LOWER(?)) > 0)
                GROUP BY source_file ORDER BY source_file LIMIT ?
            )
            SELECT MIN(id) AS id, paths.path, MAX(file_size) AS size
            FROM paths CROSS JOIN events INDEXED BY idx_events_image_path
            WHERE {FILE_EVENTS} AND source_file = paths.path
            GROUP BY paths.path, json_extract(raw_event_json, '$.pathspec')
            ORDER BY paths.path, id LIMIT 51 OFFSET ?
        """, (evidence_id, query, query, offset + 51, evidence_id, offset)).fetchall()
    return {"files": [dict(row) for row in rows[:50]], "has_next": len(rows) > 50}


def get_image_file(evidence_id, event_id):
    with connect_db() as connection:
        row = connection.execute(f"""
            SELECT source_file, file_size, plaso_sha256, raw_event_json
            FROM events WHERE {FILE_EVENTS} AND id = ?
        """, (evidence_id, event_id)).fetchone()
    return row


def image_paths(parts):
    try:
        paths = [resolve_local_path(part["path"]) for part in parts]
        if any(not path.is_file() for path in paths):
            raise ImageReadError("An image part is missing.")
        return paths
    except (OSError, ValueError, RuntimeError) as exc:
        raise ImageReadError("The image path could not be read.") from exc


def image_fingerprint(paths):
    try:
        return [file_version(path) for path in paths]
    except OSError as exc:
        raise ImageReadError("An image part became unavailable.") from exc


def read_from_verified_image(paths, parts, image_hash, record, limit):
    fingerprint = image_fingerprint(paths)
    try:
        digest, _ = scan_image(paths, expected=parts)
    except ImageIntegrityError as exc:
        raise ImageReadError(str(exc)) from exc
    except OSError as exc:
        raise ImageReadError("The image could not be verified.") from exc
    if digest != image_hash or image_fingerprint(paths) != fingerprint:
        raise ImageReadError("The image no longer matches its registered bytes.")
    data = read_ntfs_file(paths, record, limit)
    if image_fingerprint(paths) != fingerprint:
        raise ImageReadError("The image changed while the file was being read.")
    if record["file_size"] is not None and len(data) != record["file_size"]:
        raise ImageReadError("The recovered file size differs from the indexed size.")
    return data


def read_ntfs_file(paths, record, limit):
    raw = json.loads(record["raw_event_json"])
    pathspec = raw.get("pathspec") or {}
    parent = pathspec.get("parent") or {}
    entry = pathspec.get("mft_entry")
    name = record["source_file"].replace(chr(92), "/").rsplit("/", 1)[-1]
    if ":" in name:
        raise ImageReadError("Named NTFS data streams are unavailable for preview.")
    # Plaso stores byte offsets. icat expects whole sectors relative to the image.
    offset = parent.get("start_offset") if parent.get("type_indicator") == "TSK_PARTITION" else 0
    if (pathspec.get("type_indicator") != "NTFS" or type(entry) is not int or entry < 0
            or type(offset) is not int or offset < 0 or offset % 512
            or parent.get("type_indicator") not in {"TSK_PARTITION", "RAW", "OS"}):
        raise ImageReadError("This filesystem location is unavailable for preview.")
    try:
        command = ["icat", "-b", "512", "-o", str(offset // 512)]
        if len(paths) > 1:
            command.extend(["-i", "raw"])
        command.extend([*(str(path) for path in paths), str(entry)])
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            try:
                return read_bounded(process, limit)
            finally:
                if process.poll() is None:
                    process.kill()
    except FileNotFoundError as exc:
        raise ImageReadError("The Sleuth Kit tool icat is required for image previews.") from exc
    except (OSError, ValueError, RuntimeError) as exc:
        raise ImageReadError("The image file could not be read.") from exc


def read_bounded(process, limit):
    """Read one byte beyond the cap to detect overflow, sharing one deadline with exit."""
    deadline = time.monotonic() + 20
    data = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        while len(data) <= limit:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise ImageReadError("Reading the file from the image timed out.")
            chunk = os.read(process.stdout.fileno(), min(64 * 1024, limit + 1 - len(data)))
            if not chunk:
                try:
                    if process.wait(timeout=max(0, deadline - time.monotonic())):
                        raise ImageReadError("The filesystem tool could not read this file.")
                except subprocess.TimeoutExpired as exc:
                    raise ImageReadError("Reading the file from the image timed out.") from exc
                return bytes(data)
            data.extend(chunk)
    raise ImageReadError("The file exceeds the preview size limit.")
