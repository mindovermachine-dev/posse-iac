#!/usr/bin/env python3
"""Offline render and explicitly guarded operator actions for Remark42."""

import argparse
import json
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit


DEPLOY_DIR = Path(__file__).resolve().parent
REPO_ROOT = DEPLOY_DIR.parents[3]
CHART_DIR = DEPLOY_DIR.parent
CERT_CONFIG = REPO_ROOT / "src/cert-manager/cert-manager-render.yaml"
CHART_VALUES = CHART_DIR / "values.yaml"
RELEASE = "remark42"
HOSTNAME = re.compile(
    r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$"
)
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
KUBE_NAME = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
SECRET_KEY = re.compile(r"^[A-Za-z0-9._-]+$")
STORAGE_SIZE = re.compile(r"^[1-9][0-9]*(?:Ei|Pi|Ti|Gi|Mi|Ki|E|P|T|G|M|k)?$")


def load_yaml(path):
    """Load a YAML mapping using the repository's existing yq dependency."""
    if not Path(path).is_file():
        raise ValueError(f"values/configuration file does not exist: {path}")
    if not shutil.which("yq"):
        raise ValueError("a compatible yq is required to read YAML files")
    errors = []
    for command in (["yq", "-o=json", ".", str(path)], ["yq", ".", str(path)]):
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
        if result.returncode == 0:
            try:
                data = json.loads(result.stdout)
            except json.JSONDecodeError as error:
                errors.append(str(error))
                continue
            if isinstance(data, dict):
                return data
            raise ValueError(f"YAML file must contain a mapping: {path}")
        errors.append("yq could not convert YAML to JSON")
    raise ValueError(f"cannot parse YAML file {path}: {'; '.join(errors)}")


def load_contract():
    return load_yaml(CERT_CONFIG)


def reject_unknown(mapping, allowed, label, errors):
    if isinstance(mapping, dict):
        unknown = sorted(set(mapping) - set(allowed))
        if unknown:
            errors.append(f"{label} contains unsupported fields: {', '.join(unknown)}")


