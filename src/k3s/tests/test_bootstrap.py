import contextlib
import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "k3s-bootstrap.py"
spec = importlib.util.spec_from_file_location("k3s_bootstrap", SCRIPT)
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.installer = b"#!/bin/sh\nexit 0\n"
        self.values = {
            "k3s_version": "v1.37.2+k3s1",
            "installer_url": "https://example.invalid/install.sh",
            "installer_sha256": hashlib.sha256(self.installer).hexdigest(),
            "config_path": str(root / "etc" / "config.yaml"),
            "data_dir": str(root / "data"),
            "binary_path": str(root / "bin" / "k3s"),
            "service_name": "k3s",
            "kubeconfig_mode": "0600",
        }

    def parse(self, *arguments):
        with mock.patch.object(bootstrap, "load_config", return_value=self.values):
            return bootstrap.parse_arguments(list(arguments))

    def test_command_line_overrides_config(self):
        values, apply = self.parse("--service-name", "k3s-other")
        self.assertEqual(values["service_name"], "k3s-other")
        self.assertFalse(apply)

    def test_apply_requires_private_api_confirmation(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.parse("--apply")

    def test_invalid_or_unknown_values_are_rejected(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.parse("--kubeconfig-mode", "0644")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.parse("--installer-url", "https://example.invalid/install.sh?token=secret")
        with mock.patch.object(bootstrap, "load_config", return_value={**self.values, "unexpected": 1}):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                bootstrap.parse_arguments([])

    def test_companion_yaml_is_loaded(self):
        if not bootstrap.shutil.which("yq"):
            self.skipTest("yq is unavailable")
        values, apply = bootstrap.parse_arguments([])
        self.assertEqual(values["kubeconfig_mode"], "0600")
        self.assertEqual(values["config_path"], str(SCRIPT.parents[2] / "tmp/k3s/etc/config.yaml"))
        self.assertEqual(values["data_dir"], str(SCRIPT.parents[2] / "tmp/k3s/data"))
        self.assertEqual(values["binary_path"], str(SCRIPT.parents[2] / "tmp/k3s/bin/k3s"))
        self.assertFalse(apply)

    def test_relative_cli_path_uses_working_directory(self):
        values, _ = self.parse("--data-dir", "tmp/k3s-cli")
        self.assertEqual(values["data_dir"], str((Path.cwd() / "tmp/k3s-cli").resolve()))

    def test_supports_both_yq_interfaces(self):
        path = Path(self.directory.name) / "settings.yaml"
        path.touch()
        success = SimpleNamespace(returncode=0, stdout=json.dumps(self.values), stderr="")
        failure = SimpleNamespace(returncode=1, stdout="", stderr="unsupported option")
        with mock.patch.object(bootstrap.shutil, "which", return_value="/usr/bin/yq"):
            with mock.patch.object(bootstrap.subprocess, "run", return_value=success) as run:
                self.assertEqual(bootstrap.load_config(path), self.values)
                self.assertEqual(run.call_args.args[0][:2], ["yq", "-o=json"])
            with mock.patch.object(bootstrap.subprocess, "run", side_effect=[failure, success]) as run:
                self.assertEqual(bootstrap.load_config(path), self.values)
                self.assertEqual(run.call_args.args[0][:2], ["yq", "."])

    def test_install_requires_root(self):
        with mock.patch.object(bootstrap.os, "geteuid", return_value=1000):
            with self.assertRaisesRegex(RuntimeError, "run as root"):
                bootstrap.install(self.values)

    def test_existing_data_is_not_overwritten(self):
        Path(self.values["data_dir"]).mkdir()
        with mock.patch.object(bootstrap.os, "geteuid", return_value=0), mock.patch.object(
            bootstrap.shutil, "which", return_value="/usr/bin/systemctl"
        ):
            with self.assertRaisesRegex(RuntimeError, "refusing to overwrite"):
                bootstrap.install(self.values)

    def test_existing_service_is_not_overwritten(self):
        with mock.patch.object(bootstrap.os, "geteuid", return_value=0), mock.patch.object(
            bootstrap.shutil, "which", return_value="/usr/bin/systemctl"
        ), mock.patch.object(bootstrap, "service_exists", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "existing service"):
                bootstrap.install(self.values)

    def test_bad_installer_hash_does_not_write_config(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.geturl.return_value = self.values["installer_url"]
        response.read.return_value = b"unexpected"
        with mock.patch.object(bootstrap.os, "geteuid", return_value=0), mock.patch.object(
            bootstrap.shutil, "which", return_value="/usr/bin/systemctl"
        ), mock.patch.object(bootstrap, "service_exists", return_value=False), mock.patch.object(
            bootstrap, "urlopen", return_value=response
        ):
            with self.assertRaisesRegex(RuntimeError, "SHA-256"):
                bootstrap.install(self.values)
        self.assertFalse(Path(self.values["config_path"]).exists())

    def test_partial_install_is_not_marked_complete_or_removed(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.geturl.return_value = self.values["installer_url"]
        response.read.return_value = self.installer
        with mock.patch.object(bootstrap.os, "geteuid", return_value=0), mock.patch.object(
            bootstrap.shutil, "which", return_value="/usr/bin/systemctl"
        ), mock.patch.object(bootstrap, "service_exists", return_value=False), mock.patch.object(
            bootstrap, "urlopen", return_value=response
        ), mock.patch.object(
            bootstrap.subprocess, "run", side_effect=bootstrap.subprocess.CalledProcessError(1, "sh")
        ):
            with self.assertRaises(bootstrap.subprocess.CalledProcessError):
                bootstrap.install(self.values)
        self.assertTrue(Path(self.values["config_path"]).is_file())
        self.assertFalse((Path(self.values["data_dir"]) / ".posse-k3s-bootstrap.json").exists())

    def test_install_and_repeat_are_safe(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.geturl.return_value = self.values["installer_url"]
        response.read.return_value = self.installer

        def fake_run(command, **kwargs):
            if command[0] == "sh":
                self.assertEqual(command[2:], ["server", "--config", self.values["config_path"]])
                self.assertEqual(kwargs["env"]["INSTALL_K3S_VERSION"], self.values["k3s_version"])
                self.assertNotIn("K3S_URL", kwargs["env"])
                self.assertNotIn("INSTALL_K3S_SKIP_START", kwargs["env"])
                binary = Path(self.values["binary_path"])
                self.assertTrue(binary.parent.is_dir())
                binary.touch()
                return SimpleNamespace(returncode=0)
            return SimpleNamespace(returncode=0, stdout=f"k3s version {self.values['k3s_version']} (test)\n")

        with mock.patch.object(bootstrap.os, "geteuid", return_value=0), mock.patch.object(
            bootstrap.shutil, "which", return_value="/usr/bin/systemctl"
        ), mock.patch.object(bootstrap, "service_exists", return_value=False), mock.patch.object(
            bootstrap, "systemctl", return_value=SimpleNamespace(returncode=0)
        ), mock.patch.object(bootstrap, "urlopen", return_value=response) as download, mock.patch.object(
            bootstrap.subprocess, "run", side_effect=fake_run
        ) as run, mock.patch.dict(bootstrap.os.environ, {
            "K3S_URL": "https://unexpected.invalid", "INSTALL_K3S_SKIP_START": "true"
        }):
            bootstrap.install(self.values)
            bootstrap.install(self.values)
        self.assertEqual(download.call_count, 1)
        self.assertEqual(sum(call.args[0][0] == "sh" for call in run.call_args_list), 1)
        config = json.loads(Path(self.values["config_path"]).read_text())
        self.assertEqual(config["write-kubeconfig-mode"], "0600")
        self.assertEqual(config["data-dir"], self.values["data_dir"])


if __name__ == "__main__":
    unittest.main()