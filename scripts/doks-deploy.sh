#!/usr/bin/env bash
# Redeploy OpenCloset to DigitalOcean Kubernetes after code or config changes.
#
#   ./scripts/doks-deploy.sh                 build + push a new image, migrate, roll out
#   ./scripts/doks-deploy.sh --config-only   re-apply manifests/config with the current image
#
# Steps: build linux/amd64 image -> push to DOCR -> set the tag in k8s/overlays/doks ->
# re-run the migration Job -> apply -> restart web if only config/secrets changed -> wait -> check.
# Always targets the DOKS kube-context (override with DOKS_CONTEXT), whatever the current context is.
set -euo pipefail

cd "$(dirname "$0")/.."

CTX=${DOKS_CONTEXT:-do-tor1-ece1779-opencloset}
NS=opencloset
OVERLAY=k8s/overlays/doks
REPO=registry.digitalocean.com/opencloset/opencloset
URL=${APP_URL:-https://opencloset.me}

BUILD=true
case "${1:-}" in
  "") ;;
  --config-only) BUILD=false ;;
  -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
  *) echo "Unknown option: $1 (try --help)" >&2; exit 1 ;;
esac

k() { kubectl --context "$CTX" -n "$NS" "$@"; }
step() { printf '\n==> %s\n' "$*"; }

# --- Preflight -------------------------------------------------------------------------------
[[ -f "$OVERLAY/secret.yaml" ]] || {
  echo "Missing $OVERLAY/secret.yaml. Copy secret.example.yaml and fill in the real values" >&2
  echo "(they must match the existing database password; ask your teammate)." >&2
  exit 1
}
kubectl config get-contexts "$CTX" >/dev/null 2>&1 || {
  echo "kube-context $CTX not found. Run: doctl kubernetes cluster kubeconfig save ece1779-opencloset" >&2
  exit 1
}

# --- Build and push --------------------------------------------------------------------------
if $BUILD; then
  # Commit hash as the tag. Uncommitted changes get a timestamp too, so every build has a new
  # tag: the Deployment then changes and nodes pull the new image instead of a cached one.
  TAG=$(git rev-parse --short HEAD)
  if [[ -n "$(git status --porcelain -- app migrations alembic.ini requirements.txt Dockerfile)" ]]; then
    TAG="$TAG-dirty-$(date +%Y%m%d%H%M%S)"
  fi

  step "Building $REPO:$TAG (linux/amd64)"
  doctl registry login >/dev/null
  docker buildx build --platform linux/amd64 -t "$REPO:$TAG" --push .

  # Edit only the newTag line (kustomize edit would strip the file's comments).
  step "Setting image tag in $OVERLAY/kustomization.yaml"
  sed -i.bak -E "s|^([[:space:]]*newTag:).*|\1 \"$TAG\"|" "$OVERLAY/kustomization.yaml"
  rm -f "$OVERLAY/kustomization.yaml.bak"
  grep newTag "$OVERLAY/kustomization.yaml"
fi

# --- Apply -----------------------------------------------------------------------------------
# Job specs are immutable; deleting the old run lets apply create a fresh migration Job.
step "Applying $OVERLAY"
k delete job migrate --ignore-not-found
APPLY_OUT=$(kubectl --context "$CTX" apply -k "$OVERLAY")
echo "$APPLY_OUT"

step "Running migrations"
k rollout status statefulset/postgres --timeout=300s
k wait --for=condition=complete job/migrate --timeout=300s
k logs job/migrate --all-containers=false | tail -5

# The ConfigMap and Secret have fixed names, so changing them does not restart pods on its own.
# If they changed, restart each app Deployment that apply did not already roll (no new image).
if grep -Eq '^(configmap/app-config|secret/app-secrets) configured' <<<"$APPLY_OUT"; then
  for d in web worker; do
    if ! grep -Eq "^deployment.apps/$d configured" <<<"$APPLY_OUT"; then
      step "Config or secrets changed: restarting $d"
      k rollout restart deployment/$d
    fi
  done
fi

step "Waiting for rollouts"
for d in web worker prometheus grafana; do
  k rollout status deployment/$d --timeout=300s
done
k get pods -o wide

# --- Smoke test ------------------------------------------------------------------------------
step "Checking $URL/healthz"
if curl -fsS --max-time 10 "$URL/healthz"; then
  echo
else
  echo "Health check failed. Inspect with: kubectl --context $CTX -n $NS get events --sort-by=.lastTimestamp" >&2
  exit 1
fi

if $BUILD; then
  cat <<EOF

Deployed $REPO:$TAG to $URL.
Commit $OVERLAY/kustomization.yaml so git records the deployed image tag.
EOF
fi
