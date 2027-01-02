"""Automate the Migration Order checks behind the PRD ``verify`` command.

Channel drivers define projection, generator-drift, preflight, and bootstrap
checks. This module provides the shared read-only runner and check builders.
"""

import os
import subprocess
import sys
from pathlib import Path


def check_symlink(check_id, dest, expected_source):
    """Build a zero-argument check for a symlink's resolved target."""

    def _check():
        dest_path = Path(dest)
        expected = Path(expected_source)
        if not dest_path.is_symlink():
            return {"id": check_id, "ok": False, "detail": f"not a symlink or missing: {dest_path}"}
        try:
            resolved = dest_path.resolve()
        except OSError as exc:
            return {"id": check_id, "ok": False, "detail": f"resolution failed: {exc}"}
        expected_resolved = expected.resolve() if expected.exists() else expected
        if resolved != expected_resolved:
            return {
                "id": check_id, "ok": False,
                "detail": f"symlink target mismatch: {dest_path} -> {resolved} (expected: {expected_resolved})",
            }
        return {"id": check_id, "ok": True, "detail": f"symlink OK: {dest_path} -> {resolved}"}

    return _check


def check_cmd(check_id, argv, must_match=None, cwd=None):
    """Run a read-only subprocess and require exit zero plus an optional stdout match."""
    must_match = must_match or []

    def _check():
        try:
            # `python3` here means the Python this check runs on, not whatever PATH has first.
            command = [sys.executable, *argv[1:]] if argv[0] == "python3" else argv
            result = subprocess.run(
                command, capture_output=True, text=True, cwd=cwd, timeout=60,
            )
        except FileNotFoundError as exc:
            return {"id": check_id, "ok": False, "detail": f"execution failed: {exc}"}
        except subprocess.TimeoutExpired:
            return {"id": check_id, "ok": False, "detail": f"timeout: {' '.join(argv)}"}
        if result.returncode != 0:
            return {
                "id": check_id, "ok": False,
                "detail": f"exit={result.returncode} stderr={result.stderr[:300]!r}",
            }
        import re
        for pattern in must_match:
            if not re.search(pattern, result.stdout, re.MULTILINE):
                return {
                    "id": check_id, "ok": False,
                    "detail": f"pattern mismatch: {pattern!r} (stdout excerpt: {result.stdout[:300]!r})",
                }
        return {"id": check_id, "ok": True, "detail": f"OK: {' '.join(argv)}"}

    return _check


def check_file_exists(check_id, path):
    """Build a zero-argument file-existence check."""

    def _check():
        exists = Path(path).exists()
        return {
            "id": check_id, "ok": exists,
            "detail": f"{'present' if exists else 'missing'}: {path}",
        }

    return _check


def check_managed_copy(check_id, dest, integration_id, version):
    """Build a zero-argument check that a managed integration copy carries its pinned version."""

    def _check():
        try:
            import herdr_integration
            ok = bool(herdr_integration.version_marker(Path(dest), integration_id, version))
        except Exception as exc:  # noqa: BLE001 -- a broken copy is a failed check, not a crash
            return {"id": check_id, "ok": False, "detail": f"{dest}: managed copy check failed: {exc}"}
        return {"id": check_id, "ok": ok,
                "detail": f"{dest} carries the current {integration_id} integration" if ok
                else f"{dest} does not carry the current {integration_id} integration"}

    return _check


def check_herdr_integration(runtime, source_root):
    """Verify the pinned Herdr asset markers and real entrypoint registrations."""
    def _check():
        try:
            import herdr_integration
            results = herdr_integration.source_checks(runtime, Path(source_root))
        except Exception as exc:
            return {"id": f"{runtime}.herdr.integration", "ok": False,
                    "detail": f"integration check failed: {exc}"}
        failed = [item for item in results if not item.get("ok")]
        return {"id": f"{runtime}.herdr.integration", "ok": not failed,
                "detail": "; ".join(item["detail"] for item in failed)
                if failed else f"pinned Herdr v{herdr_integration.VERSIONS[runtime]} assets and registrations present"}
    return _check


def inotify_warnings(proc_root="/proc"):
    """Warning rows for the inotify limits this user holds more than 80% of: instances and watches.

    The kernel limits both per user, so only this user's descriptors are counted. Processes
    whose descriptors cannot be read are left out, hence "at least". A host without the limit
    files (no inotify) says nothing. One program can use up the watches alone (an editor that
    watches a large folder), so the row names the one with the most.
    """
    proc = Path(proc_root)
    try:
        limits = [int((proc / "sys/fs/inotify" / name).read_text())
                  for name in ("max_user_instances", "max_user_watches")]
        processes = [entry for entry in proc.iterdir() if entry.name.isdigit()]
    except (OSError, ValueError):
        return []
    uid, instances, watches = os.getuid(), 0, {}
    for process in processes:
        try:
            if process.stat().st_uid != uid:
                continue
            descriptors = list((process / "fd").iterdir())
        except OSError:  # gone, or not ours to read
            continue
        for descriptor in descriptors:
            try:
                if os.readlink(descriptor) != "anon_inode:inotify":
                    continue
                instances += 1
                lines = (process / "fdinfo" / descriptor.name).read_text().splitlines()
            except OSError:  # closed meanwhile
                continue
            watches[process] = watches.get(process, 0) + sum(line.startswith("inotify ") for line in lines)
    rows = []
    if instances * 5 > limits[0] * 4:
        rows.append({
            "id": "host.inotify-instances", "ok": True, "warning": True,
            "detail": f"at least {instances} of {limits[0]} inotify instances in use (over 80%): new workers, "
                      "windows and panels may fail to start; raise fs.inotify.max_user_instances",
        })
    used = sum(watches.values())
    if used * 5 > limits[1] * 4:
        most = max(watches, key=watches.get)
        try:
            program = (most / "cmdline").read_bytes().split(b"\0")[0].decode(errors="replace")
        except OSError:
            program = ""
        rows.append({
            "id": "host.inotify-watches", "ok": True, "warning": True,
            "detail": f"at least {used} of {limits[1]} inotify watches in use (over 80%), {watches[most]} of them by "
                      f"{program or 'a program'} (pid {most.name}): windows and panels may not show new "
                      "changes; let it watch fewer folders, or raise fs.inotify.max_user_watches",
        })
    return rows


def run(runtime, driver):
    """Run a driver's checks in order for one runtime.

    Return shape: [{"id": str, "ok": bool, "detail": str}, ...]
    """
    checks = driver.checks()
    if not checks:
        # Placeholder until driver.checks() supplies projection, drift,
        # preflight-contract, and bootstrap-smoke checks.
        return [{"id": f"{runtime}.no-checks", "ok": True, "detail": "check list not implemented (scaffold)"}]
    results = []
    for check in checks:
        results.append(check())
    return results
