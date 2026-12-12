"""Record dated inbox backups and verify them without opening the live inbox."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .maintenance import SIDECARS, copy_database, reconcile


WINDOW = timedelta(hours=24)
ATTEMPT = re.compile(r"snapshot-[0-9a-f]{32}")
SNAPSHOT = "inbox.sqlite3"
RECEIPT = "attempt.json"
ERRORS = (OSError, ValueError, sqlite3.Error)


def load_config(path):
    path = path.expanduser().resolve()
    config = json.loads(path.read_text(encoding="utf-8"))
    keys = ("source", "snapshot_dir")
    if (not isinstance(config, dict) or set(config) != set(keys)
            or any(not isinstance(config[key], str) or not config[key].strip() for key in keys)):
        raise ValueError("Snapshot configuration requires source and snapshot_dir paths.")
    return tuple((path.parent / Path(config[key]).expanduser()).resolve() for key in keys)


def utc_now():
    return datetime.now(UTC)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def receipt_digest(directory, fields):
    payload = json.dumps([directory.name, fields], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def write_receipt(directory, receipt):
    temporary = directory / ".attempt.tmp"
    with temporary.open("x", encoding="utf-8") as file:
        json.dump(dict(receipt, receipt_sha256=receipt_digest(directory, receipt)), file)
        file.write("\n")
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, directory / RECEIPT)
    sync_directory(directory)


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def backup(source, archive):
    # Sample before opening SQLite. Even if SQLite restarts a copy under write
    # contention, this remains a lower bound for the resulting snapshot point.
    started = utc_now()
    attempt = archive / f"snapshot-{uuid4().hex}"
    attempt.mkdir(mode=0o700)
    receipt = {"format": 1, "source": str(source), "started_at": started.isoformat(), "state": "started"}
    write_receipt(attempt, receipt)
    sync_directory(archive)
    try:
        copy_database(source, attempt / SNAPSHOT)
        sha256 = digest(attempt / SNAPSHOT)
        if utc_now() < started:
            raise ValueError("UTC clock moved before the backup start time.")
    except ERRORS as error:
        write_receipt(attempt, dict(receipt, state="failed", error=str(error)))
        return {"status": "failed", "attempt": attempt.name, "error": str(error)}, 1
    write_receipt(attempt, dict(receipt, state="complete", sha256=sha256))
    return {"status": "captured", "attempt": attempt.name, "cutoff_at": receipt["started_at"],
            "sha256": sha256}, 0


def read_attempt(directory, source):
    manifest = directory / RECEIPT
    if directory.is_symlink() or manifest.is_symlink() or not manifest.is_file():
        raise ValueError("Missing or invalid snapshot attempt receipt.")
    receipt = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(receipt, dict) or receipt.get("format") != 1 or receipt.get("source") != str(source):
        raise ValueError("Snapshot receipt format or configured source does not match.")
    stamp = receipt.get("started_at")
    if not isinstance(stamp, str):
        raise ValueError("Snapshot receipt has no trusted UTC start time.")
    started = datetime.fromisoformat(stamp)
    if started.tzinfo is None or started.utcoffset() != timedelta(0):
        raise ValueError("Snapshot receipt start time must be in UTC.")
    expected = receipt.pop("receipt_sha256", None)
    if receipt_digest(directory, receipt) != expected:
        raise ValueError("Snapshot receipt failed its SHA-256 check.")
    return started, receipt


def verify_snapshot(directory, receipt):
    expected = receipt.get("sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("Snapshot receipt is missing its SHA-256 digest.")
    snapshot = directory / SNAPSHOT
    if snapshot.is_symlink() or not snapshot.is_file():
        raise ValueError("Snapshot file is missing or invalid.")
    if any(path.exists() or path.is_symlink() for path in
           (snapshot.with_name(SNAPSHOT + suffix) for suffix in SIDECARS)):
        raise ValueError("Snapshot must be a standalone SQLite file without sidecars.")
    with TemporaryDirectory(prefix="rr-snapshot-check-") as temporary:
        staged = Path(temporary) / SNAPSHOT
        restored = staged.with_name("restored.sqlite3")
        shutil.copyfile(snapshot, staged)
        if digest(staged) != expected:
            raise ValueError("Snapshot SHA-256 does not match its receipt.")
        # The existing restore command uses the same checked SQLite copy operation.
        copy_database(staged, restored)
        if not reconcile(staged, restored)["matches"]:
            raise ValueError("Restored inbox did not reconcile with the snapshot.")


def check(source, archive):
    report = {"status": "indeterminate", "window_seconds": int(WINDOW.total_seconds()),
              "latest_recoverable": None, "issues": []}
    issues = report["issues"]
    candidates = []
    try:
        directories = sorted(path for path in archive.iterdir() if ATTEMPT.fullmatch(path.name))
    except OSError as error:
        directories = []
        issues.append({"state": "archive_unavailable", "error": str(error)})
    for directory in directories:
        try:
            started, receipt = read_attempt(directory, source)
            candidates.append((started, directory, receipt))
        except ERRORS as error:
            issues.append({"attempt": directory.name, "state": "invalid", "error": str(error)})

    for started, group in groupby(sorted(candidates, reverse=True), key=itemgetter(0)):
        verified = []
        for _, directory, receipt in group:
            issue = {"attempt": directory.name, "started_at": started.isoformat()}
            if receipt.get("state") == "failed":
                issues.append(dict(issue, state="failed", error=receipt.get("error")))
                continue
            if receipt.get("state") == "started":
                issues.append(dict(issue, state="incomplete", error="Backup is in progress or was interrupted."))
                continue
            try:
                if receipt.get("state") != "complete":
                    raise ValueError("Unrecognized snapshot attempt state.")
                verify_snapshot(directory, receipt)
            except ERRORS as error:
                issues.append(dict(issue, state="invalid", error=str(error)))
            else:
                verified.append(issue)
        if not verified:
            continue
        checked_at = utc_now()
        age = checked_at - started
        if age < timedelta(0):
            issues.extend(dict(issue, state="invalid", error="Snapshot cutoff is in the future. Check the UTC clock.")
                          for issue in verified)
            continue
        report.update(status="pass" if age <= WINDOW else "exceeded", checked_at=checked_at.isoformat(),
                      latest_recoverable={"attempt": verified[0]["attempt"], "cutoff_at": started.isoformat(),
                                          "age_seconds": age.total_seconds()})
        return report, (3 if issues else 0) if age <= WINDOW else 1

    report["checked_at"] = utc_now().isoformat()
    return report, 2
