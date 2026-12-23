#!/usr/bin/env python3
"""
Automated SQLite + uploaded-dataset backup, verification, retention, and
isolated restoration tool (Phase 9).

Safety guarantees:
  - Uses sqlite3.Connection.backup() for online consistent snapshots.
  - Verifies PRAGMA integrity_check and SHA-256 checksums for every artifact.
  - Flags 0-byte nl_to_sql.db as an empty artifact (never as a valid DB).
  - Never saves secret environment variable values (only key names & non-secret config).
  - Refuses to overwrite existing target files during restore unless --allow-overwrite
    is explicitly passed for an isolated recovery directory.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import zipfile


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _sqlite_integrity_and_counts(db_path: Path) -> tuple[str, dict[str, int]]:
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()
        integrity_status = str(integrity[0]) if integrity else "unknown"
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        counts: dict[str, int] = {}
        for tbl in tables:
            quoted = '"' + str(tbl).replace('"', '""') + '"'
            counts[tbl] = int(conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
    return integrity_status, counts


def _online_sqlite_backup(src_db: Path, dst_db: Path) -> dict:
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(f"file:{src_db}?mode=ro", uri=True)) as src_conn:
        with closing(sqlite3.connect(str(dst_db))) as dst_conn:
            src_conn.backup(dst_conn)
    integrity, table_counts = _sqlite_integrity_and_counts(dst_db)
    if integrity.lower() != "ok":
        raise RuntimeError(f"Backup SQLite integrity check failed for {dst_db.name}: {integrity}")
    return {
        "bytes": dst_db.stat().st_size,
        "sha256": sha256_file(dst_db),
        "integrity_check": integrity,
        "table_counts": table_counts,
    }


def _sanitized_config_snapshot() -> dict:
    safe_keys = (
        "APP_ENV",
        "AUTH_ENABLED",
        "ALLOW_PUBLIC_REGISTRATION",
        "ACCESS_TOKEN_TTL_MINUTES",
        "REFRESH_TOKEN_TTL_DAYS",
        "COOKIE_SECURE",
        "COOKIE_SAMESITE",
        "OLLAMA_MODEL",
        "OLLAMA_TIMEOUT_S",
        "OLLAMA_NUM_CTX",
        "RATE_LIMIT_ENABLED",
        "LOG_FORMAT",
        "LOG_LEVEL",
    )
    redacted_keys = [
        k for k in sorted(os.environ.keys())
        if any(tok in k.upper() for tok in ("PASSWORD", "SECRET", "TOKEN", "KEY", "CREDENTIAL"))
    ]
    return {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "non_secret_settings": {k: os.getenv(k) for k in safe_keys if os.getenv(k) is not None},
        "redacted_secret_key_names": redacted_keys,
    }


def create_backup(data_dir: Path, backup_root: Path) -> Path:
    data_dir = data_dir.resolve()
    backup_root = backup_root.resolve()
    db_dir = data_dir / "databases"
    upload_dir = data_dir / "uploaded_datasets"

    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = backup_root / f"nl2sql_backup_{ts}"
    dest.mkdir(parents=True, exist_ok=False)
    db_dest = dest / "databases"
    db_dest.mkdir(parents=True, exist_ok=True)

    manifest: dict = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data_dir_name": data_dir.name,
        "databases": {},
        "skipped_empty_artifacts": [],
        "uploads_archive": None,
        "config_snapshot": None,
    }

    if db_dir.exists():
        for src_db in sorted(db_dir.rglob("*.db")):
            rel = src_db.relative_to(db_dir).as_posix()
            size = src_db.stat().st_size
            if size == 0:
                manifest["skipped_empty_artifacts"].append({
                    "relative_path": f"databases/{rel}",
                    "bytes": 0,
                    "reason": "empty_zero_byte_artifact_not_valid_production_db",
                })
                continue
            target = db_dest / rel
            info = _online_sqlite_backup(src_db, target)
            manifest["databases"][rel] = info

    # Backup uploaded_datasets directory into ZIP
    if upload_dir.exists() and any(upload_dir.rglob("*")):
        zip_path = dest / "uploaded_datasets.zip"
        file_count = 0
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(upload_dir.rglob("*")):
                if item.is_file():
                    zf.write(item, arcname=item.relative_to(upload_dir).as_posix())
                    file_count += 1
        with zipfile.ZipFile(zip_path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise RuntimeError(f"Uploads ZIP verification failed at entry: {bad}")
        manifest["uploads_archive"] = {
            "filename": zip_path.name,
            "file_count": file_count,
            "bytes": zip_path.stat().st_size,
            "sha256": sha256_file(zip_path),
        }

    # Sanitized config snapshot (no secret values)
    cfg_path = dest / "config_snapshot.json"
    cfg_path.write_text(json.dumps(_sanitized_config_snapshot(), indent=2), encoding="utf-8")
    manifest["config_snapshot"] = {
        "filename": cfg_path.name,
        "bytes": cfg_path.stat().st_size,
        "sha256": sha256_file(cfg_path),
    }

    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return dest


def verify_backup(backup_dir: Path) -> dict:
    backup_dir = backup_dir.resolve()
    manifest_path = backup_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"manifest.json not found in {backup_dir}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    errors: list[str] = []

    for rel, meta in manifest.get("databases", {}).items():
        path = backup_dir / "databases" / rel
        if not path.exists():
            errors.append(f"Missing database backup: {rel}")
            continue
        actual_hash = sha256_file(path)
        if actual_hash != meta["sha256"]:
            errors.append(f"SHA-256 mismatch for {rel}")
            continue
        integrity, counts = _sqlite_integrity_and_counts(path)
        if integrity.lower() != "ok":
            errors.append(f"Integrity check failed for {rel}: {integrity}")
        if counts != meta.get("table_counts"):
            errors.append(f"Table row count mismatch for {rel}: expected {meta.get('table_counts')}, got {counts}")

    uploads_meta = manifest.get("uploads_archive")
    if uploads_meta:
        zip_path = backup_dir / uploads_meta["filename"]
        if not zip_path.exists():
            errors.append(f"Missing uploads archive: {uploads_meta['filename']}")
        elif sha256_file(zip_path) != uploads_meta["sha256"]:
            errors.append("SHA-256 mismatch for uploads archive")
        else:
            with zipfile.ZipFile(zip_path, "r") as zf:
                bad = zf.testzip()
                if bad is not None:
                    errors.append(f"Corrupt entry in uploads archive: {bad}")

    cfg_meta = manifest.get("config_snapshot")
    if cfg_meta:
        cfg_path = backup_dir / cfg_meta["filename"]
        if not cfg_path.exists():
            errors.append("Missing config_snapshot.json")
        elif sha256_file(cfg_path) != cfg_meta["sha256"]:
            errors.append("SHA-256 mismatch for config_snapshot.json")

    return {"ok": len(errors) == 0, "errors": errors, "backup_dir": str(backup_dir), "manifest": manifest}


def restore_backup(backup_dir: Path, target_data_dir: Path, *, allow_overwrite: bool = False) -> dict:
    verification = verify_backup(backup_dir)
    if not verification["ok"]:
        raise RuntimeError(f"Backup failed integrity verification: {verification['errors']}")

    target_data_dir = target_data_dir.resolve()
    manifest = verification["manifest"]

    # Safety: refuse to overwrite non-empty target directory unless explicitly permitted
    if target_data_dir.exists() and any(target_data_dir.iterdir()) and not allow_overwrite:
        raise RuntimeError(
            "Target directory is not empty. Restore into an isolated empty directory "
            "or explicitly pass --allow-overwrite."
        )

    db_target_root = target_data_dir / "databases"
    upload_target_root = target_data_dir / "uploaded_datasets"
    db_target_root.mkdir(parents=True, exist_ok=True)
    upload_target_root.mkdir(parents=True, exist_ok=True)

    restored_dbs: list[str] = []
    for rel in manifest.get("databases", {}):
        src = backup_dir / "databases" / rel
        dst = (db_target_root / rel).resolve()
        dst.relative_to(db_target_root.resolve())
        dst.parent.mkdir(parents=True, exist_ok=True)
        _online_sqlite_backup(src, dst)
        restored_dbs.append(rel)

    restored_uploads = 0
    uploads_meta = manifest.get("uploads_archive")
    if uploads_meta:
        zip_path = backup_dir / uploads_meta["filename"]
        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in zf.infolist():
                target_file = (upload_target_root / member.filename).resolve()
                target_file.relative_to(upload_target_root.resolve())
                if member.is_dir():
                    target_file.mkdir(parents=True, exist_ok=True)
                else:
                    target_file.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member) as src_f, open(target_file, "wb") as dst_f:
                        shutil.copyfileobj(src_f, dst_f)
                    restored_uploads += 1

    return {
        "ok": True,
        "target_data_dir": str(target_data_dir),
        "restored_databases": restored_dbs,
        "restored_upload_files": restored_uploads,
    }


def apply_retention(backup_root: Path, *, retain_days: int = 30, keep_count: int = 7) -> list[str]:
    backup_root = backup_root.resolve()
    if not backup_root.exists():
        return []
    dirs = sorted(
        [p for p in backup_root.iterdir() if p.is_dir() and p.name.startswith("nl2sql_backup_")],
        key=lambda p: p.name,
        reverse=True,
    )
    cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, retain_days))
    removed: list[str] = []
    for idx, p in enumerate(dirs):
        if idx < max(1, keep_count):
            continue
        mtime = datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)
        if mtime < cutoff:
            shutil.rmtree(p)
            removed.append(p.name)
    return removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NL2SQL Backup & Recovery Tool")
    sub = parser.add_subparsers(dest="command", required=True)

    p_bak = sub.add_parser("backup", help="Create a verified backup snapshot")
    p_bak.add_argument("--data-dir", required=True, type=Path)
    p_bak.add_argument("--backup-root", required=True, type=Path)
    p_bak.add_argument("--retain-days", type=int, default=30)
    p_bak.add_argument("--keep-count", type=int, default=7)

    p_ver = sub.add_parser("verify", help="Verify checksums & SQLite integrity")
    p_ver.add_argument("--backup-dir", required=True, type=Path)

    p_res = sub.add_parser("restore", help="Restore verified backup to an isolated directory")
    p_res.add_argument("--backup-dir", required=True, type=Path)
    p_res.add_argument("--target-dir", required=True, type=Path)
    p_res.add_argument("--allow-overwrite", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            out = create_backup(args.data_dir, args.backup_root)
            ver = verify_backup(out)
            if not ver["ok"]:
                print(json.dumps(ver, indent=2), file=sys.stderr)
                return 2
            removed = apply_retention(args.backup_root, retain_days=args.retain_days, keep_count=args.keep_count)
            print(json.dumps({"ok": True, "backup_dir": str(out), "pruned": removed}, indent=2))
            return 0
        if args.command == "verify":
            ver = verify_backup(args.backup_dir)
            print(json.dumps(ver, indent=2))
            return 0 if ver["ok"] else 2
        if args.command == "restore":
            res = restore_backup(args.backup_dir, args.target_dir, allow_overwrite=args.allow_overwrite)
            print(json.dumps(res, indent=2))
            return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
