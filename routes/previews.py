"""Serve bounded previews of registered files and indexed files inside disk images."""

import codecs
import hashlib
from io import BytesIO

from flask import Blueprint, jsonify, request, send_file

from modules.event_store import connect_db, get_image_parts
from modules.image_files import (
    ImageReadError,
    get_image_file,
    image_paths,
    list_image_files,
    read_from_verified_image,
    read_ntfs_file,
)
from modules.paths import EVIDENCE_ROOT, PROJECT_ROOT


previews_api = Blueprint("previews", __name__)
MAX_PREVIEW_BYTES = 20 * 1024 * 1024


@previews_api.get("/api/evidence/<evidence_id>/content")
def preview_evidence(evidence_id):
    with connect_db() as connection:
        record = connection.execute("""
            SELECT filename, stored_path, sha256 FROM evidence WHERE id = ?
        """, (evidence_id,)).fetchone()
    if record is None:
        return jsonify({"error": "Evidence not found."}), 404
    if get_image_parts(evidence_id):
        return jsonify({"error": "Disk images require a filesystem viewer."}), 415

    try:
        path = (PROJECT_ROOT / record["stored_path"]).resolve()
        if not path.is_relative_to(EVIDENCE_ROOT.resolve()):
            return jsonify({"error": "Invalid evidence path."}), 400
        if not path.is_file():
            return jsonify({"error": "Evidence file is missing."}), 404
        with path.open("rb") as source:
            data = source.read(MAX_PREVIEW_BYTES + 1)
    except FileNotFoundError:
        return jsonify({"error": "Evidence file is missing."}), 404
    except (OSError, RuntimeError):
        return jsonify({"error": "The evidence file could not be read."}), 422

    if len(data) > MAX_PREVIEW_BYTES:
        return jsonify({"error": "Previews are limited to files of 20 MiB or less."}), 413
    if hashlib.sha256(data).hexdigest() != record["sha256"]:
        return jsonify({"error": "The file no longer matches its registered SHA-256."}), 409

    return render_file_preview(record["filename"], data)


def preview_media_type(data):
    for signature, mime in (
        (b"%PDF-", "application/pdf"), (b"\x89PNG\r\n\x1a\n", "image/png"),
        (b"\xff\xd8\xff", "image/jpeg"), (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif"),
        (b"BM", "image/bmp"),
    ):
        if data.startswith(signature):
            return mime
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def render_file_preview(filename, data, *, verification="file"):
    mime = preview_media_type(data)
    if mime:
        response = send_file(BytesIO(data), mimetype=mime, download_name=filename)
        response.headers["X-Content-Type-Options"] = "nosniff"
    else:
        text_limit = 1024 * 1024
        truncated = len(data) > text_limit
        encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        # The byte limit can split a character. The incremental decoder withholds
        # its incomplete suffix when there are more bytes in the original file.
        try:
            content = codecs.getincrementaldecoder(encoding)().decode(data[:text_limit], final=not truncated)
        except UnicodeDecodeError:
            content = None
        is_text = content is not None and all(
            ord(char) >= 32 or char in "\t\r\n\f" for char in content
        )
        if is_text:
            response = jsonify({"filename": filename, "content": content,
                                "truncated": truncated, "size": len(data)})
        else:
            response = jsonify({
                "filename": filename, "hex": data[:4096].hex(), "size": len(data),
            })
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Evidence-Verification"] = verification
    return response


@previews_api.get("/api/evidence/<evidence_id>/files")
def image_files(evidence_id):
    if not get_image_parts(evidence_id):
        return jsonify({"error": "Registered disk image not found."}), 404
    try:
        page = int(request.args.get("page", 1))
        if not 1 <= page <= 1_000_000:
            raise ValueError
    except ValueError:
        return jsonify({"error": "Invalid file page."}), 400
    return jsonify(list_image_files(evidence_id, request.args.get("q", "").strip(), page))


@previews_api.get("/api/evidence/<evidence_id>/files/<int:event_id>/content")
def preview_image_file(evidence_id, event_id):
    parts = get_image_parts(evidence_id)
    record = get_image_file(evidence_id, event_id) if parts and event_id <= 2**63 - 1 else None
    if record is None:
        return jsonify({"error": "Indexed image file not found."}), 404
    if record["file_size"] is not None and record["file_size"] > MAX_PREVIEW_BYTES:
        return jsonify({"error": "This file exceeds the preview size limit."}), 413
    file_hash = record["plaso_sha256"]
    try:
        paths = image_paths(parts)
        # A recorded file hash authenticates the recovered bytes directly. Otherwise
        # verify the enclosing image and check for changes across extraction.
        if file_hash:
            data = read_ntfs_file(paths, record, MAX_PREVIEW_BYTES)
        else:
            with connect_db() as connection:
                image_row = connection.execute(
                    "SELECT sha256 FROM evidence WHERE id = ?", (evidence_id,)
                ).fetchone()
            if image_row is None:
                return jsonify({"error": "Registered disk image not found."}), 404
            data = read_from_verified_image(paths, parts, image_row["sha256"], record, MAX_PREVIEW_BYTES)
    except ImageReadError as exc:
        return jsonify({"error": str(exc)}), 422
    if file_hash and hashlib.sha256(data).hexdigest() != file_hash:
        return jsonify({"error": "The recovered file differs from its recorded SHA-256."}), 409
    filename = record["source_file"].replace(chr(92), "/").rsplit("/", 1)[-1]
    return render_file_preview(filename, data, verification="file" if file_hash else "image")
