"""Validate timeline filters and expose stored events and artifact records."""

import sqlite3
from datetime import date

from flask import Blueprint, current_app, jsonify, request

from modules.artifacts import examine_artifact, list_sources
from modules.event_store import get_event_count, get_event_details, get_events, get_timeline_page


timeline_api = Blueprint("timeline", __name__)


@timeline_api.get("/api/events")
def list_events():
    try:
        limit = min(
            max(int(request.args.get("limit", 100)), 1),
            1000
        )
    except ValueError:
        return jsonify({"error": "Invalid limit."}), 400

    try:
        events = get_events(limit=limit)
        return jsonify(events)
    except sqlite3.OperationalError:
        current_app.logger.exception("Could not retrieve timeline events")
        return jsonify({
            "error": "Timeline database is not initialized."
        }), 503


@timeline_api.get("/api/events/count")
def count_events():
    try:
        return jsonify({
            "count": get_event_count()
        })
    except sqlite3.OperationalError:
        return jsonify({
            "error": "Timeline database is not initialized."
        }), 503


@timeline_api.get("/api/artifacts")
def artifact_sources():
    evidence_id = request.args.get("evidence_id") or None
    result = list_sources(evidence_id, request.args.get("q", "").strip())
    if result is None:
        return jsonify({"error": "Evidence not found."}), 404
    return jsonify(result)


@timeline_api.get("/api/artifacts/<int:source_id>")
def artifact_source(source_id):
    try:
        page = max(1, int(request.args.get("page", 1)))
        line = int(request.args.get("line", 0))
        if not 0 <= line <= 2**31 - 1:
            raise ValueError
    except ValueError:
        return jsonify({"error": "Invalid artifact page or line."}), 400
    if source_id > 2**63 - 1:
        return jsonify({"error": "Artifact source not found."}), 404
    result = examine_artifact(request.args.get("evidence_id") or None, source_id,
                              request.args.get("q", "").strip(), page,
                              exact=request.args.get("exact") == "1", line=line,
                              digest=request.args.get("sha256"))
    if result is None:
        return jsonify({"error": "Artifact source or pinned record not found."}), 404
    return jsonify(result)


@timeline_api.get("/api/timeline")
def timeline_page():
    epoch = date(1970, 1, 1)
    micros_per_day = 86_400_000_000
    try:
        page = max(1, int(request.args.get("page", 1)))
        limit = min(100, max(1, int(request.args.get("limit", 50))))
        snapshot = request.args.get("snapshot")
        if snapshot is not None:
            snapshot = int(snapshot)
            if not 0 <= snapshot <= 2**63 - 1:
                raise ValueError
        locate = request.args.get("locate")
        if locate is not None:
            locate = int(locate)
            if not 1 <= locate < 2**63:
                raise ValueError
        from_date = request.args.get("from")
        through_date = request.args.get("through")
        since = (date.fromisoformat(from_date) - epoch).days if from_date else None
        through = (date.fromisoformat(through_date) - epoch).days if through_date else None
        if since is not None and through is not None and since > through:
            return jsonify({"error": "Start date must be on or before the end date."}), 400
    except ValueError:
        return jsonify({"error": "Invalid timeline page, snapshot, or date."}), 400

    # The UI includes both endpoint days. SQLite compares integer microseconds
    # against an exclusive upper bound at midnight after the final day.
    return jsonify(get_timeline_page(
        page=page, limit=limit, snapshot=snapshot, locate_event=locate,
        query=request.args.get("q", "").strip(),
        event_type=request.args.get("type") or None,
        evidence_id=request.args.get("evidence_id") or None,
        since=since * micros_per_day if since is not None else None,
        before=(through + 1) * micros_per_day if through is not None else None,
        newest_first=request.args.get("order") == "newest",
        include_activity=request.args.get("activity") == "1",
    ))


@timeline_api.get("/api/events/<int:event_id>")
def event_details(event_id):
    metadata = get_event_details(event_id) if event_id <= 2**63 - 1 else None
    if metadata is None:
        return jsonify({"error": "Event not found."}), 404
    return jsonify(metadata)
