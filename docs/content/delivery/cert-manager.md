---
title: Certificate management
description: Operator guide for cert-manager and HTTPS for the Remark42 hostname.
sidebar:
  order: 3
---

This guide covers the local-only cert-manager configuration in
`src/cert-manager/`. Nothing here provisions infrastructure or contacts DNS,
Hetzner, or ACME services. The commands below are operator procedures, not
automation.

## Pinned release and compatibility decision

- cert-manager Helm chart: `jetstack/cert-manager` **v1.19.2**, configured as
  `cert_manager_chart_version` in `src/cert-manager/cert-manager-render.yaml`.
- Pinned K3s: `v1.37.2+k3s1` from `src/k3s/k3s-bootstrap.yaml`, recorded as
  `k3s_version` in the same file. The preflight fails if the two differ.
- Decision: v1.19.2 is the newest cert-manager line known when this was
  written. The upstream cert-manager supported-releases table could not be
  consulted offline, so the operator must confirm that table lists the pinned
  Kubernetes minor as supported before installing, and update both pins together
  if not. Never install an unpinned `latest`.

## Placeholders and Secret names

Committed files use `<APPROVED_HOSTNAME>` and `<ACME_CONTACT_EMAIL>`; the
preflight rejects them. Supply real values on the command line only. Names:
namespace `remark42`, Certificate `remark42`, TLS Secret `remark42-tls`
(identical to the Remark42 chart's `ingress.tls[].secretName`),
ClusterIssuers `letsencrypt-staging` and `letsencrypt-production`, ingress
class `traefik`. cert-manager creates the TLS Secret and ACME account key
Secrets itself; keep Secret values, private keys, and certificates out of Git.
Wildcard certificates are out of scope (they need DNS-01 and provider
credentials).

## Local checks

```sh
python3 -m unittest discover -s src/cert-manager/tests -v
python3 src/cert-manager/cert-manager-render.py --preflight \
  --hostname HOSTNAME --acme-email CONTACT
python3 src/cert-manager/cert-manager-render.py --target staging \
  --hostname HOSTNAME --acme-email CONTACT > /tmp/staging.yaml
```

Run `python3 src/cert-manager/cert-manager-render.py --help` for all options.
Command-line options override the companion YAML.

## DNS and network preconditions

- The approved hostname resolves (managed outside this repository) to the
  intended ingress address.
- Public HTTP port 80 reaches Traefik so the HTTP-01 solver can answer.
- Public HTTPS port 443 reaches Traefik.
- The Remark42 chart's Ingress uses class `traefik` and the same hostname.

## Operator procedure

Always test the staging issuer before selecting the production issuer.

```sh
helm repo add jetstack https://charts.jetstack.io
helm install cert-manager jetstack/cert-manager --version v1.19.2 \
  --namespace cert-manager --create-namespace \
  -f src/cert-manager/helm-values.yaml
kubectl -n cert-manager rollout status deploy/cert-manager-webhook

kubectl create namespace remark42   # if it does not yet exist
python3 src/cert-manager/cert-manager-render.py --target staging \
  --hostname HOSTNAME --acme-email CONTACT | kubectl apply -f -
kubectl -n remark42 wait --for=condition=Ready certificate/remark42 --timeout=5m
kubectl -n remark42 get secret remark42-tls
```

Only after staging is Ready (the staging certificate is deliberately
untrusted by browsers), render with `--target production` and apply it. The
Certificate's issuer reference changes, which triggers reissuance; if it does
not, delete the Secret `remark42-tls` so cert-manager recreates it.

## Renewal and expiration monitoring

cert-manager renews automatically about 30 days before expiry (default
`renewBefore` is one third of the lifetime). Check:

```sh
kubectl -n remark42 get certificate remark42 \
  -o jsonpath='{.status.notAfter}{" "}{.status.renewalTime}{"\n"}'
kubectl -n remark42 get secret remark42-tls -o jsonpath='{.data.tls\.crt}' \
  | base64 -d | openssl x509 -noout -enddate
echo | openssl s_client -connect HOSTNAME:443 -servername HOSTNAME 2>/dev/null \
  | openssl x509 -noout -enddate
```

For monitoring, scrape cert-manager's `certmanager_certificate_expiration_timestamp_seconds`
metric or run the `openssl` check above from a scheduled job and alert when
fewer than 21 days remain.

## Troubleshooting

```sh
kubectl -n remark42 describe certificate remark42
kubectl -n remark42 get certificaterequest,order,challenge
kubectl -n remark42 describe challenge
kubectl -n cert-manager logs deploy/cert-manager
kubectl describe clusterissuer letsencrypt-staging
```

Typical causes: hostname not resolving to the ingress, port 80 blocked, a
redirect or other Ingress capturing `/.well-known/acme-challenge/`, wrong
ingress class, or Let's Encrypt rate limits (use staging while testing).

## Unavailable local checks

Staging and production issuance, DNS propagation, port 80/443 reachability,
renewal, and expiration monitoring require live services and are not run here.
