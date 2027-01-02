#!/usr/bin/env python3
"""Regression tests for warn-only installer host fitness probes."""
import os, sys  # noqa: E401
if __name__ == "__main__" and not os.environ.get("HEARTING_TEST_ISOLATED"):  # a direct run re-enters under tools/run-tests.py isolation
    os.execv(sys.executable, [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../run-tests.py"), "--direct-run", sys.executable, *sys.orig_argv[1:]])

import importlib.machinery
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_probes  # noqa: E402
import installer  # noqa: E402
import verifier  # noqa: E402


class HostProbesTest(unittest.TestCase):
    def test_node_missing_and_bwrap_ok(self):
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                host_probes.shutil, "which",
                side_effect=lambda name: None if name == "node" else "/usr/bin/bwrap",
            ))
            stack.enter_context(mock.patch.object(
                host_probes.subprocess, "run",
                return_value=subprocess.CompletedProcess([], 0, stdout="", stderr=""),
            ))
            results = {p["id"]: p for p in host_probes.run()}
        self.assertEqual(results["host.node"]["status"], "warning")
        self.assertEqual(results["host.bwrap-userns"]["status"], "ok")

    def test_bwrap_userns_failure_reports_stderr_and_apparmor_hint(self):
        stderr = "bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted\n"
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                host_probes.shutil, "which", return_value="/usr/bin/bwrap",
            ))
            stack.enter_context(mock.patch.object(
                host_probes.subprocess, "run",
                return_value=subprocess.CompletedProcess([], 1, stdout="", stderr=stderr),
            ))
            probe = host_probes.probe_bwrap_userns()
        self.assertEqual(probe["status"], "warning")
        self.assertIn("bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted", probe["detail"])
        self.assertIn("apparmor_restrict_unprivileged_userns", probe["detail"])

    def test_bwrap_binary_absent_is_ok_and_skips_subprocess(self):
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                host_probes.shutil, "which", return_value=None,
            ))
            run_mock = stack.enter_context(mock.patch.object(
                host_probes.subprocess, "run",
            ))
            probe = host_probes.probe_bwrap_userns()
        self.assertEqual(probe["status"], "ok")
        run_mock.assert_not_called()

    def test_bwrap_timeout_reports_warning_and_does_not_raise(self):
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                host_probes.shutil, "which", return_value="/usr/bin/bwrap",
            ))
            stack.enter_context(mock.patch.object(
                host_probes.subprocess, "run",
                side_effect=subprocess.TimeoutExpired(cmd="bwrap", timeout=10),
            ))
            probe = host_probes.probe_bwrap_userns()
        self.assertEqual(probe["status"], "warning")
        self.assertIn("probe could not complete", probe["detail"])


class HerdrProbeTest(unittest.TestCase):
    def test_herdr_missing_is_warning_no_invented_install_url(self):
        with mock.patch.object(host_probes.shutil, "which", return_value=None):
            probe = host_probes.probe_herdr()
        self.assertEqual(probe["status"], "warning")
        self.assertIn("herdr CLI not found", probe["detail"])
        self.assertNotIn("http", probe["detail"])

    def test_herdr_present_and_version_ok(self):
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                host_probes.shutil, "which", return_value="/usr/bin/herdr",
            ))
            stack.enter_context(mock.patch.object(
                host_probes.subprocess, "run",
                return_value=subprocess.CompletedProcess([], 0, stdout="herdr 0.8.0\n", stderr=""),
            ))
            probe = host_probes.probe_herdr()
        self.assertEqual(probe["status"], "ok")

    def test_herdr_version_nonzero_exit_is_warning(self):
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                host_probes.shutil, "which", return_value="/usr/bin/herdr",
            ))
            stack.enter_context(mock.patch.object(
                host_probes.subprocess, "run",
                return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="boom"),
            ))
            probe = host_probes.probe_herdr()
        self.assertEqual(probe["status"], "warning")

    def test_herdr_registered_in_run(self):
        with mock.patch.object(host_probes.shutil, "which", return_value=None), \
             mock.patch.object(host_probes.subprocess, "run",
                                return_value=subprocess.CompletedProcess([], 0, stdout="", stderr="")):
            results = {p["id"]: p for p in host_probes.run()}
        self.assertIn("host.herdr", results)

    def test_herdr_probe_never_changes_installer_exit_code(self):
        args = SimpleNamespace(
            runtimes=["claude"], target=None, scope="global",
            plugin=False, dry_run=False, report_bundle_root=None,
        )
        driver = mock.Mock()
        driver.install.return_value = {"actions": [], "blocked": False}
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(installer, "get_driver", return_value=driver))
            stack.enter_context(mock.patch.object(
                installer.routing_config, "ensure", return_value={
                    "status": "preserved", "path": "/tmp/config", "enabled": ["claude"],
                }))
            stack.enter_context(mock.patch.object(
                installer.report_bundle_config, "ensure", return_value={
                    "status": "preserved", "path": "/tmp/report-bundle.json", "root": "/tmp/reports",
                }))
            stack.enter_context(mock.patch.object(
                installer.bootstrap, "restore_memory", return_value={"action": "skipped", "detail": "present"}))
            stack.enter_context(mock.patch.object(installer.bootstrap, "install_launchers", return_value=[]))
            stack.enter_context(mock.patch.object(
                installer.host_probes, "run", return_value=[
                    {"id": "host.node", "status": "warning", "detail": "node not found"},
                    {"id": "host.bwrap-userns", "status": "warning", "detail": "userns unavailable"},
                    {"id": "host.herdr", "status": "warning", "detail": "herdr not found"},
                ]))
            stack.enter_context(mock.patch.object(
                installer.node_runtime, "ensure_node", return_value={
                    "id": "host.node-runtime", "status": "warning", "detail": "node install failed: offline",
                }))
            result = installer.cmd_install(args)
        self.assertEqual(result["exit"], installer.EXIT_OK)


