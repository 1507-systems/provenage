#!/usr/bin/env bash
# Fails if any workflow sets a runs-on value that is not a hard-coded
# GitHub-hosted label (ubuntu-*, macos-*, windows-*). Public-repo CI must not
# pick its runner from a variable or a self-hosted label.
set -euo pipefail
cd "$(dirname "$0")/../workflows"
bad=$(grep -nE '^[[:space:]]*runs-on:' -- *.yml *.yaml 2>/dev/null \
  | grep -vE 'runs-on:[[:space:]]*(ubuntu|macos|windows)-[A-Za-z0-9._-]+[[:space:]]*(#.*)?$' || true)
if [ -n "$bad" ]; then
  echo "$bad"
  echo "::error::workflows must use a hard-coded GitHub-hosted runner label (e.g. ubuntu-latest)"
  exit 1
fi
echo "runner pinning ok"
