#!/usr/bin/env python3
"""Prepare or install a single-node K3s server for an operator."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen


PARAMETERS = (
    "k3s_version",
    "installer_url",
    "installer_sha256",
    "config_path",
    "data_dir",
    "binary_path",
    "service_name",
    "kubeconfig_mode",
)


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


def parse_arguments(argv=None):
    parser = argparse.ArgumentParser(
        description="Validate settings or explicitly install a single-node K3s server.",
        epilog=(
            "The script reads its same-name YAML file when present. "
            "Explicit options override the file. Without --apply, no host changes "
            "are made. --apply requires --confirm-private-api."
        ),
    )
    parser.add_argument("--config", type=Path, help="override the companion YAML path")
    parser.add_argument("--apply", action="store_true", help="install on this host")
    parser.add_argument(
        "--confirm-private-api",
        action="store_true",
        help="confirm the operator has restricted Kubernetes API access",
    )
    for parameter in PARAMETERS:
        parser.add_argument("--" + parameter.replace("_", "-"))
    arguments = parser.parse_args(argv)
    path = arguments.config or Path(__file__).with_suffix(".yaml")
    try:
        if arguments.config and not path.is_file():
            raise ValueError(f"configuration file does not exist: {path}")
        config = load_config(path)
        unknown = set(config) - set(PARAMETERS)
        if unknown:
            raise ValueError(f"unknown configuration keys: {', '.join(sorted(unknown))}")
        values = {
            parameter: getattr(arguments, parameter)
            if getattr(arguments, parameter) is not None
            else config.get(parameter)
            for parameter in PARAMETERS
        }
        for parameter, value in values.items():
            if not isinstance(value, str) or not value:
                raise ValueError(f"{parameter} must be a non-empty string")
        if not re.fullmatch(r"v\d+\.\d+\.\d+\+k3s\d+", values["k3s_version"]):
            raise ValueError("k3s_version must be an explicit K3s release")
        parsed_url = urlparse(values["installer_url"])
        if (
            parsed_url.scheme != "https"
            or not parsed_url.hostname
            or parsed_url.username
            or parsed_url.query
            or parsed_url.fragment
        ):
            raise ValueError("installer_url must be an HTTPS URL without credentials, query, or fragment")
        if not re.fullmatch(r"[0-9a-f]{64}", values["installer_sha256"]):
            raise ValueError("installer_sha256 must be a lowercase SHA-256 digest")
        for parameter in ("config_path", "data_dir", "binary_path"):
            value_path = Path(values[parameter])
            if not value_path.is_absolute():
                base = Path.cwd() if getattr(arguments, parameter) is not None else path.resolve().parent
                value_path = base / value_path
            values[parameter] = str(value_path.resolve())
            if not re.fullmatch(r"/[a-zA-Z0-9_./-]+", values[parameter]):
                raise ValueError(f"{parameter} must be a simple absolute path")
        if Path(values["binary_path"]).name != "k3s":
            raise ValueError("binary_path must end in /k3s")
        if not re.fullmatch(r"k3s(?:-[a-zA-Z0-9-]+)?", values["service_name"]):
            raise ValueError("service_name must be k3s or k3s-<name>")
        if values["kubeconfig_mode"] != "0600":
            raise ValueError("kubeconfig_mode must be 0600")
        if arguments.apply and not arguments.confirm_private_api:
            raise ValueError("--apply requires --confirm-private-api")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.error(str(error))
    return values, arguments.apply


def systemctl(*arguments, check=True):
    return subprocess.run(
        ["systemctl", *arguments], capture_output=True, text=True, check=check
    )


def service_exists(name):
    result = systemctl("show", "--property=LoadState", "--value", f"{name}.service", check=False)
    if result.stdout.strip() == "not-found":
        return False
    if result.returncode != 0 or not result.stdout.strip():
        raise RuntimeError(f"cannot inspect systemd service {name}: {result.stderr.strip()}")
    return True


def verify_version(binary_path, expected_version):
    if not binary_path.is_file():
        raise RuntimeError("K3s binary is missing; manual review is required")
    version = subprocess.run([str(binary_path), "--version"], capture_output=True, text=True, check=True)
    if not version.stdout.startswith(f"k3s version {expected_version} "):
        raise RuntimeError("installed K3s version differs; manual review is required")


def install(values):
    if os.geteuid() != 0:
        raise RuntimeError("--apply must be run as root on the approved server")
    if not shutil.which("systemctl"):
        raise RuntimeError("systemctl is required on the target server")

    config_path = Path(values["config_path"])
    data_dir = Path(values["data_dir"])
    binary_path = Path(values["binary_path"])
    marker_path = data_dir / ".posse-k3s-bootstrap.json"
    expected_config = {
        "data-dir": str(data_dir),
        "write-kubeconfig-mode": values["kubeconfig_mode"],
    }
    if marker_path.is_file():
        marker = json.loads(marker_path.read_text())
        if marker != values or not config_path.is_file() or json.loads(config_path.read_text()) != expected_config:
            raise RuntimeError("existing managed settings differ; manual review is required")
        verify_version(binary_path, values["k3s_version"])
        if systemctl("is-active", "--quiet", values["service_name"], check=False).returncode != 0:
            raise RuntimeError("managed K3s service is not active; manual review is required")
        print("K3s is already installed with these settings; no changes made")
        return

    if config_path.exists() or data_dir.exists() or binary_path.exists():
        raise RuntimeError("existing K3s files or data detected; refusing to overwrite")
    for service in {"k3s", "k3s-agent", values["service_name"]}:
        if service_exists(service):
            raise RuntimeError(f"existing service {service} detected; refusing to overwrite")

    with urlopen(values["installer_url"], timeout=30) as response:
        if urlparse(response.geturl()).scheme != "https":
            raise RuntimeError("installer redirected to a non-HTTPS URL")
        installer = response.read(2 * 1024 * 1024 + 1)
    if len(installer) > 2 * 1024 * 1024:
        raise RuntimeError("installer exceeds the size limit")
    if hashlib.sha256(installer).hexdigest() != values["installer_sha256"]:
        raise RuntimeError("installer SHA-256 does not match the configured digest")

    config_path.parent.mkdir(parents=True, exist_ok=True)
    binary_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(expected_config, indent=2) + "\n")
    config_path.chmod(0o600)
    environment = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("K3S_", "INSTALL_K3S_"))
    }
    environment["INSTALL_K3S_VERSION"] = values["k3s_version"]
    environment["INSTALL_K3S_BIN_DIR"] = str(binary_path.parent)
    if values["service_name"] != "k3s":
        environment["INSTALL_K3S_NAME"] = values["service_name"][4:]
    with tempfile.TemporaryDirectory() as directory:
        installer_path = Path(directory) / "install.sh"
        installer_path.write_bytes(installer)
        installer_path.chmod(0o700)
        subprocess.run(
            ["sh", str(installer_path), "server", "--config", str(config_path)],
            env=environment,
            check=True,
        )
    verify_version(binary_path, values["k3s_version"])
    if systemctl("is-active", "--quiet", values["service_name"], check=False).returncode != 0:
        raise RuntimeError("installer returned but K3s service is not active")
    data_dir.mkdir(parents=True, exist_ok=True)
    marker_path.write_text(json.dumps(values, indent=2) + "\n")
    marker_path.chmod(0o600)
    print("K3s installed; verify node, Traefik, storage, and firewall before use")


def main(argv=None):
    values, apply = parse_arguments(argv)
    if not apply:
        print(json.dumps(values, indent=2))
        print("Validation only; use --apply --confirm-private-api to install")
        return 0
    try:
        install(values)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Bootstrap failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())