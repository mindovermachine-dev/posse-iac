# Single-node K3s bootstrap

This operator-run bootstrap prepares a single K3s server. It is separate from
OpenTofu, the Remark42 chart, DNS, and certificate management. It does not
provision a Hetzner server or modify any firewall.

The companion [k3s-bootstrap.yaml](k3s-bootstrap.yaml) pins the K3s release,
upstream installer URL and SHA-256, filesystem paths, service name, and kubeconfig
permissions. The release was the upstream stable channel selection on
2026-11-22; check that it is still supported and review updates before use.
Keep the version, installer URL, and installer checksum consistent when changing
the pin. The pinned upstream installer downloads the matching K3s binary and
verifies the upstream binary checksum.

## Prerequisites and safety

- An explicitly approved Ubuntu server with systemd, Python 3, a compatible
  `yq` (either the Python/jq wrapper or Mike Farah's v4), and outbound HTTPS.
  The upstream installer also needs standard system utilities and service
  management privileges. No Python packages are installed by this script.
- A server sized for K3s and its workloads. The upstream K3s minimum for a
  server is two CPU cores and 2 GB RAM, excluding application needs.
- An operator who can SSH to the server and run the installer as root. The
  configured Hetzner firewall restricts SSH to the operator CIDR and permits
  public HTTP/HTTPS; it does not open the Kubernetes API port.
- Independently verify that the host and network firewalls keep the Kubernetes
  API and K3s internal ports inaccessible from untrusted networks. The script
  does not inspect or configure either firewall. Its confirmation switch is an
  operator attestation, not a firewall test.

K3s installs and starts a systemd service. This can affect networking and
existing workloads. The script refuses to overwrite an existing K3s binary,
data directory, config file, or default K3s server/agent service. An unchanged
installation previously completed by this script is a no-op; differing
settings, a different binary version, or an inactive service require manual
review. It does not perform upgrades or delete data. If installation fails
partway through, inspect the host before taking any recovery action; do not
blindly rerun or delete files.

## Local checks

From the repository root, validate configuration without network access,
privileges, or host changes:

```sh
python3 src/k3s/k3s-bootstrap.py --help
python3 src/k3s/k3s-bootstrap.py
python3 -m unittest discover -s src/k3s/tests -v
```

The script loads its same-name YAML file from its own directory. Every
configuration value can be supplied as a command-line option, and explicitly
supplied options override YAML. `--config` selects another YAML file. For
example, `--k3s-version` overrides `k3s_version`; use `--help` to list options.
Paths in YAML are resolved relative to that YAML file; relative command-line
paths are resolved from the current working directory. The companion YAML's
paths point to the Git-ignored repository `tmp/k3s/` for local configuration
checks. They are not the VPS installation paths.
`--apply` and `--confirm-private-api` must be passed explicitly; they cannot be
enabled through YAML. With no `--apply`, the script validates and prints the
resolved non-secret configuration and makes no changes. Unknown or invalid
settings fail before installation.

The local `tmp/` paths do not isolate an installation: `--apply` still runs
the K3s installer and changes system services. Do not run `--apply` in the
devcontainer. Use an isolated disposable VM for installation tests.

The unit tests use temporary directories and mocks; they do not install K3s.
The current devcontainer has no Multipass, QEMU, or `/dev/kvm`; a k3d test alone
does not exercise the installation script or prove host firewall behavior.
Before live use, run the disposable Ubuntu VM rehearsal below and verify private
API access and firewall behavior separately on the actual server.

## GitHub Actions VM rehearsal

The manual-only [Test K3s bootstrap workflow](../../.github/workflows/test-k3s-bootstrap.yml)
runs the script on a fresh GitHub-hosted Ubuntu runner. It checks the unit tests
and dry run, restricts the runner's API port, installs K3s, checks node,
Traefik, ingress class, and storage readiness, and verifies a repeat run is a
no-op. The job summary and logs show the component status. The runner is
discarded after the job; the test does not contact Hetzner, change DNS, or
issue certificates.

To run it, the workflow file must first exist on the repository's default
branch. In GitHub, open **Actions**, select **Test K3s bootstrap**, click
**Run workflow**, and choose the branch to test. Alternatively:

```sh
gh workflow run test-k3s-bootstrap.yml --ref <branch>
```

The workflow has not yet been run on GitHub Actions. A passing run demonstrates
the bootstrap on that runner image, not the Hetzner host, its firewall, public
DNS, or production workload behavior.

## Operator procedure

After reviewing the OpenTofu plan, IP ownership, firewall, costs, and the
bootstrap configuration, provision only with explicit operator approval. Review
the [OpenTofu guide](../opentofu/README.md); the bootstrap does not run
`tofu apply` or modify state.

Prepare an operator-controlled copy of the YAML in ignored `tmp/`. Set its
`config_path`, `data_dir`, and `binary_path` to the approved absolute paths on
the VPS, and review all other settings. Keep secrets out of the YAML. Copy the
script and that target-specific YAML to a private directory on the approved
VPS, keeping their basenames the same. For example, with `SERVER` set by the
operator to the SSH destination:

```sh
mkdir -p tmp
cp -n src/k3s/k3s-bootstrap.yaml tmp/k3s-bootstrap.yaml
# Edit the copy with the approved VPS paths before continuing.
ssh "$SERVER" 'umask 077; mkdir -p "$HOME/posse-k3s"'
scp src/k3s/k3s-bootstrap.py tmp/k3s-bootstrap.yaml "${SERVER}:posse-k3s/"
ssh "$SERVER" 'python3 "$HOME/posse-k3s/k3s-bootstrap.py"'
```

Install the prerequisites using your approved host-management procedure if they
are absent; the script reports a missing or incompatible `yq` instead of
installing it. Inspect the dry-run output and verify the server identity and
firewall independently. Then, only after approval, run:

```sh
ssh -t "$SERVER" 'sudo python3 "$HOME/posse-k3s/k3s-bootstrap.py" --apply --confirm-private-api'
```

The installer writes the K3s configuration, sets kubeconfig permissions to
`0600`, installs the pinned release as a system service, and verifies that the
binary version and service match. It leaves K3s's bundled Traefik, ServiceLB,
and local-path provisioner enabled. No application chart or certificate is
installed. K3s's API may listen on a network interface; access protection must
be enforced and verified by the operator's network and host firewall policy.

## Verification and access

On the server, inspect the service and bundled components without exposing the
API publicly:

```sh
sudo systemctl status k3s --no-pager
sudo k3s kubectl get nodes -o wide
sudo k3s kubectl -n kube-system get deployments,pods,services
sudo k3s kubectl get ingressclass,storageclass
```

Use the configured service name if it differs from `k3s`. Check that the node
is Ready, Traefik is available, the ingress class is present, and the selected
local-path storage class is suitable. Check public HTTP/HTTPS reachability only
after confirming existing traffic and ingress ownership. Test externally that
the API port is not reachable from an untrusted network.

For remote Helm or kubectl, use an operator-controlled SSH tunnel to the server's
loopback API and a private copy of the K3s kubeconfig. Store the kubeconfig with
permissions `0600`, keep it out of Git and logs, verify the tunnel and server
certificate, and remove temporary copies when finished. Do not copy the K3s
server token or open the API port to the internet for convenience.

Node-local storage and a single K3s server are single points of failure. Before
real users or data, arrange independent encrypted backups, test recovery, and
define an upgrade and host-patching process. The bootstrap does not implement
these production controls.
