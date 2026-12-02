#!/usr/bin/env python3
"""Offline preflight and renderer for cert-manager issuers and Certificate."""

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

PARAMETERS = (
    "k3s_bootstrap_config",
    "k3s_version",
    "cert_manager_chart_version",
    "hostname",
    "acme_email",
    "namespace",
    "certificate_name",
    "tls_secret_name",
    "ingress_class",
    "staging_server",
    "production_server",
    "staging_issuer_name",
    "production_issuer_name",
)
TARGETS = ("staging", "production")
HOSTNAME = re.compile(
    r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$"
)
EMAIL = re.compile(r"^[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}$")
NAME = re.compile(r"^[a-z0-9]([-a-z0-9]{0,251}[a-z0-9])?$")
VERSION = re.compile(r"^v\d+\.\d+\.\d+$")
ACME_URL = {
    "staging_server": "https://acme-staging-v02.api.letsencrypt.org/directory",
    "production_server": "https://acme-v02.api.letsencrypt.org/directory",
}


def load_config(path):
    if not path.exists():
        return {}
    if not shutil.which("yq"):
        raise ValueError("a compatible yq is required to read YAML configuration")
    errors = []
    for command in (["yq", "-o=json", ".", str(path)], ["yq", ".", str(path)]):
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
        if result.returncode == 0:
            try:
                config = json.loads(result.stdout)
            except json.JSONDecodeError as error:
                errors.append(str(error))
                continue
            if not isinstance(config, dict):
                raise ValueError("configuration must be a YAML mapping")
            return config
        errors.append(result.stderr.strip())
    raise ValueError(f"cannot read YAML configuration {path}: {'; '.join(errors)}")


def pinned_k3s_version(values, base):
    path = Path(values["k3s_bootstrap_config"])
    if not path.is_absolute():
        path = base / path
    version = load_config(path).get("k3s_version")
    if not version:
        raise ValueError(f"no k3s_version found in {path}")
    return version


def validate(values, base=None):
    errors = []
    for key in PARAMETERS:
        if not isinstance(values.get(key), str) or not values[key].strip():
            errors.append(f"missing {key}")
    if errors:
        raise ValueError("; ".join(errors))
    hostname, email = values["hostname"], values["acme_email"]
    if "<" in hostname or ">" in hostname:
        errors.append("hostname is still a placeholder; supply --hostname")
    elif "*" in hostname:
        errors.append("wildcard hostnames require DNS-01 and are not supported")
    elif not HOSTNAME.match(hostname):
        errors.append("hostname must be a lowercase DNS name")
    if "<" in email or ">" in email:
        errors.append("acme_email is still a placeholder; supply --acme-email")
    elif not EMAIL.match(email):
        errors.append("acme_email is not a valid email address")
    for key in ("namespace", "certificate_name", "tls_secret_name", "ingress_class",
                "staging_issuer_name", "production_issuer_name"):
        if not NAME.match(values[key]):
            errors.append(f"{key} must be a Kubernetes DNS label/name")
    if values["staging_issuer_name"] == values["production_issuer_name"]:
        errors.append("staging and production issuer names must differ")
    if not VERSION.match(values["cert_manager_chart_version"]):
        errors.append("cert_manager_chart_version must be an exact vX.Y.Z pin")
    for key, url in ACME_URL.items():
        if values[key] != url:
            errors.append(f"{key} must be {url}")
    if base is not None:
        try:
            pinned = pinned_k3s_version(values, base)
            if pinned != values["k3s_version"]:
                errors.append(
                    f"k3s_version {values['k3s_version']} differs from pinned K3s {pinned}"
                )
        except ValueError as error:
            errors.append(str(error))
    if errors:
        raise ValueError("; ".join(errors))


def render(values, target):
    issuer = values[f"{target}_issuer_name"]
    return f"""apiVersion: cert-manager.io/v1
kind: ClusterIssuer
metadata:
  name: {issuer}
spec:
  acme:
    server: {values[f"{target}_server"]}
    email: {values["acme_email"]}
    privateKeySecretRef:
      name: {issuer}-account-key
    solvers:
      - http01:
          ingress:
            ingressClassName: {values["ingress_class"]}
---
apiVersion: cert-manager.io/v1
kind: Certificate
metadata:
  name: {values["certificate_name"]}
  namespace: {values["namespace"]}
spec:
  secretName: {values["tls_secret_name"]}
  dnsNames:
    - {values["hostname"]}
  issuerRef:
    group: cert-manager.io
    kind: ClusterIssuer
    name: {issuer}
"""


def parse_arguments(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "Offline preflight and renderer for cert-manager ClusterIssuer and "
            "Certificate manifests. Never contacts a cluster, DNS, or ACME."
        ),
        epilog=(
            "Precedence: command-line options override the companion YAML "
            "(cert-manager-render.yaml in this directory, or --config). "
            "Placeholder hostname/email values are rejected. Render the "
            "staging target first; production only after staging succeeds."
        ),
    )
    parser.add_argument("--config", type=Path, help="override the companion YAML path")
    parser.add_argument(
        "--target", choices=TARGETS, default="staging",
        help="issuer to render (default: staging)",
    )
    parser.add_argument(
        "--preflight", action="store_true",
        help="validate inputs only; render nothing",
    )
    for parameter in PARAMETERS:
        parser.add_argument("--" + parameter.replace("_", "-"))
    arguments = parser.parse_args(argv)
    path = arguments.config or Path(__file__).with_suffix(".yaml")
    try:
        values = load_config(path)
    except (ValueError, subprocess.SubprocessError) as error:
        parser.error(str(error))
    unknown = sorted(set(values) - set(PARAMETERS))
    if unknown:
        parser.error("unknown configuration keys: " + ", ".join(unknown))
    for parameter in PARAMETERS:
        supplied = getattr(arguments, parameter)
        if supplied is not None:
            values[parameter] = supplied
    try:
        validate(values, path.resolve().parent)
    except ValueError as error:
        parser.error(str(error))
    return values, arguments


def main(argv=None):
    values, arguments = parse_arguments(argv)
    if arguments.preflight:
        print("preflight OK", file=sys.stderr)
    else:
        sys.stdout.write(render(values, arguments.target))
    return 0


if __name__ == "__main__":
    sys.exit(main())
