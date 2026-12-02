# Project Instructions

<!-- cspell:ignore Getopt insitu -->

## Project Overview

This repository supports the TakT skill and is initialized with a devcontainer
and minimal dependencies. It can be extended with skills for additional tool
stacks.

## Helper Scripts

- Keep helper scripts simple. Prefer Python with standard-library `argparse`
  for arguments and switches; Perl with core `Getopt` is also acceptable.
  Avoid requiring `pip install`, `uv sync`, or non-core language packages.
- Do not hard-code operational values such as hostnames, IP addresses, ports,
  paths, versions, credentials, or resource names in script logic. Accept them
  as command-line parameters or configuration instead. Protocol syntax and
  other intrinsic program constants are not deployment configuration.
- When a companion YAML file with the same basename as the script exists,
  load it from the script's directory as the source of defaults for all
  supported operational parameters. Explicit command-line arguments override
  the file. If there is no companion file, accept values from the command line.
- Validate configuration keys and values, report missing or invalid parameters
  clearly, and document available options and precedence in `--help`. Preserve
  explicit false, zero, and empty values where valid.
- Python's standard library does not parse general YAML. Use a compatible,
  already available repository tool such as `yq` for YAML-to-JSON conversion;
  check its availability and supported version. Do not write an ad hoc YAML
  parser or add a package-install requirement. If no compatible parser is
  available, report the limitation and agree on a solution before proceeding.
- Keep secrets out of committed configuration, command-line arguments, logs,
  and shell history. Accept them through protected files or environment
  variables when needed.

## Quality Gates

- Git hooks are configured via `.githooks`.
- Pre-commit runs the `trunk-worthy` wave from `gh insitu`.
- After file edits, run `gh insitu run fix-all`; AI edits bypass editor
  format-on-save.
- Keep runner compatibility with `ubuntu-latest`.
