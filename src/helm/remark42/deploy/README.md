# Remark42 deployment operator guide

This guide prepares an operator-led deployment; it does not provision Hetzner,
change DNS, issue certificates, or connect to a live cluster. Run commands only
after the chart, K3s bootstrap, certificate setup, and private API access have
been reviewed and approved.

## Values and secrets

Copy [`values.example.yaml`](values.example.yaml) to a protected file outside
the repository. Set the approved HTTPS hostname in both `settings.url` and
`ingress.hosts`/`ingress.tls.hosts`, a non-secret `settings.site`, a storage
size and class (or an existing PVC name), and any authentication Secret key
references required by the chosen provider. Keep the chart image repository
and digest unchanged; they match the chart's approved Remark42 v1.18.0 image.
The deployment uses namespace `remark42`, ingress class `traefik`, and TLS
Secret `remark42-tls`, read from the certificate contract in
`src/cert-manager/cert-manager-render.yaml`.

The chart consumes the required `SECRET` key and each key listed in
`secret.env` from the Secret named by `secret.name` (the example uses
`remark42-auth`). It references the existing TLS Secret's `tls.crt` and
`tls.key`; the chart does not create, copy, or install certificates. Create
authentication credentials from protected files using the organization's
approved secret-delivery procedure. Never place credential values in this
values file, a command argument, Git, or logs. The operator helper prints only
Secret names and key references.

The runtime helper requires Helm, kubectl, and a compatible `yq` that can
convert YAML mappings to JSON. In this repository `yq` is already used by the
certificate and K3s helper scripts. See `--help` for all command options.

## Required operator sequence

1. Configure the `remark42` Certificate using the certificate renderer and
   `letsencrypt-staging`. Wait until Certificate `remark42` is Ready and its
   `remark42-tls` Secret exists. Use staging for initial routing validation.
2. Create the authentication Secret in namespace `remark42`; include `SECRET`
   and only the provider keys referenced by the protected values file.
3. Prepare the protected environment values file and review its hostname,
   `SITE`, image digest, storage settings, and Secret references.
4. Establish private cluster access and obtain a protected kubeconfig with
   owner-only permissions (mode `0600`). Do not expose the Kubernetes API.
5. Identify the selected context's API server or context name independently.
   Pass that expected identity and repeat it exactly in `--approve-cluster`.
   The helper does not read or select the kubeconfig's current context.
6. Run read-only preflight, then explicitly run the Helm install/upgrade:

```sh
python3 src/helm/remark42/deploy/remark42-deploy.py preflight \
  --kubeconfig /secure/path/kubeconfig \
  --context APPROVED_CONTEXT \
  --expected-server https://APPROVED_API_SERVER:6443 \
  --approve-cluster https://APPROVED_API_SERVER:6443 \
  --namespace remark42 \
  --values /secure/path/remark42-values.yaml

python3 src/helm/remark42/deploy/remark42-deploy.py upgrade \
  --kubeconfig /secure/path/kubeconfig \
  --context APPROVED_CONTEXT \
  --expected-server https://APPROVED_API_SERVER:6443 \
  --approve-cluster https://APPROVED_API_SERVER:6443 \
  --namespace remark42 \
  --values /secure/path/remark42-values.yaml
```

Use `--expected-context APPROVED_CONTEXT` instead of `--expected-server` when
context name is the approved identity. `--approve-cluster` must repeat the
expected identity exactly. Missing paths, contexts, approval, namespace,
context/server mismatches, insecure kubeconfig permissions, or missing
prerequisites stop the command before Helm changes anything.

For offline rendering of a completed environment file (no cluster access):

```sh
python3 src/helm/remark42/deploy/remark42-deploy.py render \
  --values /secure/path/remark42-values.yaml
```

To confirm Helm's planned changes without applying them, use the same guarded
`upgrade` command and add `--dry-run`. Preflight remains read-only in either
mode. Deployment values requesting anything but one replica or `Recreate` are
rejected.

Only switch the Certificate issuer to `letsencrypt-production` after staging
TLS and initial ingress routing have been validated and the operator explicitly
approves the change. Production certificate issuance and issuer changes are
not part of this helper. The helper verifies the Ready Certificate's hostname
and TLS Secret against the deployment values. For a production-issuer
Certificate, add `--approve-production-issuer` to each guarded command; this
flag only records explicit deployment approval and does not change the issuer.

## Status, rollback, and data retention

Repeat the guarded preflight context arguments and protected values file for
status and rollback; both re-verify the expected cluster and prerequisites:

```sh
python3 src/helm/remark42/deploy/remark42-deploy.py status \
  --kubeconfig /secure/path/kubeconfig --context APPROVED_CONTEXT \
  --expected-server https://APPROVED_API_SERVER:6443 \
  --approve-cluster https://APPROVED_API_SERVER:6443 \
  --namespace remark42 --values /secure/path/remark42-values.yaml

helm history remark42 --namespace remark42 \
  --kubeconfig /secure/path/kubeconfig --kube-context APPROVED_CONTEXT
python3 src/helm/remark42/deploy/remark42-deploy.py rollback \
  --revision APPROVED_REVISION \
  --kubeconfig /secure/path/kubeconfig --context APPROVED_CONTEXT \
  --expected-server https://APPROVED_API_SERVER:6443 \
  --approve-cluster https://APPROVED_API_SERVER:6443 \
  --namespace remark42 --values /secure/path/remark42-values.yaml
```

After an install, upgrade, or rollback, verify `status`, the one-ready-pod
invariant, ingress hostname/TLS, Secret presence, and PVC binding. The chart
uses a one-replica `Recreate` Deployment to avoid intentional pod overlap;
`ReadWriteOnce` alone is not a single-writer guarantee.

Chart-created PVCs have `helm.sh/resource-policy: keep` by default, and the
values file requires `storage.keepPvc: true`. Helm uninstall and upgrade do not
delete the retained PVC. Never include PVC deletion in an uninstall, upgrade,
or rollback procedure. Identify retained claims and data explicitly before
any eventual manual cleanup. A retained local-path PVC is not a backup and
does not protect against node or disk loss. Establish independent encrypted
backups of Remark42 comments and media, and test restore before accepting real
user data. A Helm rollback restores chart configuration, not persistent data
or necessarily database compatibility; take and verify a backup before risky
application upgrades.

## Validation boundary

`tests/render-test.sh` and `python3 -m unittest discover -s
src/helm/remark42/deploy/tests -v` are offline. The disposable integration
test uses only a local k3d cluster and short-lived local certificates and
credentials. Neither test validates Hetzner connectivity, DNS, ACME issuance,
production storage, backup recovery, or live cluster access. These remain
operator checks; no live deployment is authorized by this issue.