def validate_values(values, contract, chart_defaults):
    errors = []
    reject_unknown(
        values,
        {
            "image", "settings", "secret", "storage", "strategy", "ingress",
            "replicaCount", "replicas", "nameOverride", "fullnameOverride",
        },
        "values",
        errors,
    )
    settings = values.get("settings") if isinstance(values.get("settings"), dict) else {}
    ingress = values.get("ingress") if isinstance(values.get("ingress"), dict) else {}
    storage = values.get("storage") if isinstance(values.get("storage"), dict) else {}
    secret = values.get("secret") if isinstance(values.get("secret"), dict) else {}
    strategy = values.get("strategy") if isinstance(values.get("strategy"), dict) else {}
    image = values.get("image") if isinstance(values.get("image"), dict) else {}

    reject_unknown(image, {"repository", "digest", "pullPolicy"}, "image", errors)
    if image.get("pullPolicy") not in (None, "Always", "IfNotPresent", "Never"):
        errors.append("image.pullPolicy must be a supported Kubernetes image pull policy")
    reject_unknown(settings, {"url", "site", "auth"}, "settings", errors)
    reject_unknown(storage, {"requestedSize", "className", "persistentVolumeClaimName", "keepPvc"}, "storage", errors)
    reject_unknown(secret, {"name", "key", "env"}, "secret", errors)
    reject_unknown(strategy, {"type"}, "strategy", errors)
    reject_unknown(ingress, {"enabled", "className", "hosts", "tls"}, "ingress", errors)
    auth_settings = settings.get("auth") if isinstance(settings.get("auth"), dict) else {}
    reject_unknown(auth_settings, {"anonymous"}, "settings.auth", errors)
    for entry in secret.get("env") or []:
        reject_unknown(entry, {"name", "key"}, "secret.env[]", errors)
    for host_entry in ingress.get("hosts") or []:
        reject_unknown(host_entry, {"host", "paths"}, "ingress.hosts[]", errors)
        if isinstance(host_entry, dict):
            for path_entry in host_entry.get("paths") or []:
                reject_unknown(path_entry, {"path", "pathType"}, "ingress.hosts[].paths[]", errors)
    for tls_entry in ingress.get("tls") or []:
        reject_unknown(tls_entry, {"hosts", "secretName"}, "ingress.tls[]", errors)

    url = settings.get("url")
    try:
        parsed_url = urlsplit(url) if isinstance(url, str) else None
        url_port = parsed_url.port if parsed_url else None
    except ValueError:
        parsed_url, url_port = None, None
    site = settings.get("site")
    if (
        not parsed_url
        or parsed_url.scheme != "https"
        or not parsed_url.hostname
        or parsed_url.username
        or parsed_url.password
        or url_port not in (None, 443)
    ):
        errors.append("settings.url must be an https URL for the approved hostname")
    elif "<" in parsed_url.hostname or not HOSTNAME.fullmatch(parsed_url.hostname):
        errors.append("settings.url hostname must be a real lowercase DNS hostname")
    if not isinstance(site, str) or not site.strip() or "<" in site or ">" in site:
        errors.append("settings.site must contain the operator-approved site ID")
    if auth_settings.get("anonymous", False) is not False:
        errors.append("settings.auth.anonymous must remain false")

    hosts = ingress.get("hosts") or []
    tls = ingress.get("tls") or []
    host = hosts[0].get("host") if len(hosts) == 1 and isinstance(hosts[0], dict) else None
    tls_hosts = tls[0].get("hosts") if len(tls) == 1 and isinstance(tls[0], dict) else []
    tls_secret = tls[0].get("secretName") if len(tls) == 1 and isinstance(tls[0], dict) else None
    if ingress.get("enabled") is not True:
        errors.append("ingress.enabled must be true")
    if ingress.get("className") != contract.get("ingress_class"):
        errors.append("ingress.className must match the certificate contract")
    if not isinstance(host, str) or not HOSTNAME.fullmatch(host) or "<" in host:
        errors.append("ingress.hosts must contain one approved DNS hostname")
    if parsed_url and parsed_url.hostname != host:
        errors.append("settings.url hostname and ingress hostname must match")
    if tls_hosts != [host] or tls_secret != contract.get("tls_secret_name"):
        errors.append("ingress TLS host and Secret must match the certificate contract")

    if not isinstance(secret.get("name"), str) or not KUBE_NAME.fullmatch(secret["name"]):
        errors.append("secret.name must reference a pre-created authentication Secret")
    if not isinstance(secret.get("key", "SECRET"), str) or not SECRET_KEY.fullmatch(
        secret.get("key", "SECRET")
    ):
        errors.append("secret.key must reference the required Remark42 SECRET key")
    references = [(secret.get("name", ""), secret.get("key", "SECRET"))]
    for entry in secret.get("env") or []:
        if not isinstance(entry, dict):
            errors.append("each secret.env entry must contain name and key references")
            continue
        name, key = entry.get("name"), entry.get("key")
        if not isinstance(name, str) or not ENV_NAME.fullmatch(name):
            errors.append("secret.env[].name must be a valid environment variable name")
        if not isinstance(key, str) or not SECRET_KEY.fullmatch(key):
            errors.append("secret.env[].key must reference a Secret key")
        if isinstance(name, str) and isinstance(key, str):
            references.append((secret.get("name", ""), key))

    default_image = chart_defaults.get("image", {})
    if image.get("repository") != default_image.get("repository"):
        errors.append("image.repository must match the project chart")
    if image.get("digest") != default_image.get("digest"):
        errors.append("image.digest must match the chart's approved immutable digest")

    if any(type(values.get(name, 1)) is not int or values.get(name, 1) != 1
           for name in ("replicaCount", "replicas")):
        errors.append("deployment must use exactly one replica")
    if strategy and strategy.get("type") != "Recreate":
        errors.append("strategy.type must be Recreate")
    if values.get("nameOverride") or values.get("fullnameOverride"):
        errors.append("name overrides are unsupported by the guarded operator commands")
    if storage.get("keepPvc") is not True:
        errors.append("storage.keepPvc must be true")
    if storage.get("persistentVolumeClaimName"):
        if not isinstance(storage["persistentVolumeClaimName"], str):
            errors.append("storage.persistentVolumeClaimName must be a PVC name")
    elif (
        not isinstance(storage.get("requestedSize"), str)
        or not STORAGE_SIZE.fullmatch(storage["requestedSize"])
    ):
        errors.append("storage.requestedSize must be a Kubernetes storage quantity")
    if storage.get("className") is not None and not isinstance(storage.get("className"), str):
        errors.append("storage.className must be a storage class name")
    if isinstance(storage.get("className"), str) and (
        not storage["className"] or "<" in storage["className"] or ">" in storage["className"]
    ):
        errors.append("storage.className must be an approved storage class, not a placeholder")

    if errors:
        raise ValueError("; ".join(errors))
    return references


