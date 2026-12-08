"""Register local evidence, verify its baseline, and queue extraction jobs."""

import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from flask import Blueprint, current_app, jsonify, request
from werkzeug.exceptions import RequestEntityTooLarge

from modules.evidence_integrity import calculate_sha256
from modules.event_store import (
    EvidenceDeletionBlocked,
    connect_db,
    delete_evidence,
    enqueue_plaso,
    get_image_parts,
    record_integrity_check,
)
from modules.local_images import ImageIntegrityError, resolve_local_path, scan_image, validate_image_paths
from modules.paths import EVIDENCE_ROOT, PROJECT_ROOT, UPLOAD_ROOT


evidence_api = Blueprint("evidence", __name__)
MAX_UPLOAD_BYTES = 100 * 1024 * 1024


@evidence_api.get("/api/evidence")
def list_evidence():
    with connect_db() as connection:
        rows = connection.execute("""
            SELECT evidence.id, filename, sha256, size_bytes, registered_at,
                   (stored_path LIKE 'evidence/uploads/%' OR EXISTS (
                       SELECT 1 FROM evidence_image_parts WHERE evidence_id = evidence.id
                   )) AS processable,
                   (SELECT COUNT(*) FROM evidence_image_parts WHERE evidence_id = evidence.id) AS image_parts,
                   (SELECT status FROM integrity_checks
                    WHERE evidence_id = evidence.id ORDER BY id DESC LIMIT 1)
                    AS integrity_status,
                   job.id AS latest_job_id, job.status AS latest_job_status,
                   job.events_inserted, job.error AS job_error
            FROM evidence
            LEFT JOIN processing_runs AS job ON job.id = (
                SELECT id FROM processing_runs
                WHERE source = 'plaso' AND evidence_id = evidence.id
                ORDER BY started_at DESC, id DESC LIMIT 1
            )
            ORDER BY registered_at DESC, evidence.id
        """).fetchall()

    return jsonify([dict(row) for row in rows])


@evidence_api.delete("/api/evidence/<evidence_id>")
def remove_evidence(evidence_id):
    try:
        result = delete_evidence(evidence_id)
    except EvidenceDeletionBlocked as exc:
        return jsonify({"error": str(exc)}), 409
    if result is None:
        return jsonify({"error": "Evidence not found."}), 404
    return jsonify(result)


@evidence_api.post("/api/evidence")
def upload_evidence():
    uploaded = request.files.get("file")

    if uploaded is None or not uploaded.filename:
        return jsonify({"error": "No file selected."}), 400

    # Browsers can send a full Windows path. Use only its basename as display metadata.
    filename = uploaded.filename.replace("\\", "/").split("/")[-1]

    if filename in ("", ".", ".."):
        return jsonify({"error": "Invalid filename."}), 400

    evidence_id = uuid4().hex
    extension = "".join(Path(filename).suffixes)
    destination = UPLOAD_ROOT / f"{evidence_id}{extension}"
    temporary = UPLOAD_ROOT / f"{evidence_id}.part"

    try:
        # Count and hash while writing. Large uploads need only one pass over the bytes.
        digest = hashlib.sha256()
        size_bytes = 0
        with temporary.open("xb") as output:
            while chunk := uploaded.stream.read(1024 * 1024):
                size_bytes += len(chunk)
                if size_bytes > MAX_UPLOAD_BYTES:
                    raise RequestEntityTooLarge()
                output.write(chunk)
                digest.update(chunk)
        sha256 = digest.hexdigest()

        temporary.rename(destination)

        record = {
            "id": evidence_id,
            "filename": filename,
            "sha256": sha256,
            "size_bytes": size_bytes,
            "registered_at": datetime.now(timezone.utc).isoformat()
        }

        with connect_db() as connection:
            connection.execute("""
                INSERT INTO evidence (
                    id, filename, stored_path, sha256,
                    size_bytes, registered_at
                ) VALUES (?, ?, ?, ?, ?, ?)
            """, (
                evidence_id,
                filename,
                str(destination.relative_to(PROJECT_ROOT)),
                sha256,
                size_bytes,
                record["registered_at"]
            ))

        return jsonify(record), 201

    except RequestEntityTooLarge:
        temporary.unlink(missing_ok=True)
        raise
    except Exception as exc:
        temporary.unlink(missing_ok=True)
        destination.unlink(missing_ok=True)
        if isinstance(exc, sqlite3.OperationalError):
            raise
        current_app.logger.exception("Evidence registration failed")
        return jsonify({"error": "Evidence registration failed."}), 500


