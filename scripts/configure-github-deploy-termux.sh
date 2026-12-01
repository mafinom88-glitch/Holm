#!/usr/bin/env bash
set -euo pipefail

REPO="mafinom88-glitch/Holm"
KEY_FILE="$HOME/.ssh/holm_vps_deploy"
KNOWN_FILE="$HOME/.ssh/holm_vps_known_hosts"

command -v gh >/dev/null || { echo "Install GitHub CLI (gh) in Termux first."; exit 1; }
command -v ssh >/dev/null || { echo "OpenSSH is required."; exit 1; }
command -v ssh-keygen >/dev/null || { echo "ssh-keygen is required."; exit 1; }

ACCOUNT="$(gh api user --jq .login)"
if [[ "$ACCOUNT" != "mafinom88-glitch" ]]; then
  echo "GitHub CLI is authenticated as '$ACCOUNT', not 'mafinom88-glitch'."
  echo "Run: gh auth login -h github.com"
  echo "Then rerun this script. No secrets were changed."
  exit 1
fi
gh repo view "$REPO" >/dev/null

read -r -p "Titan VPS host/IP (same trusted host used for SSH): " VPS_HOST
[[ -n "$VPS_HOST" ]] || { echo "VPS host is required."; exit 1; }
read -r -p "VPS SSH user [titanops]: " VPS_USER
VPS_USER="${VPS_USER:-titanops}"

mkdir -p "$HOME/.ssh"
KNOWN_SOURCE=""
for candidate in "$HOME/.ssh/known_hosts" "$HOME/.ssh/atlas_known_hosts" "$HOME/.ssh/holm_known_hosts"; do
  if [[ -f "$candidate" ]] && ssh-keygen -F "$VPS_HOST" -f "$candidate" >/dev/null 2>&1; then
    KNOWN_SOURCE="$candidate"
    break
  fi
done
if [[ -z "$KNOWN_SOURCE" ]]; then
  echo "No previously trusted host key was found for $VPS_HOST."
  echo "Connect to this VPS manually, verify its fingerprint, then rerun."
  exit 1
fi
ssh-keygen -F "$VPS_HOST" -f "$KNOWN_SOURCE" | grep -v '^#' > "$KNOWN_FILE"
chmod 600 "$KNOWN_FILE"
ssh -o UserKnownHostsFile="$KNOWN_SOURCE" -o StrictHostKeyChecking=yes \
  "$VPS_USER@$VPS_HOST" 'id -un' >/dev/null

echo "Preparing the server-side Holm .env file."
ssh -t -o UserKnownHostsFile="$KNOWN_SOURCE" -o StrictHostKeyChecking=yes \
  "$VPS_USER@$VPS_HOST" \
  'curl -fsSL https://raw.githubusercontent.com/mafinom88-glitch/Holm/main/scripts/setup-vps-env.sh -o /tmp/holm-setup-vps-env.sh && bash /tmp/holm-setup-vps-env.sh'

if [[ ! -f "$KEY_FILE" ]]; then
  ssh-keygen -t ed25519 -f "$KEY_FILE" -N "" -C "holm-github-actions"
fi
[[ -s "$KEY_FILE.pub" ]] || { echo "Deploy public key is missing."; exit 1; }
chmod 600 "$KEY_FILE"

PUBKEY="$(cat "$KEY_FILE.pub")"
printf '%s\n' "$PUBKEY" | ssh -o UserKnownHostsFile="$KNOWN_SOURCE" \
  -o StrictHostKeyChecking=yes "$VPS_USER@$VPS_HOST" \
  'set -euo pipefail; umask 077; mkdir -p ~/.ssh; IFS= read -r key; touch ~/.ssh/authorized_keys; grep -qxF "$key" ~/.ssh/authorized_keys || printf "%s\n" "$key" >> ~/.ssh/authorized_keys; chmod 700 ~/.ssh; chmod 600 ~/.ssh/authorized_keys'

SSH_ARGS=(-i "$KEY_FILE" -o IdentitiesOnly=yes -o BatchMode=yes \
  -o UserKnownHostsFile="$KNOWN_FILE" -o StrictHostKeyChecking=yes)
ssh "${SSH_ARGS[@]}" "$VPS_USER@$VPS_HOST" \
  'docker info >/dev/null 2>&1 || sudo -n docker info >/dev/null 2>&1' || {
    echo "SSH key works, but Docker is not available non-interactively."
    echo "Grant this deploy user Docker-group access or passwordless sudo for Docker, then rerun."
    exit 1
  }

printf '%s' "$VPS_HOST" | gh secret set HOLM_VPS_HOST --repo "$REPO"
printf '%s' "$VPS_USER" | gh secret set HOLM_VPS_USER --repo "$REPO"
gh secret set HOLM_VPS_SSH_KEY --repo "$REPO" < "$KEY_FILE"
gh secret set HOLM_VPS_KNOWN_HOSTS --repo "$REPO" < "$KNOWN_FILE"
gh variable set HOLM_DEPLOY_ENABLED --body "true" --repo "$REPO"

echo "Holm deployment access is configured. Starting the first deployment."
gh workflow run deploy-vps.yml --ref main --repo "$REPO"
sleep 5
RUN_ID="$(gh run list --workflow deploy-vps.yml --branch main --limit 1 \
  --json databaseId --jq '.[0].databaseId')"
[[ -n "$RUN_ID" && "$RUN_ID" != "null" ]] || {
  echo "Deployment run was submitted, but its ID could not be retrieved."
  exit 1
}
gh run watch "$RUN_ID" --repo "$REPO" --exit-status
echo "Holm deployment workflow finished successfully."
