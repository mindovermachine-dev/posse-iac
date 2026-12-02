import contextlib
import importlib.util
import io
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "cert-manager-render.py"
spec = importlib.util.spec_from_file_location("cert_manager_render", SCRIPT)
render = importlib.util.module_from_spec(spec)
spec.loader.exec_module(render)

INPUTS = ["--hostname", "remark42.example.com", "--acme-email", "operator@example.com"]
CHART_VALUES = ROOT.parents[0] / "helm/remark42/tests/render-values.yaml"


def run(*arguments):
    return render.parse_arguments(list(arguments))


class CertManagerTests(unittest.TestCase):
    def rendered(self, target):
        values, _ = run(*INPUTS)
        return values, render.render(values, target)

    def test_placeholders_and_missing_inputs_are_rejected(self):
        for arguments in ([], ["--hostname", "remark42.example.com"], ["--acme-email", "a@example.com"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                run(*arguments)

    def test_invalid_inputs_are_rejected(self):
        for flag, value in (
            ("--hostname", "*.example.com"),
            ("--hostname", "Not A Host"),
            ("--acme-email", "not-an-email"),
            ("--cert-manager-chart-version", "latest"),
            ("--ingress-class", "nginx;x"),
            ("--k3s-version", "v1.0.0+k3s1"),
            ("--staging-server", "https://example.invalid/directory"),
        ):
            with self.subTest(flag=flag, value=value):
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    run(*INPUTS, flag, value)

    def test_issuer_server_urls_and_class(self):
        _, staging = self.rendered("staging")
        _, production = self.rendered("production")
        self.assertIn("https://acme-staging-v02.api.letsencrypt.org/directory", staging)
        self.assertNotIn("acme-v02.api", staging)
        self.assertIn("https://acme-v02.api.letsencrypt.org/directory", production)
        self.assertNotIn("staging", production)
        for text in (staging, production):
            self.assertIn("ingressClassName: traefik", text)
            self.assertNotIn("dns01", text)

    def test_certificate_matches_remark42_ingress_values(self):
        values, text = self.rendered("staging")
        chart = CHART_VALUES.read_text()
        self.assertIn(f"secretName: {values['tls_secret_name']}", chart)
        self.assertIn(f"secretName: {values['tls_secret_name']}", text)
        self.assertIn("    - remark42.example.com", text)
        self.assertIn("  namespace: remark42", text)
        self.assertIn("name: letsencrypt-staging\n", text.split("kind: Certificate")[1])

    def test_pins_match_k3s_and_docs(self):
        values, _ = run(*INPUTS)
        self.assertEqual(values["k3s_version"], render.pinned_k3s_version(values, ROOT))
        guide = (ROOT.parents[1] / "docs/content/delivery/cert-manager.md").read_text()
        self.assertIn(values["cert_manager_chart_version"], guide)
        self.assertRegex(guide, r"(?i)staging[^\n]*before[^\n]*production")
        for text in ("port 80", "port 443"):
            self.assertIn(text, guide)

    def test_committed_files_hold_no_real_hostnames_or_secrets(self):
        config = (ROOT / "cert-manager-render.yaml").read_text()
        self.assertIn("<APPROVED_HOSTNAME>", config)
        self.assertIn("<ACME_CONTACT_EMAIL>", config)
        for path in ROOT.rglob("*.yaml"):
            self.assertIsNone(re.search(r"BEGIN [A-Z ]*PRIVATE KEY", path.read_text()))


if __name__ == "__main__":
    unittest.main()