def _fake_yaml():
    module = types.ModuleType("yaml")
    module.__spec__ = importlib.machinery.ModuleSpec("yaml", None)
    return module


class PyYamlProbeTest(unittest.TestCase):
    def test_pyyaml_importable_is_ok(self):
        with mock.patch.dict(sys.modules, {"yaml": _fake_yaml()}):
            probe = host_probes.probe_pyyaml()
        self.assertEqual((probe["id"], probe["status"]), ("host.pyyaml", "ok"))

    def test_pyyaml_missing_is_a_warning_that_names_the_fix_and_the_other_shapes(self):
        with mock.patch.dict(sys.modules, {"yaml": None}):
            probe = host_probes.probe_pyyaml()
        self.assertEqual(probe["status"], "warning")
        self.assertIn("-m pip install --user pyyaml", probe["detail"])
        self.assertIn("non-framed shape", probe["detail"])
        with mock.patch.object(host_probes.shutil, "which", return_value=None):
            self.assertIn("host.pyyaml", {p["id"] for p in host_probes.run()})

    def test_doctor_says_once_when_pyyaml_is_missing_and_keeps_its_exit(self):
        # README sends a new install to `runtime doctor --strict`; before this it was
        # silent about PyYAML, and the first non-direct task stopped on yaml-unavailable.
        args = installer.build_parser().parse_args(["runtime", "doctor", "--runtime", "claude", "--strict"])
        report = {"ok": True, "status": "ok", "freshness": "fresh", "next_action": "none"}
        skew = {"ok": True, "surfaces": [], "compared": [], "skewed": []}
        for module, expected in ((_fake_yaml(), 0), (None, 1)):
            with mock.patch.dict(sys.modules, {"yaml": module}), \
                 mock.patch.object(installer.runtime_activation, "doctor", return_value=dict(report)), \
                 mock.patch.object(installer.runtime_activation, "surface_skew", return_value=skew):
                result = installer.cmd_runtime(args)
            missing = [line for line in result["lines"] if line.startswith("missing: PyYAML")]
            self.assertEqual(len(missing), expected, result["lines"])
            self.assertEqual(result["exit"], installer.EXIT_OK)
            if expected:
                self.assertIn("-m pip install --user pyyaml", missing[0])

    def test_verify_passes_with_pyyaml_and_fails_without_it(self):
        args = SimpleNamespace(runtimes=["claude"], target=None, scope="global", plugin=False)
        ok_config = {"ok": True, "status": "ok", "path": "x"}
        for module, ok, code in ((_fake_yaml(), True, installer.EXIT_OK),
                                 (None, False, installer.EXIT_VERIFY_FAIL)):
            with ExitStack() as stack:
                stack.enter_context(mock.patch.dict(sys.modules, {"yaml": module}))
                stack.enter_context(mock.patch.object(
                    installer.paths, "harness_state_dir", return_value=Path("/nonexistent/hearting-state")))
                stack.enter_context(mock.patch.object(installer.verifier, "run", return_value=[]))
                stack.enter_context(mock.patch.object(installer.routing_config, "validate", return_value=ok_config))
                stack.enter_context(mock.patch.object(
                    installer.report_bundle_config, "validate", return_value=ok_config))
                stack.enter_context(mock.patch.object(
                    installer.user_config, "status", return_value=[{"ok": True, "reading": "ok", "path": "x"}]))
                stack.enter_context(mock.patch.object(
                    installer.bootstrap, "compute_hosts_status", return_value={"status": "missing", "target": "x"}))
                stack.enter_context(mock.patch.object(installer.bootstrap, "compute_hosts_expected", return_value=False))
                result = installer.cmd_verify(args)
            row = next(c for c in result["checks"] if c["id"] == "host.pyyaml")
            self.assertEqual((row["ok"], result["exit"]), (ok, code), row)
            if not ok:
                self.assertIn("-m pip install --user pyyaml", row["detail"])


