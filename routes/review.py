"""Serve persisted leads, their source events, and markers for the visible timeline."""

from flask import Blueprint, jsonify, request

from modules.event_store import connect_db


review_api = Blueprint("review", __name__)
PAGE_SIZE = 5


@review_api.get("/api/investigation-review")
def investigation_review():
    try:
        page = int(request.args.get("page", 1))
        anchor = int(request.args["anchor"]) if "anchor" in request.args else None
        ids = [int(value) for value in request.args.getlist("event")]
        if (not 1 <= page <= 2**31 or len(ids) > 100 or
                any(not 1 <= i < 2**63 for i in ids + ([anchor] if anchor is not None else []))):
            raise ValueError
    except ValueError:
        return jsonify({"error": "Invalid investigation page or event reference."}), 400

    with connect_db() as db:
        db.execute("BEGIN")
        total = db.execute("SELECT COUNT(*) FROM investigation_leads").fetchone()[0]
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(page, pages)
        # Within a priority, surface model leads before rule-based leads. A marker
        # selects its lead directly even when the anchor falls on a later page.
        if anchor is None:
            records = db.execute("""SELECT * FROM investigation_leads
                ORDER BY priority, (origin='Local rule'), anchor_id DESC LIMIT ? OFFSET ?""",
                                 (PAGE_SIZE, (page - 1) * PAGE_SIZE)).fetchall()
        else:
            records = db.execute("SELECT * FROM investigation_leads WHERE anchor_id=?", (anchor,)).fetchall()
        leads = []
        for record in records:
            events = db.execute("""SELECT e.id, e.evidence_id, e.timestamp_utc, e.event_type,
                       substr(e.description, 1, 160) AS description, evidence.filename
                FROM lead_events l JOIN events e ON e.id=l.event_id
                LEFT JOIN evidence ON evidence.id=e.evidence_id WHERE l.anchor_id=?
                ORDER BY e.original_timestamp ASC NULLS LAST, e.id""", (record["anchor_id"],))
            leads.append({**dict(record), "events": [dict(event) for event in events]})
        markers = []
        if ids:
            placeholders = ",".join("?" for _ in ids)
            markers = [dict(row) for row in db.execute(f"""SELECT anchor_id, title, priority
                FROM investigation_leads WHERE anchor_id IN ({placeholders})""", ids)]
        progress = {r["reviewer"]: dict(r) for r in db.execute("SELECT * FROM review_progress")}
        latest = db.execute("SELECT coalesce(max(id), 0) FROM events").fetchone()[0]
    return jsonify(leads=leads, markers=markers, total=total, page=page, pages=pages,
                   rules_pending=progress["rules"]["last_id"] < latest,
                   has_events=bool(latest), model_status=progress["model"]["status"],
                   model_phase=progress["model"]["phase"], model_cursor=progress["model"]["last_id"],
                   model_pending=progress["model"]["last_id"] < latest,
                   skipped_batches=progress["model"]["skipped_batches"])
