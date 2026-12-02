import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "remark42-deploy.py"
spec = importlib.util.spec_from_file_location("remark42_deploy", SCRIPT)
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


class Remark42DeployTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = deploy.load_contract()
        cls.chart = deploy.load_yaml(deploy.CHART_VALUES)
        cls.values = {
            "image": cls.chart["image"],
            "settings": {
                "url": "https://remark42.example.test",
                "site": "test-site",
                "auth": {"anonymous": False},
            },
            "secret": {"name": "remark42-auth", "key": "SECRET", "env": []},
            "storage": {"requestedSize": "5Gi", "className": "local-path", "keepPvc": True},
            "strategy": {"type": "Recreate"},
            "ingress": {
                "enabled": True,
                "className": cls.contract["ingress_class"],
                "hosts": [{"host": "remark42.example.test", "paths": [{"path": "/", "pathType": "Prefix"}]}],
                "tls": [{"hosts": ["remark42.example.test"], "secretName": cls.contract["tls_secret_name"]}],
            },
        }

    def test_valid_values_use_chart_image_and_certificate_contract(self):
        references = deploy.validate_values(self.values, self.contract, self.chart)
        self.assertEqual(references, [("remark42-auth", "SECRET")])

    def test_offline_render_fixture_uses_certificate_contract_names(self):
        fixture = deploy.load_yaml(deploy.CHART_DIR / "tests/render-values.yaml")
        self.assertEqual(fixture["ingress"]["className"], self.contract["ingress_class"])
        self.assertEqual(
            fixture["ingress"]["tls"][0]["secretName"], self.contract["tls_secret_name"]
        )
        self.assertEqual(fixture["ingress"]["hosts"][0]["host"], fixture["ingress"]["tls"][0]["hosts"][0])

    def test_rejects_placeholder_hostname_and_mismatched_tls(self):
        values = {**self.values, "settings": {**self.values["settings"], "url": "https://<APPROVED_HOSTNAME>"}}
        with self.assertRaisesRegex(ValueError, "hostname"):
            deploy.validate_values(values, self.contract, self.chart)
        values = {**self.values, "ingress": {**self.values["ingress"], "tls": [
            {"hosts": ["remark42.example.test"], "secretName": "wrong-tls"}
        ]}}
        with self.assertRaisesRegex(ValueError, "TLS"):
            deploy.validate_values(values, self.contract, self.chart)

    def test_rejects_replica_and_strategy_changes(self):
        for values in (
            {**self.values, "replicaCount": 2},
            {**self.values, "strategy": {"type": "RollingUpdate"}},
        ):
            with self.subTest(values=values):
                with self.assertRaisesRegex(ValueError, "replica|Recreate"):
                    deploy.validate_values(values, self.contract, self.chart)

    def test_rejects_a_different_image_digest(self):
        values = {**self.values, "image": {**self.chart["image"], "digest": "sha256:" + "0" * 64}}
        with self.assertRaisesRegex(ValueError, "approved immutable digest"):
            deploy.validate_values(values, self.contract, self.chart)

    def test_rejects_literal_secret_payload_fields(self):
        values = {**self.values, "secret": {**self.values["secret"], "data": {"SECRET": "not-allowed"}}}
        with self.assertRaisesRegex(ValueError, "unsupported fields"):
            deploy.validate_values(values, self.contract, self.chart)

    def test_certificate_must_match_ingress_and_be_ready(self):
        certificate = {
            "spec": {
                "secretName": self.contract["tls_secret_name"],
                "dnsNames": ["remark42.example.test"],
                "issuerRef": {"name": self.contract["staging_issuer_name"]},
            },
            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
        }
        args = SimpleNamespace(
            approve_production_issuer=False,
            kubeconfig="/secure/kubeconfig",
            context="approved",
            namespace="remark42",
        )
        with mock.patch.object(deploy, "read_json", return_value=certificate):
            deploy.verify_certificate(args, self.values, self.contract)
        for update, error in (
            ({"spec": {**certificate["spec"], "dnsNames": ["other.example.test"]}}, "hostname"),
            ({"status": {"conditions": []}}, "not Ready"),
        ):
            changed = {**certificate, **update}
            with mock.patch.object(deploy, "read_json", return_value=changed):
                with self.assertRaisesRegex(RuntimeError, error):
                    deploy.verify_certificate(args, self.values, self.contract)

    def test_production_certificate_requires_explicit_approval(self):
        certificate = {
            "spec": {
                "secretName": self.contract["tls_secret_name"],
                "dnsNames": ["remark42.example.test"],
                "issuerRef": {"name": self.contract["production_issuer_name"]},
            },
            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
        }
        args = SimpleNamespace(
            approve_production_issuer=False,
            kubeconfig="/secure/kubeconfig",
            context="approved",
            namespace="remark42",
        )
        with mock.patch.object(deploy, "read_json", return_value=certificate):
            with self.assertRaisesRegex(RuntimeError, "approve-production-issuer"):
                deploy.verify_certificate(args, self.values, self.contract)
            args.approve_production_issuer = True
            deploy.verify_certificate(args, self.values, self.contract)

    def test_live_actions_require_every_explicit_approval_input(self):
        args = SimpleNamespace(
            kubeconfig="/protected/kubeconfig",
            context="approved",
            namespace="remark42",
            expected_context="approved",
            expected_server=None,
            approve_cluster="approved",
        )
        deploy.validate_live_arguments(args, self.contract)
        for field, value, message in (
            ("kubeconfig", None, "--kubeconfig"),
            ("context", None, "--context"),
            ("approve_cluster", None, "--approve-cluster"),
            ("namespace", "default", "namespace"),
            ("approve_cluster", "unexpected", "exactly match"),
        ):
            changed = vars(args).copy()
            changed[field] = value
            with self.subTest(field=field, value=value):
                with self.assertRaisesRegex(ValueError, message):
                    deploy.validate_live_arguments(SimpleNamespace(**changed), self.contract)

    def test_preflight_refuses_missing_inputs_before_cluster_commands(self):
        args = SimpleNamespace(
            kubeconfig=None,
            context="approved",
            namespace="remark42",
            expected_context="approved",
            expected_server=None,
            approve_cluster="approved",
            values="/not/read/before/input/validation.yaml",
        )
        with mock.patch.object(deploy, "command_output") as command:
            with self.assertRaisesRegex(ValueError, "--kubeconfig"):
                deploy.preflight(args)
            args.kubeconfig = "/protected/kubeconfig"
            args.context = None
            with self.assertRaisesRegex(ValueError, "--context"):
                deploy.preflight(args)
            args.context = "approved"
            args.approve_cluster = None
            with self.assertRaisesRegex(ValueError, "--approve-cluster"):
                deploy.preflight(args)
            args.approve_cluster = "approved"
            args.namespace = "default"
            with self.assertRaisesRegex(ValueError, "namespace"):
                deploy.preflight(args)
        command.assert_not_called()

    def test_environment_values_must_live_outside_the_repository(self):
        with self.assertRaisesRegex(ValueError, "outside the Git repository"):
            deploy.validate_values_path(deploy.CHART_DIR / "tests/render-values.yaml")
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.yaml"
            values.write_text("settings: {}\n")
            self.assertEqual(deploy.validate_values_path(values), values.resolve())

    def test_expected_server_mismatch_is_refused(self):
        args = SimpleNamespace(
            kubeconfig="/protected/kubeconfig",
            context="approved",
            namespace="remark42",
            expected_context=None,
            expected_server="https://cluster.example.test:6443",
            approve_cluster="https://cluster.example.test:6443",
        )
        deploy.validate_live_arguments(args, self.contract)
        with self.assertRaisesRegex(ValueError, "does not match"):
            deploy.verify_cluster_identity(args, "https://other.example.test:6443")
        args.expected_server = None
        args.expected_context = "approved"
        args.context = "unexpected"
        with self.assertRaisesRegex(ValueError, "selected context"):
            deploy.verify_cluster_identity(args, "https://cluster.example.test:6443")

    def test_kubeconfig_must_exist_and_be_owner_only(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config"
            with self.assertRaisesRegex(ValueError, "missing or unreadable"):
                deploy.verify_kubeconfig(path)
            path.write_text("test")
            path.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "owner"):
                deploy.verify_kubeconfig(path)
            path.chmod(0o600)
            deploy.verify_kubeconfig(path)


if __name__ == "__main__":
    unittest.main()
