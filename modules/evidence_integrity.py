"""Hash evidence files and manage the manifest used to seed a new case database."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from modules.paths import PROJECT_ROOT


MANIFEST_PATH = PROJECT_ROOT / "database" / "evidence_manifest.json"


def calculate_sha256(file_path):
    """Calculate the SHA-256 hash of a file."""

    path = Path(file_path)

    if not path.is_file():
        raise FileNotFoundError(f"File not found: {path}")

    sha256 = hashlib.sha256()

    with path.open("rb") as file:
        while chunk := file.read(1024 * 1024):
            sha256.update(chunk)

    return sha256.hexdigest()


def load_manifest():
    """Load the existing evidence manifest."""

    with MANIFEST_PATH.open("r", encoding="utf-8") as file:
        return json.load(file)


def register_evidence(file_path):
    """Record a file's original hash in the evidence manifest."""

    path = (PROJECT_ROOT / file_path).resolve()

    if not path.is_file():
        raise FileNotFoundError(f"File not found: {path}")

    manifest = load_manifest()

    relative_path = str(path.relative_to(PROJECT_ROOT))

    # Prevent accidentally replacing an existing baseline.
    for record in manifest["evidence"]:
        if record["path"] == relative_path:
            raise ValueError("This evidence file is already registered.")

    record = {
        "filename": path.name,
        "path": relative_path,
        "size_bytes": path.stat().st_size,
        "sha256": calculate_sha256(path),
        "registered_at": datetime.now(timezone.utc).isoformat()
    }

    manifest["evidence"].append(record)

    with MANIFEST_PATH.open("w", encoding="utf-8") as file:
        json.dump(manifest, file, indent=4)

    return record


def verify_evidence(file_path):
    """Compare a file against its previously registered hash."""

    path = (PROJECT_ROOT / file_path).resolve()
    relative_path = str(path.relative_to(PROJECT_ROOT))

    manifest = load_manifest()

    for record in manifest["evidence"]:
        if record["path"] == relative_path:
            current_hash = calculate_sha256(path)
            return current_hash == record["sha256"]

    raise ValueError("Evidence file is not registered.")
