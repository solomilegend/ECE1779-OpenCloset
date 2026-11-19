#!/usr/bin/env bash
# Build the image, load it into minikube, run migrations, and roll out the web tier.
# Always targets the `minikube` kube-context, whatever the current context is.
set -euo pipefail

cd "$(dirname "$0")/.."

CTX=minikube
NS=opencloset
IMAGE=opencloset:dev
OVERLAY=k8s/overlays/minikube
k() { kubectl --context "$CTX" -n "$NS" "$@"; }

if [[ ! -f "$OVERLAY/secrets.env" ]]; then
  echo "Creating $OVERLAY/secrets.env with random values"
  printf 'POSTGRES_PASSWORD=%s\nSECRET_KEY=%s\n' "$(openssl rand -hex 16)" "$(openssl rand -hex 32)" \
    > "$OVERLAY/secrets.env"
fi
# Older secrets.env files predate the daily-run CronJob, which needs this key.
if ! grep -q '^DAILY_RUN_SECRET=' "$OVERLAY/secrets.env"; then
  echo "Adding a random DAILY_RUN_SECRET to $OVERLAY/secrets.env"
  printf 'DAILY_RUN_SECRET=%s\n' "$(openssl rand -hex 32)" >> "$OVERLAY/secrets.env"
fi

minikube status -p "$CTX" >/dev/null || minikube start -p "$CTX"

echo "==> Building $IMAGE"
docker build -t "$IMAGE" .
echo "==> Loading $IMAGE into minikube"
minikube image load -p "$CTX" --overwrite=true "$IMAGE"

# Job specs are immutable, so remove the previous migration run before re-applying.
kubectl --context "$CTX" get ns "$NS" >/dev/null 2>&1 && k delete job migrate --ignore-not-found

echo "==> Applying $OVERLAY"
kubectl --context "$CTX" apply -k "$OVERLAY"

echo "==> Waiting for migrations"
k rollout status statefulset/postgres --timeout=180s
k wait --for=condition=complete job/migrate --timeout=180s
k logs job/migrate

# The tag is fixed (opencloset:dev), so restart to pick up the freshly loaded image
# (and any ConfigMap/Secret change, since those have fixed names too).
echo "==> Rolling out web and worker"
k rollout restart deployment/web deployment/worker
for d in web worker prometheus grafana; do
  k rollout status deployment/$d --timeout=300s
done
k get pods,svc,pvc

cat <<EOF

Done. Open the app with one of:
  minikube service web -n $NS            # opens a browser (keeps a tunnel open on macOS)
  kubectl --context $CTX -n $NS port-forward svc/web 8080:80       # then http://localhost:8080
Monitoring:
  kubectl --context $CTX -n $NS port-forward svc/grafana 3000:3000 # then http://localhost:3000
EOF
