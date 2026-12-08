"""Validate ordered raw image segments and verify their individual and combined hashes."""

import hashlib
import re

from modules.paths import EVIDENCE_ROOT, UPLOAD_ROOT


NUMBERED_PART = re.compile(r"(.+)\.([0-9]{3})")


class ImageIntegrityError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def resolve_local_path(relative_path):
    path = (EVIDENCE_ROOT / relative_path).resolve()
    if not path.is_relative_to(EVIDENCE_ROOT.resolve()) or path.is_relative_to(UPLOAD_ROOT.resolve()):
        raise ValueError("Image paths must be inside the local evidence directory and outside uploads.")
    return path


def validate_image_paths(paths):
    if not isinstance(paths, list) or not 1 <= len(paths) <= 999:
        raise ValueError("Provide one image path or up to 999 numbered segment paths.")
    if any(not isinstance(path, str) or not path or path.startswith("/") or "\0" in path for path in paths):
        raise ValueError("Provide paths relative to the evidence directory.")
    resolved = [resolve_local_path(path) for path in paths]
    first = NUMBERED_PART.fullmatch(resolved[0].name)
    if len(resolved) == 1 and first is None:
        return resolved

    # A numbered list is one byte stream. A gap or a missing final segment
    # would give it a different baseline hash while still looking like a valid file.
    ordering_error = "List all raw segments from the same directory in order from .001 with no gaps."
    if first is None or len(resolved) < 2:
        raise ValueError(ordering_error)
    directory = resolved[0].parent
    stem = first[1]
    for position, path in enumerate(resolved, start=1):
        if path.parent != directory or path.name != f"{stem}.{position:03d}":
            raise ValueError(ordering_error)
    for sibling in directory.iterdir():
        match = NUMBERED_PART.fullmatch(sibling.name)
        if match and match[1] == stem and int(match[2]) > len(resolved):
            raise ValueError("The list omits a subsequent image segment.")
    return resolved


def file_version(path):
    """Identify replacement and in-place edits, including same-size changes."""
    info = path.stat()
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def scan_image(paths, *, expected=(), output=None):
    """Hash each part and the ordered byte stream, optionally staging a raw image."""
    image_hash = hashlib.sha256()
    parts = []
    for position, path in enumerate(paths):
        # For a single raw image the part and the full stream are identical.
        part_hash = image_hash if len(paths) == 1 else hashlib.sha256()
        size = 0
        try:
            if not path.is_file():
                raise FileNotFoundError(path)
            version = file_version(path)
            with path.open("rb") as source:
                while chunk := source.read(1024 * 1024):
                    size += len(chunk)
                    part_hash.update(chunk)
                    if part_hash is not image_hash:
                        image_hash.update(chunk)
                    if output is not None:
                        output.write(chunk)
            if file_version(path) != version:
                raise ImageIntegrityError("modified", f"Image part changed while being read: {path.name}")
        except FileNotFoundError as exc:
            raise ImageIntegrityError("missing", f"Image part is missing: {path.name}") from exc
        digest = part_hash.hexdigest()
        if expected and (digest != expected[position]["sha256"] or size != expected[position]["size_bytes"]):
            raise ImageIntegrityError("modified", f"Image part changed: {path.name}")
        parts.append({"path": str(path.relative_to(EVIDENCE_ROOT.resolve())), "size_bytes": size, "sha256": digest})
    return image_hash.hexdigest(), parts