def _fake_proc(root, limit, processes, watch_limit=1000):
    """A stand-in /proc: the limit files, and per pid the watches of each of its inotify descriptors."""
    sysctl = root / "sys" / "fs" / "inotify"
    sysctl.mkdir(parents=True)
    (sysctl / "max_user_instances").write_text(f"{limit}\n")
    (sysctl / "max_user_watches").write_text(f"{watch_limit}\n")
    for pid, watches in processes.items():
        fds, infos = root / str(pid) / "fd", root / str(pid) / "fdinfo"
        fds.mkdir(parents=True)
        infos.mkdir()
        (root / str(pid) / "cmdline").write_bytes(b"/opt/program-%d\0--serve\0" % pid)
        for number, count in enumerate(watches):
            (fds / str(number)).symlink_to("anon_inode:inotify")
            (infos / str(number)).write_text("pos:\t0\nflags:\t02004000\n" + "inotify wd:1 ino:2 sdev:3\n" * count)
        (fds / str(len(watches))).symlink_to("/dev/null")
    return root


class InotifyWarningTest(unittest.TestCase):
    """The limits are lowered in a stand-in /proc only; the host's own are never touched."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="inotify-proc-")))

    def test_over_80_percent_warns_and_counts_every_process(self):
        row, = verifier.inotify_warnings(_fake_proc(self.root, 10, {101: [0] * 4, 102: [0] * 5}))
        self.assertEqual((row["id"], row["ok"], row["warning"]), ("host.inotify-instances", True, True))
        self.assertIn("at least 9 of 10", row["detail"])

    def test_watches_nearly_used_up_name_the_program_that_holds_the_most(self):
        proc = _fake_proc(self.root, 10, {101: [3], 102: [60, 20]}, watch_limit=100)
        row, = verifier.inotify_warnings(proc)
        self.assertEqual((row["id"], row["ok"], row["warning"]), ("host.inotify-watches", True, True))
        self.assertIn("at least 83 of 100 inotify watches", row["detail"])
        self.assertIn("80 of them by /opt/program-102 (pid 102)", row["detail"])

    def test_exactly_80_percent_says_nothing(self):
        self.assertEqual(verifier.inotify_warnings(_fake_proc(self.root, 10, {101: [10] * 8}, watch_limit=100)), [])

    def test_another_users_instances_are_not_counted(self):
        proc = _fake_proc(self.root, 10, {101: [100] * 9}, watch_limit=100)
        with mock.patch.object(verifier.os, "getuid", return_value=os.getuid() + 1):
            self.assertEqual(verifier.inotify_warnings(proc), [])

    def test_unreadable_process_is_left_out(self):
        proc = _fake_proc(self.root, 10, {101: [0] * 9})
        (proc / "102").mkdir()  # no fd directory, like a process that has just exited
        self.assertIn("at least 9 of 10", verifier.inotify_warnings(proc)[0]["detail"])

    def test_host_without_the_limit_file_says_nothing(self):
        self.assertEqual(verifier.inotify_warnings(self.root), [])

    def test_verify_prints_one_warning_line_only_when_nearly_full_and_keeps_its_exit(self):
        args = SimpleNamespace(runtimes=["claude"], target=None, scope="global", plugin=False)
        ok_config = {"ok": True, "status": "ok", "path": "x"}
        real = verifier.inotify_warnings
        results = []
        for name, used in (("full", 9), ("quiet", 2)):
            proc = _fake_proc(self.root / name, 10, {101: [0] * used})
            with ExitStack() as stack:
                stack.enter_context(mock.patch.object(
                    installer.verifier, "inotify_warnings", side_effect=lambda: real(proc)))
                stack.enter_context(mock.patch.object(
                    installer.paths, "harness_state_dir", return_value=Path("/nonexistent/hearting-state")))
                stack.enter_context(mock.patch.object(installer.verifier, "run", return_value=[]))
                stack.enter_context(mock.patch.object(installer.routing_config, "validate", return_value=ok_config))
                stack.enter_context(mock.patch.object(
                    installer.report_bundle_config, "validate", return_value=ok_config))
                stack.enter_context(mock.patch.object(
                    installer.user_config, "status", return_value=[{"ok": True, "reading": "ok", "path": "x"}]))
                stack.enter_context(mock.patch.object(
                    installer.bootstrap, "compute_hosts_status", return_value={"status": "missing", "target": "x"}))
                stack.enter_context(mock.patch.object(installer.bootstrap, "compute_hosts_expected", return_value=False))
                stack.enter_context(mock.patch.object(installer, "_panel_off", return_value=None))
                stack.enter_context(mock.patch.object(installer.design_tools_install, "gap", return_value=None))
                stack.enter_context(mock.patch.object(installer, "_personal_setup", return_value=({}, [])))
                results.append(installer.cmd_verify(args))
        full, quiet = results
        warned = [line for line in full["lines"] if "inotify" in line]
        self.assertEqual(len(warned), 1, full["lines"])
        self.assertTrue(warned[0].startswith("⚠ host.inotify-instances "), warned[0])
        self.assertFalse([line for line in quiet["lines"] if "inotify" in line], quiet["lines"])
        self.assertEqual(full["exit"], quiet["exit"])


class HostProbesWarnOnlyContractTest(unittest.TestCase):
    def test_cmd_install_stays_ok_when_both_probes_warn(self):
        args = SimpleNamespace(
            runtimes=["claude"], target=None, scope="global",
            plugin=False, dry_run=False, report_bundle_root=None,
        )
        driver = mock.Mock()
        driver.install.return_value = {"actions": [], "blocked": False}
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                installer, "get_driver", return_value=driver
            ))
            stack.enter_context(mock.patch.object(
                installer.routing_config, "ensure", return_value={
                    "status": "preserved", "path": "/tmp/config",
                    "enabled": ["claude"],
                }))
            stack.enter_context(mock.patch.object(
                installer.report_bundle_config, "ensure", return_value={
                    "status": "preserved", "path": "/tmp/report-bundle.json",
                    "root": "/tmp/reports",
                }))
            stack.enter_context(mock.patch.object(
                installer.bootstrap, "restore_memory", return_value={
                    "action": "skipped", "detail": "present",
                }))
            stack.enter_context(mock.patch.object(
                installer.bootstrap, "install_launchers", return_value=[]
            ))
            stack.enter_context(mock.patch.object(
                installer.host_probes, "run", return_value=[
                    {"id": "host.node", "status": "warning", "detail": "node not found"},
                    {"id": "host.bwrap-userns", "status": "warning", "detail": "userns unavailable"},
                ]
            ))
            stack.enter_context(mock.patch.object(
                installer.node_runtime, "ensure_node", return_value={
                    "id": "host.node-runtime", "status": "warning",
                    "detail": "node install failed: offline",
                }
            ))
            result = installer.cmd_install(args)
        self.assertEqual(result["exit"], installer.EXIT_OK)
        self.assertEqual(
            [c for c in result["checks"] if c["id"].startswith(("environment", "host."))],
            [],
        )

    def test_dry_run_install_keeps_the_node_ensure_dry(self):
        args = SimpleNamespace(
            runtimes=["claude"], target=None, scope="global",
            plugin=False, dry_run=True, report_bundle_root=None,
        )
        driver = mock.Mock()
        driver.install.return_value = {"actions": [], "blocked": False}
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                installer, "get_driver", return_value=driver
            ))
            stack.enter_context(mock.patch.object(
                installer.routing_config, "ensure", return_value={
                    "status": "would-create", "path": "/tmp/config",
                    "enabled": ["claude"],
                }))
            stack.enter_context(mock.patch.object(
                installer.report_bundle_config, "ensure", return_value={
                    "status": "would-create", "path": "/tmp/report-bundle.json",
                    "root": "/tmp/reports",
                }))
            stack.enter_context(mock.patch.object(
                installer.compute_hosts_config, "ensure", return_value={
                    "status": "would-create", "path": "/tmp/compute-hosts.yaml",
                }))
            stack.enter_context(mock.patch.object(
                installer.bootstrap, "install_launchers", return_value=[]
            ))
            stack.enter_context(mock.patch.object(
                installer.host_probes, "run", return_value=[]
            ))
            ensure = stack.enter_context(mock.patch.object(
                installer.node_runtime, "ensure_node", return_value={
                    "id": "host.node-runtime", "status": "would-install",
                    "detail": "no node >= 20.9.0 on PATH",
                }
            ))
            result = installer.cmd_install(args)
        ensure.assert_called_once_with(dry_run=True)
        self.assertEqual(result["exit"], installer.EXIT_OK)


if __name__ == "__main__":
    unittest.main(verbosity=2)
