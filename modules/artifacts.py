"""Read-only artifact views backed by imported evidence events."""

import hashlib
import json

from modules.event_store import connect_db
from modules.paths import EVIDENCE_ROOT, PROJECT_ROOT
from modules.schema import SOURCE_PATH


SOURCE_PARENT = "json_extract(raw_event_json, '$.pathspec.parent')"
RAW_METADATA = {
    "__container_type__", "__type__", "data_type", "date_time", "display_name",
    "key_path", "message", "parser", "pathspec", "sha256_hash", "timestamp",
    "timestamp_desc",
}


def ethereal_records(data):
    records = []
    for line_number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition(":")
        if separator and key.strip():
            records.append({
                "name": key.strip(),
                "fields": {"value": value.strip()},
                "line": line_number,
            })
    return records


def artifact_record(row):
    raw = json.loads(row["raw_event_json"])
    return {
        "name": raw.get("key_path") or row["event_type"] or "Event",
        "fields": {key: value for key, value in raw.items() if key not in RAW_METADATA},
        "summary": raw.get("message"),
        "timestamp": row["timestamp_utc"],
        "parser": row["parser"],
        "event_id": row["id"],
    }


def list_sources(evidence_id, query):
    with connect_db() as connection:
        if evidence_id is not None and not connection.execute(
            "SELECT 1 FROM evidence WHERE id = ?", (evidence_id,)
        ).fetchone():
            return None
        # One visible path can represent several volumes. Only the first 101
        # matching paths can contribute to the first 101 source groups.
        rows = connection.execute(f"""
            WITH paths AS (
                SELECT {SOURCE_PATH} AS path FROM events WHERE evidence_id IS ?
                  AND (? = '' OR INSTR(LOWER({SOURCE_PATH}), LOWER(?)) > 0)
                GROUP BY {SOURCE_PATH} ORDER BY path LIMIT 101
            )
            SELECT MIN(id) AS id, paths.path, COUNT(*) AS count
            FROM paths CROSS JOIN events
            WHERE evidence_id IS ? AND {SOURCE_PATH} IS paths.path
            GROUP BY paths.path, {SOURCE_PARENT}
            ORDER BY paths.path, id LIMIT 101
        """, (evidence_id, query, query, evidence_id)).fetchall()
    return {"sources": [dict(row) for row in rows[:100]], "more": len(rows) > 100}


def ethereal_sidecar(evidence, source_path, hashes):
    if not evidence or not source_path:
        return None
    filename = source_path.replace(chr(92), "/").lower().split("/")[-2:]
    if filename not in (["ethereal", "preferences"], ["ethereal", "recent"]):
        return None
    path = (PROJECT_ROOT / evidence["stored_path"]).parent / "extracted" / f"ethereal_{filename[-1]}"
    path = path.resolve()
    if not path.is_relative_to(EVIDENCE_ROOT.resolve()) or not path.is_file():
        return None
    try:
        with path.open("rb") as source:
            data = source.read(1024 * 1024 + 1)
    except OSError:
        return None
    if len(data) > 1024 * 1024:
        return None
    digest = hashlib.sha256(data).hexdigest()
    # The filename locates a candidate extraction. Its hash ties the parsed lines
    # to this imported artifact and permits stable line citations.
    if digest not in hashes:
        return None
    return str(path.relative_to(PROJECT_ROOT)), digest, ethereal_records(data)


def examine_artifact(evidence_id, source_id, query, page, *, exact=False, line=0, digest=None):
    with connect_db() as connection:
        source = connection.execute(f"""
            SELECT {SOURCE_PATH} AS path, {SOURCE_PARENT} AS parent
            FROM events WHERE id = ? AND evidence_id IS ?
        """, (source_id, evidence_id)).fetchone()
        if source is None:
            return None
        evidence = connection.execute(
            "SELECT stored_path FROM evidence WHERE id = ?", (evidence_id,)
        ).fetchone()
        # An identical path can occur on two volumes of one image. The parent
        # path specification distinguishes their records within the evidence scope.
        scope = f"evidence_id IS ? AND {SOURCE_PATH} IS ? AND {SOURCE_PARENT} IS ?"
        params = (evidence_id, source["path"], source["parent"])
        metadata = connection.execute(f"""
            SELECT DISTINCT plaso_sha256 FROM events
            WHERE {scope} AND plaso_sha256 IS NOT NULL
        """, params).fetchall()
        hashes = [row[0] for row in metadata]
        references = connection.execute(f"""
            SELECT id FROM events WHERE {scope} AND event_type = 'fs:stat' ORDER BY id LIMIT 10
        """, params).fetchall()
        sidecar = ethereal_sidecar(evidence, source["path"], hashes)
        result = {
            "path": None,
            "volume_path": source["path"],
            "sha256": hashes[0] if len(hashes) == 1 else None,
            "source_event_ids": [row[0] for row in references],
            "parser": "Imported Plaso events",
            "parser_version": None,
        }
        page_size = 25
        if line and (not sidecar or sidecar[1] != digest):
            return None
        if sidecar and (line or not exact):
            path, digest, records = sidecar
            if line:
                matching = [record for record in records if record["line"] == line]
            elif query:
                needle = query.casefold()
                matching = [
                    record for record in records
                    if needle in json.dumps(record, ensure_ascii=False).casefold()
                ]
            else:
                matching = records
            total = len(matching)
            page = min(page, max(1, (total + page_size - 1) // page_size))
            start = (page - 1) * page_size
            result.update(path=path, sha256=digest, parser="Ethereal configuration parser",
                          parser_version="1", records=matching[start:start + page_size])
        else:
            where = f"{scope} AND (? = '' OR INSTR(LOWER(raw_event_json), LOWER(?)) > 0)"
            search_params = (*params, query, query)
            if exact:
                where += " AND id = ?"
                search_params += (source_id,)
            total = connection.execute(f"SELECT COUNT(*) FROM events WHERE {where}", search_params).fetchone()[0]
            page = min(page, max(1, (total + page_size - 1) // page_size))
            rows = connection.execute(f"""
                SELECT id, event_type, parser, timestamp_utc, raw_event_json
                FROM events WHERE {where}
                ORDER BY event_type = 'fs:stat', id LIMIT ? OFFSET ?
            """, (*search_params, page_size, (page - 1) * page_size)).fetchall()
            result["records"] = [artifact_record(row) for row in rows]
    if line and total == 0:
        return None
    result.update(page=page, pages=max(1, (total + page_size - 1) // page_size), total=total)
    return result
