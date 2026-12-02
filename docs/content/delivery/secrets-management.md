---
title: Secrets management with SOPS and Age
description: How to generate, manage, and use encrypted secrets with SOPS and Age in this repository.
sidebar:
  order: 2
---

This repository uses [SOPS](https://github.com/mozilla/sops) and [Age](https://age-encryption.org/) to manage encrypted secrets securely. All secrets are stored in `secrets.enc.yaml`, encrypted with Age keys managed in `.sops.yaml`.

## Why SOPS and Age?

- **SOPS** provides a user-friendly wrapper around encryption tools, keeping secrets in YAML format
- **Age** is a modern, simple file encryption tool with strong security properties
- Together, they enable secure secret management without external services or complex key infrastructure
- Secrets can be safely committed to the repository while remaining encrypted

### Setup

#### For Existing Team Members

If you already have access to `secrets.enc.yaml`, you're ready to use it. Jump to step 4 below.

#### For New Team Members

To join the team and gain access to secrets:

1. Generate your Age keypair (step 1 below)
2. Share your **public key** with an existing team member who has a valid private key
3. They will add your key to `.sops.yaml` and run `sops updatekeys` to re-encrypt the secrets
4. Set up your environment (step 4 below)

---

### Steps

#### 1. Generate Age Keys

If you haven't already, generate a new Age keypair:

```bash
age-keygen -o ~/.config/sops/age/keys.txt
```

This creates a file with:

- A **private key** (kept secret in `~/.config/sops/age/keys.txt`)
- A **public key** (printed to stdout, starts with `age1`)

Save the public key somewhere safe—if you're new to the team, share it with someone who already has access.

#### 2. Add Public Keys to `.sops.yaml`

**Only for team members with existing access:** Add all new team members' public keys to `.sops.yaml`:

```yaml
creation_rules:
  - path_regex: \.enc\.yaml$
    age: age1<your-public-key>,age1<new-teammate-public-key>
```

Each `age1...` value is a team member's public key. All keys here can decrypt secrets; anyone with a matching private key can decrypt.

#### 3. Update Existing Secrets

**Only for team members with existing access:** After adding new keys, rotate the encryption keys:

```bash
sops updatekeys secrets.enc.yaml
```

**Important:** You must have a valid private key (in `SOPS_AGE_KEY`) that matches a key already in the file to run this command. SOPS needs to decrypt the file before re-encrypting it with the updated key list.

Once this is done, new team members can decrypt the file with their own private key.

#### 4. Expose Your Private Key to the Environment

Both the devcontainer and local development expect your private Age key in the `SOPS_AGE_KEY` environment variable.

Add this to your shell **profile file** (`~/.bash_profile`, `~/.zprofile`, or equivalent):

```bash
export SOPS_AGE_KEY=$(cat ~/.config/sops/age/keys.txt)
```

**Profile files (not rc files)** ensure the environment variable is available when you launch code editors and tools from the CLI on your host machine (e.g., `code .`, `git`, etc.).

If you also want it available in interactive shells, add it to your rc file (`~/.bashrc`, `~/.zshrc`):

```bash
export SOPS_AGE_KEY=$(cat ~/.config/sops/age/keys.txt)
```

**That's it!** The devcontainer automatically forwards `SOPS_AGE_KEY` from your environment, so you're ready to use SOPS both locally and inside the container.

## Usage

### Decrypt Secrets

View all decrypted secrets:

```bash
sops -d secrets.enc.yaml
```

Extract a specific secret:

```bash
sops -d --extract '["hetzner"]["HCLOUD_TOKEN"]' secrets.enc.yaml
```

### Edit Secrets

SOPS encrypts on save when editing:

```bash
sops secrets.enc.yaml
```

This opens your `$EDITOR` with decrypted YAML. When you save and exit, SOPS automatically re-encrypts the file.

### Add New Secrets

If `secrets.enc.yaml` doesn't exist yet, create it with SOPS:

```bash
sops secrets.enc.yaml
```

SOPS will create a new encrypted file. Add your secrets in YAML format, save, and exit.

Alternatively, create a plain YAML file and encrypt it:

```bash
sops -e your-secrets.yaml > secrets.enc.yaml
```

## Troubleshooting

### "SOPS_AGE_KEY not set"

SOPS cannot find your private key. Ensure:

1. Your Age keypair is in `~/.config/sops/age/keys.txt`
2. You've exported `SOPS_AGE_KEY` in your environment
3. In devcontainer, the variable is exposed in `devcontainer.json`

If still stuck, test directly:

```bash
echo $SOPS_AGE_KEY | head -c 20
```

Should print the beginning of your private key.

### "Failed to get the data key"

Your private key doesn't match any public key in `.sops.yaml`. Check:

1. Your public key is listed in `.sops.yaml`
2. You have the correct `SOPS_AGE_KEY` for the keys listed

If you recently added a new key, the file may need rotation:

```bash
sops updatekeys secrets.enc.yaml
```

### "File not encrypted" or similar errors

The file is likely plain text. If you created it manually, encrypt it:

```bash
sops -e plain-secrets.yaml > secrets.enc.yaml
```

## Best Practices

1. **Never commit unencrypted secrets** to the repository
2. **Keep your private key safe** – treat `~/.config/sops/age/keys.txt` like a password
3. **Rotate keys** when a team member leaves: remove their public key, run `sops updatekeys`
4. **Use `secrets.enc.yaml` for infrastructure secrets** like tokens and credentials
5. **Don't store secrets in code** – always extract them from `secrets.enc.yaml` at runtime

## References

- [SOPS Documentation](https://github.com/mozilla/sops)
- [Age Encryption](https://age-encryption.org/)
- [DevContainer Configuration](../../../.devcontainer/devcontainer.json)
