"""Start the local Flask workspace with python3 app.py."""

import sqlite3

from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from modules.event_store import connect_db, initialize_database
from modules.findings import findings_api
from modules.investigation_review import start_review
from modules.model_client import ai_provider
from modules.paths import UPLOAD_ROOT
from modules.pins import pins_api
from routes.evidence import MAX_UPLOAD_BYTES, evidence_api
from routes.previews import previews_api
from routes.review import review_api
from routes.timeline import timeline_api


app = Flask(__name__)
for blueprint in (evidence_api, previews_api, timeline_api, findings_api, pins_api, review_api):
    app.register_blueprint(blueprint)

# Multipart headers count toward Flask's request limit. The upload handler also
# enforces the evidence byte limit while hashing the incoming stream.
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES + 1024 * 1024
UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
initialize_database()


# A WSGI server can preload this module before forking. Start background work
# inside the serving process when its first request arrives.
@app.before_request
def ensure_review_running():
    start_review()


@app.get("/")
def index():
    return render_template("index.html", cloud_ai=ai_provider() == "openai")


@app.get("/api/workspace")
def workspace_overview():
    with connect_db() as connection:
        # Read counts and job rows from one snapshot while the worker updates its queue.
        connection.execute("BEGIN")
        counts = connection.execute("""
            SELECT (SELECT COUNT(*) FROM evidence) AS evidence,
                   (SELECT COUNT(*) FROM events) AS events,
                   (SELECT COUNT(*) FROM processing_runs
                    WHERE source = 'plaso' AND status IN ('queued', 'running')) AS active_jobs,
                   (SELECT COUNT(*) FROM findings WHERE approved_at IS NULL) AS drafts,
                   (SELECT COUNT(*) FROM findings WHERE approved_at IS NOT NULL) AS approved
        """).fetchone()
        jobs = connection.execute("""
            SELECT processing_runs.id, evidence.id AS evidence_id, evidence.filename,
                   processing_runs.status, processing_runs.started_at,
                   processing_runs.events_inserted, processing_runs.error
            FROM processing_runs JOIN evidence ON processing_runs.evidence_id = evidence.id
            WHERE source = 'plaso'
            ORDER BY status NOT IN ('queued', 'running'), started_at DESC, processing_runs.id
            LIMIT 8
        """).fetchall()
    return jsonify({"counts": dict(counts), "jobs": [dict(job) for job in jobs]})


@app.errorhandler(HTTPException)
def format_api_error(error):
    if not request.path.startswith("/api/"):
        return error
    response = error.get_response()
    response.set_data(app.json.dumps({"error": error.description}))
    response.mimetype = "application/json"
    return response


@app.errorhandler(sqlite3.OperationalError)
def database_error(error):
    code = getattr(error, "sqlite_errorcode", 0) & 0xff
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return jsonify({"error": "The database is busy. Retry in a few seconds."}), 503, {"Retry-After": "3"}
    app.logger.exception("Database operation failed")
    return jsonify({"error": "The database operation failed. Check the Flask log."}), 500


@app.errorhandler(RequestEntityTooLarge)
def file_too_large(error):
    return jsonify({
        "error": "File exceeds the 100 MiB upload limit."
    }), 413


if __name__ == "__main__":
    start_review()
    app.run(host="127.0.0.1", port=5000, debug=False)
