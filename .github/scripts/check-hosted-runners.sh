#!/usr/bin/env bash
# Fails if any workflow picks its runner from a repository/organization variable
# or names a self-hosted label. Public-repo CI must run on GitHub-hosted runners
# with a hard-coded label.
set -euo pipefail
cd "$(dirname "$0")/../workflows"
if grep -nE 'vars\.RUNNER_LABEL|self-hosted|pve-[a-z0-9]' -- *.yml; then
  echo "::error::workflows must use a hard-coded GitHub-hosted runner label (ubuntu-latest)"
  exit 1
fi
echo "runner pinning ok"