def validate_live_arguments(args, contract):
    if not args.kubeconfig:
        raise ValueError("--kubeconfig is required; the current/default kubeconfig is never used")
    if not args.context:
        raise ValueError("--context is required; the current/default context is never used")
    if not args.namespace:
        raise ValueError("--namespace is required")
    if args.namespace != contract.get("namespace"):
        raise ValueError(
            f"namespace must be {contract.get('namespace')} from the certificate contract"
        )
    expected_context = args.expected_context
    expected_server = args.expected_server
    if bool(expected_context) == bool(expected_server):
        raise ValueError("provide exactly one of --expected-context or --expected-server")
    expected = expected_context or expected_server
    if not args.approve_cluster:
        raise ValueError("--approve-cluster is required as explicit operator approval")
    if args.approve_cluster != expected:
        raise ValueError("--approve-cluster must exactly match the expected cluster identity")


def validate_values_path(path):
    try:
        resolved = Path(path).resolve(strict=True)
    except OSError as error:
        raise ValueError(f"environment values file is missing or unreadable: {path}") from error
    if not resolved.is_file():
        raise ValueError("environment values path must be a regular file")
    if resolved.is_relative_to(REPO_ROOT):
        raise ValueError("environment-specific values must be kept outside the Git repository")
    return resolved


def verify_cluster_identity(args, actual_server):
    if args.expected_context and args.context != args.expected_context:
        raise ValueError("selected context does not match the operator-approved context")
    if args.expected_server and actual_server != args.expected_server:
        raise ValueError("selected context server does not match --expected-server")


def verify_kubeconfig(path):
    config_path = Path(path)
    if not config_path.is_absolute():
        raise ValueError("--kubeconfig must be an absolute path to the protected kubeconfig")
    try:
        metadata = config_path.stat()
    except OSError as error:
        raise ValueError(f"kubeconfig is missing or unreadable: {config_path}") from error
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
        raise ValueError("kubeconfig must be a regular file accessible only by its owner (mode 0600)")


def command_output(command, label):
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"{label} failed (exit {result.returncode})")
    return result.stdout


def kubectl_args(args):
    return [
        "kubectl",
        "--kubeconfig",
        str(args.kubeconfig),
        "--context",
        args.context,
        "--namespace",
        args.namespace,
    ]


def kubectl_cluster_args(args):
    return [
        "kubectl",
        "--kubeconfig",
        str(args.kubeconfig),
        "--context",
        args.context,
    ]


def helm_args(args):
    return [
        "--kubeconfig",
        str(args.kubeconfig),
        "--kube-context",
        args.context,
        "--namespace",
        args.namespace,
    ]


def read_json(command, label):
    try:
        return json.loads(command_output(command, label))
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{label} returned invalid JSON") from error


def verify_cluster(args):
    validate_live_arguments(args, load_contract())
    verify_kubeconfig(args.kubeconfig)
    config_command = [
        "kubectl",
        "--kubeconfig",
        str(args.kubeconfig),
        "config",
        "get-contexts",
        "--output=name",
    ]
    contexts = command_output(config_command, "kubeconfig context lookup").splitlines()
    if args.context not in contexts:
        raise ValueError(f"context {args.context!r} is absent from the specified kubeconfig")
    identity = command_output(
        [
            "kubectl",
            "--kubeconfig",
            str(args.kubeconfig),
            "config",
            "view",
            "--minify",
            "--context",
            args.context,
            "-o",
            "jsonpath={.clusters[0].cluster.server}",
        ],
        "cluster identity lookup",
    ).strip()
    verify_cluster_identity(args, identity)
    print(f"Verified selected context {args.context} against the approved cluster identity.")


def verify_secret(args, name, keys, label):
    result = read_json(
        kubectl_args(args) + ["get", "secret", name, "-o", "json"], f"{label} Secret lookup"
    )
    available = result.get("data") or {}
    missing = sorted(set(keys) - set(available))
    if missing:
        raise RuntimeError(f"{label} Secret {name} is missing required key references: {', '.join(missing)}")
    print(f"Verified {label} Secret {name}; key references: {', '.join(sorted(set(keys)))}")


