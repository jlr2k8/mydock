#!/bin/bash
# Log Git and gh into GitHub from WSL without a browser.
# WSL often cannot open Firefox/Chrome reliably for `gh auth login`.

set -e

echo "GitHub login for WSL (token-based, no browser)"
echo
echo "1. Open: https://github.com/settings/tokens/new"
echo "2. Note: Generate new token (classic)"
echo "3. Enable scope: repo"
echo "4. Generate and copy the token (starts with ghp_)"
echo
read -rsp "Paste token here (input hidden): " GITHUB_TOKEN
echo

if [[ -z "${GITHUB_TOKEN}" ]]; then
    echo "No token entered. Aborting."
    exit 1
fi

if ! command -v gh > /dev/null 2>&1; then
    echo "Installing GitHub CLI..."
    sudo apt update && sudo apt install -y gh
fi

echo "${GITHUB_TOKEN}" | gh auth login --with-token

gh auth setup-git

echo
gh auth status

echo
echo "Done. You can now run:  git push origin main"
