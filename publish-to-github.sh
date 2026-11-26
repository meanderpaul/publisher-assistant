#!/bin/sh
# Create the public GitHub repo meanderpaul/publisher-assistant and push this folder.
# Needs the GitHub CLI signed in:  gh auth login
set -eu
cd "$(dirname "$0")"
[ -d .git ] || git init -b main
if [ -f ci-workflow.yml ]; then mkdir -p .github/workflows && mv ci-workflow.yml .github/workflows/ci.yml; fi
git add -A
git -c user.name="Meanderpaul_gaming" commit -m "Publisher Assistant v1.0.0" || true
gh repo create meanderpaul/publisher-assistant --public --source=. --remote=origin \
  --description "Publish apps to the Snap Store without the terminal (GTK4/libadwaita)" --push
git tag -f v1.0.0 && git push -f origin v1.0.0   # CI builds the .deb and attaches it to the release