def verify_certificate(args, values, contract):
    certificate = read_json(
        kubectl_args(args)
        + ["get", "certificate", contract["certificate_name"], "-o", "json"],
        "Certificate lookup",
    )
    spec = certificate.get("spec") or {}
    host = values["ingress"]["hosts"][0]["host"]
    if spec.get("secretName") != contract["tls_secret_name"]:
        raise RuntimeError("Certificate does not target the TLS Secret required by the chart")
    if spec.get("dnsNames") != [host]:
        raise RuntimeError("Certificate hostname does not match the Remark42 ingress hostname")
    issuer = (spec.get("issuerRef") or {}).get("name")
    if issuer not in (contract["staging_issuer_name"], contract["production_issuer_name"]):
        raise RuntimeError("Certificate issuer does not match the configured staging/production contract")
    if issuer == contract["production_issuer_name"] and not args.approve_production_issuer:
        raise RuntimeError(
            "production Certificate requires explicit --approve-production-issuer operator approval"
        )
    ready = any(
        condition.get("type") == "Ready" and condition.get("status") == "True"
        for condition in (certificate.get("status") or {}).get("conditions", [])
    )
    if not ready:
        raise RuntimeError(f"Certificate {contract['certificate_name']} is not Ready")
    print(f"Verified Certificate {contract['certificate_name']} is Ready for {host}; issuer: {issuer}.")


def verify_storage(args, values, release_exists):
    storage = values["storage"]
    claim = storage.get("persistentVolumeClaimName")
    if claim:
        result = read_json(
            kubectl_args(args) + ["get", "pvc", claim, "-o", "json"], "PVC lookup"
        )
        phase = result.get("status", {}).get("phase")
        if phase != "Bound":
            raise RuntimeError(f"existing PVC {claim} is not Bound (phase: {phase or 'unknown'})")
        print(f"Verified existing PVC {claim} is Bound.")
        return

    class_name = storage.get("className")
    classes = read_json(
        kubectl_cluster_args(args) + ["get", "storageclass", "-o", "json"],
        "storage class lookup",
    ).get("items", [])
    if class_name:
        if class_name not in {item.get("metadata", {}).get("name") for item in classes}:
            raise RuntimeError(f"storage class {class_name} does not exist")
        print(f"Verified storage class {class_name}.")
    else:
        default_classes = [
            item
            for item in classes
            if item.get("metadata", {}).get("annotations", {}).get(
                "storageclass.kubernetes.io/is-default-class"
            )
            == "true"
        ]
        if not default_classes:
            raise RuntimeError("no storage class is configured and no default storage class exists")
        print("Verified a default storage class is available.")

    if release_exists:
        result = read_json(
            kubectl_args(args) + ["get", "pvc", RELEASE, "-o", "json"], "chart PVC lookup"
        )
        phase = result.get("status", {}).get("phase")
        if phase != "Bound":
            raise RuntimeError(f"chart PVC {RELEASE} is not Bound (phase: {phase or 'unknown'})")
        print(f"Verified chart PVC {RELEASE} is Bound.")


def verify_release(args):
    releases = read_json(
        ["helm", "list"] + helm_args(args) + ["--output", "json"], "Helm release lookup"
    )
    release = next((item for item in releases if item.get("name") == RELEASE), None)
    if release is None:
        print(f"Helm release {RELEASE} is not installed; preflight is ready for first install.")
        return False
    if release.get("status") != "deployed":
        raise RuntimeError(f"Helm release {RELEASE} is not deployed (status: {release.get('status')})")
    chart = release.get("chart", "")
    if not chart.startswith("remark42-"):
        raise RuntimeError(f"Helm release {RELEASE} does not use the project-owned Remark42 chart")
    print(f"Verified Helm release {RELEASE} is deployed from chart {chart}.")
    return True


def preflight(args):
    contract = load_contract()
    validate_live_arguments(args, contract)
    verify_kubeconfig(args.kubeconfig)
    args.values = validate_values_path(args.values)
    values = load_yaml(args.values)
    chart_defaults = load_yaml(CHART_VALUES)
    references = validate_values(values, contract, chart_defaults)
    validate_live_arguments(args, contract)
    verify_cluster(args)
    command_output(kubectl_args(args) + ["cluster-info"], "cluster reachability check")
    command_output(kubectl_args(args) + ["get", "namespace", args.namespace], "namespace check")
    print(f"Verified namespace {args.namespace} exists.")

    auth_name = values["secret"]["name"]
    auth_keys = [values["secret"].get("key", "SECRET")] + [
        key for _, key in references[1:]
    ]
    verify_secret(args, auth_name, auth_keys, "authentication")
    tls_name = contract["tls_secret_name"]
    verify_secret(args, tls_name, ["tls.crt", "tls.key"], "TLS")
    verify_certificate(args, values, contract)
    release_exists = verify_release(args)
    verify_storage(args, values, release_exists)
    print("Preflight passed; no cluster resources were changed.")
    return release_exists


