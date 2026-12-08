"""Locations shared by the CLI, Flask process, and extraction worker."""

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
EVIDENCE_ROOT = PROJECT_ROOT / "evidence"
UPLOAD_ROOT = EVIDENCE_ROOT / "uploads"
