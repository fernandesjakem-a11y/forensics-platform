"""Run the local Plaso queue with python3 plaso_worker.py."""

import csv
import fcntl
import io
import logging
import os
import subprocess
import time
from contextlib import ExitStack, contextmanager
from errno import ENOSPC
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from modules.evidence_integrity import calculate_sha256
from modules.event_store import (
    claim_plaso_job,
    connect_db,
    fail_run_if_unfinished,
    get_image_parts,
    initialize_database,
    record_integrity_check,
    store_events,
)
from modules.local_images import ImageIntegrityError, file_version, resolve_local_path, scan_image
from modules.paths import PROJECT_ROOT, UPLOAD_ROOT
from modules.plaso_importer import PlasoImportError, iter_plaso_events


LOGGER = logging.getLogger(__name__)
JOBS_DIR = PROJECT_ROOT / "reports" / "plaso_jobs"
PLASO_IMAGE = os.getenv("PLASO_IMAGE", "log2timeline/plaso")
PLASO_TIMEOUT = 1800
STAGES = ("log2timeline", "psort")


class JobError(Exception):
    pass


def container_name(job_id, stage):
    return f"forensics-plaso-{job_id}-{stage}"


def remove_container(name):
    try:
        result = subprocess.run(
            ["docker", "rm", "-f", name], capture_output=True, text=True, timeout=15,
        )
        if result.returncode and "no such container" not in result.stderr.lower():
            LOGGER.warning("Could not remove container %s: %s", name, result.stderr[-1000:])
    except (OSError, subprocess.TimeoutExpired):
        LOGGER.exception("Could not remove container %s", name)


def bind_mount(path, target, *, readonly=False):
    fields = ["type=bind", f"source={path}", f"target={target}"]
    if readonly:
        fields.append("readonly")
    buffer = io.StringIO()
    csv.writer(buffer).writerow(fields)
    return buffer.getvalue().removesuffix("\r\n")


def run_stage(job_id, stage, job_dir, arguments, source_mount=None):
    name = container_name(job_id, stage)
    command = [
        "docker", "run", "--rm", "--name", name, "--network", "none",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--cpus", "2", "--memory", "2g", "--pids-limit", "256",
        "--mount", bind_mount(job_dir, "/output"),
    ]
    if source_mount is not None:
        command.extend(["--mount", source_mount])
    command.extend([PLASO_IMAGE, stage, *arguments])
    try:
        # Plaso progress and warnings can be large for a full disk image.
        with TemporaryFile() as log:
            result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=PLASO_TIMEOUT)
            if result.returncode == 0:
                return
            log.seek(max(0, log.tell() - 8192))
            tail = log.read().decode("utf-8", errors="replace")
    except subprocess.TimeoutExpired as exc:
        remove_container(name)
        raise JobError(f"Plaso {stage} timed out.") from exc
    except FileNotFoundError as exc:
        raise JobError("Docker executable is unavailable.") from exc

    LOGGER.error("Job %s, %s exit %s: %s", job_id, stage, result.returncode, tail)
    diagnostic = tail.lower()
    if "no space left on device" in diagnostic:
        raise JobError(f"Plaso {stage} ran out of disk space. Free space for Docker and the job output, then retry.")
    if result.returncode == 125:
        if "permission denied" in diagnostic and ("docker api" in diagnostic or "docker.sock" in diagnostic):
            raise JobError("Docker access denied. Check Docker Desktop WSL integration and socket permissions.")
        if any(text in diagnostic for text in (
            "cannot connect to the docker daemon", "failed to connect to the docker api",
            "is the docker daemon running",
        )):
            raise JobError("Docker engine is unreachable. Start Docker Desktop and check WSL integration.")
        raise JobError("Docker could not start the Plaso container. Check the worker log.")
    raise JobError(f"Plaso {stage} failed. Check the worker log.")


@contextmanager
def monitor_original(path, record):
    """Detect replacement or editing of an original mounted read-only into Docker."""
    before = file_version(path)
    yield
    try:
        after = file_version(path)
    except FileNotFoundError as exc:
        record_integrity_check(record, None, "missing")
        raise JobError("Evidence disappeared during extraction. The timeline was not imported.") from exc
    except OSError as exc:
        raise JobError("Could not recheck the evidence after extraction. The timeline was not imported.") from exc
    if after != before:
        record_integrity_check(record, None, "modified")
        raise JobError("Evidence changed during extraction. The timeline was not imported.")


