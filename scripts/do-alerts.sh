#!/usr/bin/env bash
# Create the DigitalOcean Monitoring alert policies for the OpenCloset cluster (proposal 2.3):
#   node CPU > 70% for 5 min, node memory > 70% for 5 min, node disk > 80%  -> email.
#
#   ALERT_EMAILS=you@example.com,teammate@example.com ./scripts/do-alerts.sh
#
# Alerts target the cluster's node tag (k8s:<cluster-id>), not individual droplets, so nodes
# replaced by upgrades or auto-repair stay covered. Safe to re-run: a policy whose
# description already exists is skipped. Emails must be verified emails of DigitalOcean team
# members (`doctl account get` shows yours); others fail with "email is not verified".
# Alert policies are free.
set -euo pipefail

CLUSTER=${DOKS_CLUSTER:-ece1779-opencloset}
EMAILS=${ALERT_EMAILS:?Set ALERT_EMAILS to a comma-separated list of team email addresses}
WINDOW=5m

CLUSTER_ID=$(doctl kubernetes cluster get "$CLUSTER" --format ID --no-header)
TAG="k8s:$CLUSTER_ID"
echo "Cluster $CLUSTER ($CLUSTER_ID): alerts on droplets tagged $TAG"

EXISTING=$(doctl monitoring alert list --format Description --no-header | sed 's/[[:space:]]*$//')

create() {
  local type=$1 value=$2 description=$3
  if grep -Fxq "$description" <<<"$EXISTING"; then
    echo "exists:  $description"
    return
  fi
  doctl monitoring alert create \
    --type "$type" --compare GreaterThan --value "$value" --window "$WINDOW" \
    --tags "$TAG" --emails "$EMAILS" --description "$description" >/dev/null
  echo "created: $description"
}

create v1/insights/droplet/cpu 70 "OpenCloset: node CPU > 70% for 5m"
create v1/insights/droplet/memory_utilization_percent 70 "OpenCloset: node memory > 70% for 5m"
create v1/insights/droplet/disk_utilization_percent 80 "OpenCloset: node disk > 80% for 5m"

echo
doctl monitoring alert list --format Description,Type,Value,Window,Tags,Enabled