def render(args):
    args.values = validate_values_path(args.values)
    values = load_yaml(args.values)
    validate_values(values, load_contract(), load_yaml(CHART_VALUES))
    command_output(["helm", "lint", str(CHART_DIR), "--values", str(args.values)], "Helm lint")
    output = command_output(
        [
            "helm",
            "template",
            RELEASE,
            str(CHART_DIR),
            "--namespace",
            load_contract()["namespace"],
            "--values",
            str(args.values),
        ],
        "Helm render",
    )
    sys.stdout.write(output)


def status(args):
    release_exists = preflight(args)
    if not release_exists:
        return
    print(command_output(
        ["helm", "status", RELEASE] + helm_args(args) + ["--output", "table"], "Helm status"
    ))
    print(command_output(kubectl_args(args) + ["get", "deploy,pods,ingress,pvc", "-o", "wide"], "resource status"))


def apply(args):
    preflight(args)
    command = [
        "helm",
        "upgrade",
        "--install",
        RELEASE,
        str(CHART_DIR),
        "--values",
        str(args.values),
        "--wait",
        "--timeout",
        "5m",
        "--atomic",
    ] + helm_args(args)
    if args.dry_run:
        command.append("--dry-run")
    command_output(command, "Helm upgrade --install")
    print("Helm upgrade --install completed." if not args.dry_run else "Helm dry-run completed; no release was changed.")


def rollback(args):
    preflight(args)
    command_output(
        ["helm", "rollback", RELEASE, str(args.revision), "--wait", "--timeout", "5m"]
        + helm_args(args),
        "Helm rollback",
    )
    print(f"Rolled back Helm release {RELEASE} to revision {args.revision}.")


def add_live_arguments(parser):
    parser.add_argument("--kubeconfig", help="absolute path to an owner-only kubeconfig")
    parser.add_argument("--context", help="explicit kubeconfig context; defaults are never used")
    parser.add_argument("--namespace", help="expected namespace (must match the certificate contract)")
    identity = parser.add_mutually_exclusive_group()
    identity.add_argument("--expected-context", help="operator-approved context name")
    identity.add_argument("--expected-server", help="operator-approved Kubernetes API server URL")
    parser.add_argument("--approve-cluster", help="explicit approval; repeat the exact expected identity")
    parser.add_argument(
        "--approve-production-issuer",
        action="store_true",
        help="explicitly approve deployment against a Ready production-issuer Certificate",
    )
    parser.add_argument("--values", required=True, type=Path, help="protected environment values YAML")


def parse_arguments(argv=None):
    parser = argparse.ArgumentParser(
        description="Render or operate the project-owned Remark42 Helm chart.",
        epilog=(
            "Live actions always require an explicit kubeconfig, context, namespace, "
            "expected cluster identity, and matching --approve-cluster. "
            "Preflight is read-only. Environment-specific values stay outside Git."
        ),
    )
    commands = parser.add_subparsers(dest="action", required=True)
    render_parser = commands.add_parser("render", help="lint and render values offline")
    render_parser.add_argument("--values", required=True, type=Path)
    for action in ("preflight", "status", "upgrade", "rollback"):
        command_parser = commands.add_parser(action)
        add_live_arguments(command_parser)
        if action == "upgrade":
            command_parser.add_argument("--dry-run", action="store_true", help="preflight then render a Helm dry-run")
        if action == "rollback":
            command_parser.add_argument("--revision", required=True, type=int, help="Helm revision to restore")
    args = parser.parse_args(argv)
    if getattr(args, "revision", 1) < 1:
        parser.error("--revision must be a positive Helm revision")
    return args


def main(argv=None):
    args = parse_arguments(argv)
    try:
        if args.action == "render":
            render(args)
        elif args.action == "preflight":
            preflight(args)
        elif args.action == "status":
            status(args)
        elif args.action == "upgrade":
            apply(args)
        else:
            rollback(args)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