@evidence_api.post("/api/evidence/local-image")
def register_local_image():
    payload = request.get_json(silent=True)
    try:
        paths = validate_image_paths(payload.get("paths") if isinstance(payload, dict) else None)
        image_hash, parts = scan_image(paths)
    except ImageIntegrityError as exc:
        return jsonify({"error": str(exc)}), 404 if exc.status == "missing" else 409
    except (ValueError, RuntimeError) as exc:
        return jsonify({"error": str(exc)}), 400
    except OSError:
        current_app.logger.exception("Could not read local image")
        return jsonify({"error": "Could not read the local image."}), 422

    evidence_id = uuid4().hex
    size = sum(part["size_bytes"] for part in parts)
    registered_at = datetime.now(timezone.utc).isoformat()
    try:
        with connect_db() as connection:
            connection.execute("""
                INSERT INTO evidence (id, filename, stored_path, sha256, size_bytes, registered_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (evidence_id, paths[0].name, str(paths[0].relative_to(PROJECT_ROOT)),
                  image_hash, size, registered_at))
            connection.executemany("""
                INSERT INTO evidence_image_parts (evidence_id, position, path, size_bytes, sha256)
                VALUES (?, ?, ?, ?, ?)
            """, ((evidence_id, position, part["path"], part["size_bytes"], part["sha256"])
                  for position, part in enumerate(parts, start=1)))
    except sqlite3.IntegrityError:
        return jsonify({"error": "An image or segment is already registered at this path."}), 409
    return jsonify({"id": evidence_id, "sha256": image_hash, "image_parts": len(parts)}), 201


@evidence_api.post("/api/evidence/<evidence_id>/verify")
def verify_uploaded_evidence(evidence_id):
    with connect_db() as connection:
        record = connection.execute("""
            SELECT id, stored_path, sha256
            FROM evidence
            WHERE id = ?
        """, (evidence_id,)).fetchone()

    if record is None:
        return jsonify({"error": "Evidence not found."}), 404

    parts = get_image_parts(evidence_id)
    if parts:
        try:
            paths = [resolve_local_path(part["path"]) for part in parts]
            current_hash, _ = scan_image(paths, expected=parts)
        except ImageIntegrityError as exc:
            record_integrity_check(record, None, exc.status)
            return jsonify({"status": exc.status, "verified": False, "error": str(exc)}), (
                404 if exc.status == "missing" else 200
            )
        except (ValueError, RuntimeError):
            return jsonify({"error": "Invalid image path."}), 400
        except OSError:
            return jsonify({"error": "Could not read the local image."}), 422
    else:
        # The registry also contains sample files. Both sources live under the evidence root.
        evidence_path = (PROJECT_ROOT / record["stored_path"]).resolve()

        if not evidence_path.is_relative_to(EVIDENCE_ROOT.resolve()):
            return jsonify({"error": "Invalid evidence path."}), 400

        try:
            current_hash = calculate_sha256(evidence_path)
        except FileNotFoundError:
            record_integrity_check(record, None, "missing")
            return jsonify({"status": "missing", "verified": False}), 404
        except OSError:
            return jsonify({"error": "The evidence file could not be read."}), 422
    verified = current_hash == record["sha256"]
    status = "verified" if verified else "modified"
    record_integrity_check(record, current_hash, status)

    return jsonify({
        "status": status,
        "verified": verified,
        "original_hash": record["sha256"],
        "current_hash": current_hash
    })


@evidence_api.post("/api/evidence/<evidence_id>/process")
def process_evidence(evidence_id):
    with connect_db() as connection:
        record = connection.execute(
            "SELECT stored_path FROM evidence WHERE id = ?", (evidence_id,)
        ).fetchone()
    if record is None:
        return jsonify({"error": "Evidence not found."}), 404
    path = PROJECT_ROOT / record["stored_path"]
    if not get_image_parts(evidence_id) and not path.resolve().is_relative_to(UPLOAD_ROOT.resolve()):
        return jsonify({"error": "Plaso processing requires an uploaded file or a registered local image."}), 400
    job = enqueue_plaso(evidence_id)
    if job is None:
        return jsonify({"error": "Evidence not found."}), 404
    return jsonify({"job_id": job["id"], "status": job["status"]}), 202


@evidence_api.get("/api/plaso-jobs/<job_id>")
def plaso_job_status(job_id):
    with connect_db() as connection:
        job = connection.execute("""
            SELECT id AS job_id, evidence_id, status, events_inserted, error
            FROM processing_runs WHERE id = ? AND source = 'plaso'
        """, (job_id,)).fetchone()
    if job is None:
        return jsonify({"error": "Plaso job not found."}), 404
    return jsonify(dict(job))
