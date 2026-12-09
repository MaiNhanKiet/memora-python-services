#!/usr/bin/env bash
# Administrator-only, run from a checkout of memora-python-services on the Mini PC:
#   sudo bash deploy/host/install-python-deploy-helper.sh
# Copies the root-owned deploy helper and the Compose file to /opt/memora. Run it again after
# either file changes in the repository: the runner never reads them from the checkout.
set -euo pipefail
if [[ "${EUID}" -ne 0 ]]; then
  echo "Run as root" >&2
  exit 1
fi
REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DEST=/opt/memora

install -d -m 0755 "${DEST}/bin" "${DEST}/state" "${DEST}/releases"
install -d -m 0700 "${DEST}/python-services" "${DEST}/secrets"

install -m 0755 -o root -g root "${REPO_ROOT}/deploy/host/memora-python-deploy.sh" \
  "${DEST}/bin/memora-python-deploy"
install -m 0644 -o root -g root "${REPO_ROOT}/deploy/arcane/memora-python-services.compose.yaml" \
  "${DEST}/python-services/compose.yaml"

if [[ ! -f "${DEST}/secrets/python-services.env" ]]; then
  install -m 0600 -o root -g root "${REPO_ROOT}/deploy/arcane/memora-python-services.env.example" \
    "${DEST}/secrets/python-services.env.example"
  echo "Create ${DEST}/secrets/python-services.env (root:root 0600): copy the .env of the Arcane"
  echo "project memora-python-services. ${DEST}/secrets/python-services.env.example lists the keys."
else
  echo "keep existing ${DEST}/secrets/python-services.env"
fi

if [[ ! -f /etc/sudoers.d/memora-python-deploy ]]; then
  echo "Install sudoers from ${REPO_ROOT}/deploy/host/sudoers.memora-python-deploy.example"
fi
echo "Helper installed: sudo /opt/memora/bin/memora-python-deploy status"
echo "Never chown ${DEST}/python-services or the helper to the runner user."
