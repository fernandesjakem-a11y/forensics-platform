"""Workspace bookmarks for imported events and artifact records."""

from datetime import datetime, timezone

from flask import Blueprint, jsonify, request

from modules.artifacts import examine_artifact
from modules.event_store import connect_db
from modules.schema import SOURCE_PATH


pins_api = Blueprint("pins", __name__)


@pins_api.get("/api/pins")
def list_pins():
    with connect_db() as connection:
        if request.args.get("keys") == "1":
            rows = connection.execute("SELECT kind, event_id, line FROM workspace_pins")
            return jsonify([dict(row) for row in rows])
        rows = connection.execute(f"""
            SELECT workspace_pins.*, events.evidence_id, events.timestamp_utc,
                   evidence.filename AS evidence_name, {SOURCE_PATH} AS source_path
            FROM workspace_pins JOIN events ON events.id = workspace_pins.event_id
            LEFT JOIN evidence ON evidence.id = events.evidence_id
            ORDER BY workspace_pins.created_at DESC, workspace_pins.event_id DESC
        """).fetchall()
    return jsonify([dict(row) for row in rows])


@pins_api.route("/api/pins/<kind>/<int:event_id>/<int:line>", methods=["PUT", "PATCH", "DELETE"])
def change_pin(kind, event_id, line):
    if (kind not in {"event", "artifact"} or not 1 <= event_id <= 2**63 - 1
            or not 0 <= line <= 2**31 - 1 or (kind == "event" and line)):
        return jsonify({"error": "Invalid pin reference."}), 400

    if request.method == "PATCH":
        payload = request.get_json(silent=True)
        note = payload.get("note") if isinstance(payload, dict) else None
        if not isinstance(note, str) or len(note) > 4000:
            return jsonify({"error": "A pin note must be text of up to 4,000 characters."}), 400
        with connect_db() as connection:
            updated = connection.execute("""
                UPDATE workspace_pins SET note = ?
                WHERE kind = ? AND event_id = ? AND line = ?
            """, (note, kind, event_id, line))
        if not updated.rowcount:
            return jsonify({"error": "Pin not found."}), 404
        return jsonify({"note": note})

    if request.method == "DELETE":
        with connect_db() as connection:
            connection.execute("DELETE FROM workspace_pins WHERE kind = ? AND event_id = ? AND line = ?",
                               (kind, event_id, line))
        return jsonify({"pinned": False})

    payload = request.get_json(silent=True)
    if payload is None:
        payload = {}
    note = payload.get("note", "") if isinstance(payload, dict) else None
    if not isinstance(note, str) or len(note) > 4000:
        return jsonify({"error": "A pin note must be text of up to 4,000 characters."}), 400

    with connect_db() as connection:
        event = connection.execute("""
            SELECT evidence_id, description, event_type FROM events WHERE id = ?
        """, (event_id,)).fetchone()
    if event is None:
        return jsonify({"error": "Event or artifact source not found."}), 404

    # An event ID identifies an imported record. A sidecar line also needs its
    # digest so a saved pin resolves against the same file contents.
    digest = None
    label = event["description"] or event["event_type"] or f"Event #{event_id}"
    if kind == "artifact":
        if line:
            digest = payload.get("sha256")
            if not isinstance(digest, str) or len(digest) != 64:
                return jsonify({"error": "The artifact source hash is required."}), 400
        artifact = examine_artifact(event["evidence_id"], event_id, "", 1,
                                    exact=True, line=line, digest=digest)
        if not artifact or not artifact["records"]:
            return jsonify({"error": "This artifact record is no longer available."}), 404
        label = artifact["records"][0]["name"]
    with connect_db() as connection:
        inserted = connection.execute("""
            INSERT INTO workspace_pins (kind, event_id, line, sha256, label, created_at, note)
            SELECT ?, id, ?, ?, ?, ?, ? FROM events WHERE id = ?
            ON CONFLICT(kind, event_id, line) DO NOTHING
        """, (kind, line, digest, label[:500], datetime.now(timezone.utc).isoformat(), note, event_id))
        if not inserted.rowcount and not connection.execute(
            "SELECT 1 FROM events WHERE id = ?", (event_id,)
        ).fetchone():
            return jsonify({"error": "Event or artifact source not found."}), 404
    return jsonify({"pinned": True})