def verified_source(record, job_id, stack):
    """Expose a verified input for the lifetime of extraction.

    Segmented images are hashed as they are joined into a private temporary file.
    For a single file, the exit stack checks its identity again after Docker returns.
    """
    parts = get_image_parts(record["id"])
    try:
        if parts:
            paths = [resolve_local_path(part["path"]) for part in parts]
            path = paths[0]
            target = "/work/images/" + path.name
            if len(parts) > 1:
                staging = stack.enter_context(TemporaryDirectory(prefix=f"{job_id}-", dir=JOBS_DIR))
                path = Path(staging) / (paths[0].stem + ".img")
                target = "/work/images/" + path.name
                with path.open("xb") as output:
                    observed_hash, _ = scan_image(paths, expected=parts, output=output)
            else:
                stack.enter_context(monitor_original(path, record))
                observed_hash, _ = scan_image(paths, expected=parts)
        else:
            path = (PROJECT_ROOT / record["stored_path"]).resolve()
            if not path.is_relative_to(UPLOAD_ROOT.resolve()):
                raise JobError("Invalid evidence path.")
            target = "/work/" + path.relative_to(PROJECT_ROOT).as_posix()
            stack.enter_context(monitor_original(path, record))
            observed_hash = calculate_sha256(path)
    except ImageIntegrityError as exc:
        record_integrity_check(record, None, exc.status)
        raise JobError(str(exc)) from exc
    except FileNotFoundError as exc:
        record_integrity_check(record, None, "missing")
        raise JobError("Evidence file does not exist.") from exc
    except (ValueError, RuntimeError) as exc:
        raise JobError("Invalid image path.") from exc
    except OSError as exc:
        if exc.errno == ENOSPC:
            raise JobError("Insufficient disk space to stage the segmented image.") from exc
        raise JobError("Could not read or stage the local image.") from exc

    verified = observed_hash == record["sha256"]
    record_integrity_check(record, observed_hash, "verified" if verified else "modified")
    if not verified:
        raise JobError("Evidence integrity verification failed. Processing blocked.")
    return path, target


def process_job(job):
    job_id = job["id"]
    evidence_id = job["evidence_id"]
    try:
        with connect_db() as connection:
            record = connection.execute(
                "SELECT * FROM evidence WHERE id = ?", (evidence_id,)
            ).fetchone()

        job_dir = JOBS_DIR / job_id
        job_dir.mkdir(parents=True, exist_ok=False)
        with ExitStack() as stack:
            evidence_path, source = verified_source(record, job_id, stack)
            run_stage(
                job_id, "log2timeline", job_dir,
                ["--storage-file", "/output/timeline.plaso", source],
                source_mount=bind_mount(evidence_path, source, readonly=True),
            )
        run_stage(job_id, "psort", job_dir, [
            "-o", "json_line", "-w", "/output/timeline.jsonl", "/output/timeline.plaso",
        ])
        output = job_dir / "timeline.jsonl"
        if not output.is_file():
            raise JobError("Plaso JSONL output was not created.")
        store_events(iter_plaso_events(output), evidence_id=evidence_id, run_id=job_id)
    except (JobError, PlasoImportError) as exc:
        fail_run_if_unfinished(job_id, str(exc))
    except Exception:
        LOGGER.exception("Unexpected Plaso processing error for job %s", job_id)
        fail_run_if_unfinished(job_id, "Unexpected processing error. Check the worker log.")


def run_worker():
    initialize_database()
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    with (JOBS_DIR / ".worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            LOGGER.error("A Plaso worker is already running.")
            return 1

        # Holding the exclusive lock means any running rows belong to a prior
        # worker. Reconcile those rows before claiming another queued job.
        with connect_db() as connection:
            interrupted = connection.execute("""
                SELECT id FROM processing_runs WHERE source = 'plaso' AND status = 'running'
            """).fetchall()
        for job in interrupted:
            for stage in STAGES:
                remove_container(container_name(job["id"], stage))
            fail_run_if_unfinished(job["id"], "The previous worker stopped before the job finished. Retry processing.")

        LOGGER.info("Plaso worker ready")
        while True:
            job = claim_plaso_job()
            if job is None:
                time.sleep(1)
            else:
                try:
                    process_job(job)
                except KeyboardInterrupt:
                    for stage in STAGES:
                        remove_container(container_name(job["id"], stage))
                    fail_run_if_unfinished(job["id"], "The worker was stopped. Retry processing.")
                    raise


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        raise SystemExit(run_worker())
    except KeyboardInterrupt:
        raise SystemExit(0)
