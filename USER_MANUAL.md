# ECE1779-OpenCloset

## What the app does

- **Wardrobe:** add clothes with a photo, category, colour and material. The worker removes the
  photo background with rembg (U²-Net-p).
- **Lifecycle:** each item moves `clean → worn → in_hamper → washing → clean`. "Wear today" counts a
  wear; at the item's wear threshold it goes to the hamper and the app says it needs washing. The
  **Laundry** page washes the whole hamper at once. Invalid transitions return 409.
- **Daily outfit:** an hourly DigitalOcean Function queues each user's outfit once their local
  morning hour arrives; the worker generates it (see "Daily outfits") and, if the user linked
  Discord, DMs it with a laundry reminder (see "Discord").
- **Today's outfit:** picks a top, bottom and shoes (plus outerwear when the forecast is cold or wet)
  from wearable items only, using Gemini when `GEMINI_API_KEY` is set and a rule-based fallback
  (least recently worn per slot) otherwise. Set a location in **Settings** for weather-aware picks
  (Open-Meteo). "Wear this outfit" counts a wear for every item, once.

Code map: `app/lifecycle.py` (state machine), `app/engine.py` (recommendations), `app/weather.py`,
`app/queues.py` (Postgres job queues with `SKIP LOCKED`), `app/worker.py`, `app/metrics.py`.
The image contract (commands, environment variables, ports, metrics) is in `docs/contract.md`.

## Local development

Requires Python 3.13+ and a PostgreSQL 18 server. The commands below assume Git Bash.

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt   # .venv/bin/ on macOS/Linux

export DATABASE_URL=postgresql://opencloset:dev@localhost:55432/opencloset
export SECRET_KEY=dev-secret-key-0123456789abcdef0123456789

.venv/Scripts/alembic upgrade head          # create or upgrade the schema
.venv/Scripts/uvicorn app.main:app --reload # http://localhost:8000
```

If you have no local Postgres, one throwaway option is
`docker run -d --name oc-devdb -e POSTGRES_USER=opencloset -e POSTGRES_PASSWORD=dev -e POSTGRES_DB=opencloset -p 55432:5432 postgres:18`.

Tests run against a real Postgres database (`opencloset_test`, created automatically on the same server;
override with `TEST_DATABASE_URL`):

```bash
.venv/Scripts/python -m pytest
```

Schema changes: edit `app/models.py`, then `alembic revision --autogenerate -m "..."`, review the
generated file in `migrations/versions/`, and run `alembic check` to confirm the models and migrations agree.

## Docker Compose

Runs Postgres 18 (named volume `pgdata`, host port 55432), a one-shot migration, the web app and
the worker (same image, `python -m app.worker`). Secrets come from `.env`:

```bash
cp .env.example .env                   # once; optionally add GEMINI_API_KEY
docker compose up --build              # http://localhost:8000
docker compose --profile test run --rm --build test   # test suite against the Compose Postgres
docker compose down                    # add -v to also delete the database volume
```

## Kubernetes (minikube)

Manifests live in `k8s/` as a Kustomize `base/` (one file per resource, e.g. `web-deployment.yaml`,
`postgres-statefulset.yaml`) plus per-environment overlays. Render the full minikube output with
`kubectl kustomize k8s/overlays/minikube`.

| Resource | Purpose |
| --- | --- |
| `StatefulSet/postgres` + headless `Service/postgres` | single-replica Postgres; PVC `data-postgres-0` (5 GiB, RWO), kept when the StatefulSet is deleted |
| `Job/migrate` | `alembic upgrade head` before the web rollout |
| `Deployment/web` (3 replicas) + `Service/web` | stateless web tier with `/healthz` probes, resource limits, rolling updates |
| `Deployment/worker` (1 replica) | photo cutouts, queued outfits and Discord DMs; startup probe (model load takes up to ~2 min) and heartbeat liveness probe |
| `CronJob/daily-run` | hourly call to `/internal/daily-run`; enabled on minikube, suspended on DOKS (see Daily outfits) |
| `monitoring/`: `Deployment/prometheus`, `Deployment/grafana` | in-cluster metrics and the provisioned OpenCloset dashboard (see Monitoring) |
| `ConfigMap/app-config`, `Secret/app-secrets` | settings; the Secret is generated from the gitignored `secrets.env` |

The `minikube` overlay uses the `standard` (hostpath) storage class, exposes the web Service as
NodePort 30080 and uses the locally built image `opencloset:dev`.

Prerequisites: Docker Desktop (running), `minikube` and `kubectl` (`brew install minikube kubectl`).

### Quick start (script)

```bash
minikube start --driver=docker
./scripts/minikube-deploy.sh           # build, load image, migrate, roll out
kubectl --context minikube -n opencloset port-forward svc/web 8080:80   # http://localhost:8080
```

The script always uses the `minikube` kube-context, so it is safe to run with DOKS as the current
context. On first run it creates `k8s/overlays/minikube/secrets.env` with random values
(template: `secrets.env.example`). Re-run it after code changes.

### Step by step (without the script)

Run from the repo root. The commands below omit `--context`, so first make sure kubectl points at
minikube and not at DOKS:

```bash
minikube start --driver=docker
kubectl config use-context minikube
```

**1. Create the secrets file (first time only).**

```bash
cp k8s/overlays/minikube/secrets.env.example k8s/overlays/minikube/secrets.env
```

The example values are fine locally. For random ones use `openssl rand -hex 16` (password) and
`openssl rand -hex 32` (key); keep them URL-safe, since the password is embedded in `DATABASE_URL`.

**2. Build the image and load it into minikube.** minikube has its own image store, separate from
Docker Desktop's, and the manifests use `imagePullPolicy: Never`.

```bash
docker build -t opencloset:dev .
minikube image load opencloset:dev
```

**3. Apply the manifests.** Creates the namespace, ConfigMap, Secret, Postgres StatefulSet and PVC,
migration Job, web Deployment and Service, worker Deployment, the `daily-run` CronJob, and the
monitoring stack.

```bash
kubectl apply -k k8s/overlays/minikube
```

**4. Wait for Postgres and the migrations.** On a fresh database the log runs every migration and
ends with the latest one (currently `Running upgrade 0004 -> 0005, Discord linking details ...`);
on an up-to-date database it shows no `Running upgrade` line.

```bash
kubectl -n opencloset rollout status statefulset/postgres
kubectl -n opencloset wait --for=condition=complete job/migrate --timeout=180s
kubectl -n opencloset logs job/migrate
```

**5. Wait for the app pods.** Expect `postgres-0`, 3 `web-…`, `worker-…`, `prometheus-…` and
`grafana-…` pods `Running`, `migrate-…` `Completed`, and PVC `data-postgres-0` `Bound`. The worker
can take up to ~2 minutes to become ready while it loads the background-removal model.

```bash
kubectl -n opencloset rollout status deployment/web
kubectl -n opencloset rollout status deployment/worker --timeout=300s
kubectl -n opencloset get pods,svc,pvc
```

**6. Open the app** at http://localhost:8080 while this runs (on macOS with the Docker driver,
NodePort 30080 is not reachable directly; `minikube service web -n opencloset` also works).

```bash
kubectl -n opencloset port-forward svc/web 8080:80
```

### Redeploying after code changes

```bash
docker build -t opencloset:dev .
minikube image load opencloset:dev
kubectl -n opencloset delete job migrate --ignore-not-found   # Jobs are immutable; this re-runs migrations
kubectl apply -k k8s/overlays/minikube
kubectl -n opencloset wait --for=condition=complete job/migrate --timeout=180s
kubectl -n opencloset rollout restart deployment/web deployment/worker   # tag unchanged: restart to pick up the new image
kubectl -n opencloset rollout status deployment/web
```

### Useful checks and cleanup

```bash
kubectl -n opencloset get pods,svc,pvc
kubectl -n opencloset logs deployment/web
kubectl -n opencloset exec -it postgres-0 -- psql -U opencloset -c '\dt'

minikube stop                              # pause; data is kept for the next `minikube start`
kubectl delete namespace opencloset        # remove the app and its data (deletes the minikube PV too)
kubectl config use-context <your-doks-context>   # switch back to DOKS when done
```

## Monitoring

**DigitalOcean alerts (node CPU, memory, disk).** Create the alert policies once (safe to re-run;
existing ones are skipped). Emails must be verified emails of DigitalOcean team members
(`doctl account get` shows yours; any other address fails with "email is not verified"):

```bash
ALERT_EMAILS=you@example.com,teammate@example.com ./scripts/do-alerts.sh
```

It emails when node CPU or memory stays above 70% for 5 minutes or disk exceeds 80%, for every
droplet tagged with the cluster's `k8s:<cluster-id>` tag. Node graphs are under
**Kubernetes → ece1779-opencloset → Insights** in the DigitalOcean control panel.

**Prometheus and Grafana (in the cluster, both minikube and DOKS).** Web and worker pods expose
metrics on port 9100 (not public); Prometheus discovers them by the `prometheus.io/scrape`
annotation and keeps 7 days. Grafana has the **OpenCloset** dashboard provisioned from
`k8s/base/monitoring/grafana/opencloset.json`: request rate, p50/p95 latency, 5xx errors, queue
lengths, worker jobs and durations, outfit fallback rate (24 h), and database size against the
5 GiB volume.

```bash
kubectl -n opencloset port-forward svc/grafana 3000:3000      # http://localhost:3000 (read-only)
kubectl -n opencloset port-forward svc/prometheus 9090:9090   # http://localhost:9090
```

Add `--context minikube` or `--context do-tor1-ece1779-opencloset`. Anonymous visitors can view
dashboards; to edit, log in as `admin` with `GRAFANA_ADMIN_PASSWORD` from the Secret (Grafana's
default `admin`/`admin` if unset). The metric names are listed in `docs/contract.md`.

## Daily outfits (DigitalOcean Function)

Each morning every user gets an outfit without opening the app:

```
DO Function (hourly, functions/) --HTTPS POST /internal/daily-run--> web pod --> outfits (pending)
                                     X-Daily-Run-Secret header                       |
                                                              worker (SKIP LOCKED) <--+--> Gemini / fallback
```

- The **Function** is stateless and has no database credentials: it only POSTs to
  `https://opencloset.me/internal/daily-run` with the shared secret `DAILY_RUN_SECRET`.
- The **endpoint** queues a `pending` outfit for every user whose local `morning_hour` (Settings)
  has arrived and returns `202` immediately, so nothing waits on Gemini. `UNIQUE(user_id, date)`
  makes repeated or retried calls harmless; users who already asked for today's outfit keep it.
- The **worker** generates the queued outfits.
- **Fallback:** the `daily-run` CronJob calls the same endpoint from inside the cluster. It is
  suspended on DOKS (the Function is the scheduler) and enabled on minikube. If the Function is
  unavailable: `kubectl -n opencloset patch cronjob daily-run -p '{"spec":{"suspend":false}}'`.

**Set up on DigitalOcean (once).** The Function uses the same secret as the app:

```bash
SECRET=$(openssl rand -hex 32)
# 1. App side: add  DAILY_RUN_SECRET: "<SECRET>"  under stringData in k8s/overlays/doks/secret.yaml,
#    then redeploy (./scripts/doks-deploy.sh) so the web pods have it.
# 2. Function side:
cp functions/.env.example functions/.env          # set DAILY_RUN_SECRET=<SECRET> (gitignored)
doctl serverless install                          # once per machine: the Functions plugin
doctl serverless namespaces create --label opencloset --region tor1
doctl serverless connect opencloset
doctl serverless deploy functions                 # deploys the function and its hourly trigger
```

**Check it:**

```bash
doctl serverless functions invoke opencloset/daily-run      # run once now: {"status": 202, "queued": n}
doctl serverless activations list --limit 5                 # hourly runs and their status
doctl serverless activations logs --function opencloset/daily-run --limit 3
doctl serverless triggers list                              # the hourly schedule
```

A failed run (wrong secret, site down) raises in the Function and shows as an error in
`activations list`. Locally there is no scheduler in Compose; trigger a run with
`curl -X POST -H "X-Daily-Run-Secret: $DAILY_RUN_SECRET" http://localhost:8000/internal/daily-run`
(the value is in `.env`). On minikube: `kubectl -n opencloset create job --from=cronjob/daily-run manual-run`.

## Discord (linking and morning DMs)

Users link Discord in **Settings → Link Discord**. Each daily outfit (from the DigitalOcean
Function) is then sent as a DM with the items, explanation, weather and a laundry reminder listing
what is in the hamper. No bot process runs: the app uses Discord's REST API only.

- **Linking** is OAuth2 (`identify guilds.join`) with a single-use `state` in the signed session.
  The callback adds the user to the OpenCloset Discord server (a bot can only DM users who share a
  server with it), sends a welcome DM, and revokes the token. Only the Discord id and name are kept.
- **Sending** is the worker's third queue (`app/notify.py`, `SKIP LOCKED`). Outfits requested in
  the app are not DMed. A failed DM is retried with backoff (up to 5 tries) **without regenerating
  the outfit**; a permanent failure (DMs blocked, left the server) stops and shows "DM failed" in
  Settings.

**Discord application setup (once):**

1. Discord Developer Portal → New Application. **Bot:** Reset Token (→ `DISCORD_BOT_TOKEN`),
   Public Bot off (set **Installation → Install Link** to None first), no privileged intents.
2. **OAuth2:** Client Secret (→ `DISCORD_CLIENT_SECRET`); Application ID is `DISCORD_CLIENT_ID`.
   Redirects: `https://opencloset.me/settings/discord/callback` and, for Compose,
   `http://localhost:8000/settings/discord/callback`.
3. Create a Discord server, add the bot with **OAuth2 → URL Generator** (scope `bot`, permission
   **Create Invite** only, which is needed to add users to the server). Developer Mode → right-click
   the server → Copy Server ID (→ `DISCORD_GUILD_ID`).
4. Put the four values in `.env` (Compose) and `k8s/overlays/doks/secret.yaml` (DOKS); both are
   gitignored. Keep "Allow direct messages from server members" on in the server's privacy settings.

## Kubernetes (DigitalOcean / DOKS)

The `k8s/overlays/doks` overlay deploys the same base to the `ece1779-opencloset` cluster (region
`tor1`) with these differences from minikube:

| Setting | DOKS overlay |
| --- | --- |
| Postgres volume | 5 GiB DigitalOcean Volume, storage class `do-block-storage-retain` (the volume outlives the PVC) |
| Web Service | HTTPS `LoadBalancer` (DigitalOcean Load Balancer `opencloset`, type `REGIONAL`, Let's Encrypt certificate, HTTP → HTTPS redirect, health check on `/healthz`); see HTTPS below |
| Image | `registry.digitalocean.com/opencloset/opencloset:<tag>`, pushed to DigitalOcean Container Registry; web/worker/migrate use `imagePullPolicy: Always`, so a re-pushed tag is pulled after a `rollout restart` |
| Config | `config.yaml`: `SECURE_COOKIES=true`, `GEMINI_MODEL`, `PUBLIC_URL=https://opencloset.me` |
| Secrets | `k8s/overlays/doks/secret.yaml` (gitignored; template `secret.example.yaml`) |
| Daily run | DigitalOcean Function (see Daily outfits); the `daily-run` CronJob stays suspended |

Prerequisites: Docker Desktop with buildx, `doctl` (authenticated with `doctl auth init`), `kubectl`
and `kustomize` (`brew install doctl kubectl kustomize`).

All commands run from the repo root. They pin the DOKS kube-context through a small shell function
(works in zsh and bash; a `$VAR` holding the command does not work in zsh):

```bash
D() { kubectl --context do-tor1-ece1779-opencloset "$@"; }
```

### One-time setup

**1. Add the cluster to your kubeconfig** (creates the `do-tor1-ece1779-opencloset` context).

```bash
doctl kubernetes cluster kubeconfig save ece1779-opencloset
```

**2. Container registry.** Create it once per team (the starter tier is free), let the cluster pull
from it, and log Docker in. Each team member runs `doctl registry login`.

```bash
doctl registry create opencloset --subscription-tier starter     # once per team
doctl kubernetes cluster registry add ece1779-opencloset          # once per team
doctl registry login
```

**3. Secrets.** Copy the template and fill in the values (hex keeps the password URL-safe, since it
is embedded in `DATABASE_URL`). Share the values with your teammate out of band; never commit
`secret.yaml`.

```bash
cp k8s/overlays/doks/secret.example.yaml k8s/overlays/doks/secret.yaml
openssl rand -hex 16   # -> POSTGRES_PASSWORD
openssl rand -hex 32   # -> SECRET_KEY, and again for DAILY_RUN_SECRET (also in functions/.env)
```

Optional: `GEMINI_API_KEY` (outfits otherwise use the rule-based fallback), the four `DISCORD_*`
values (see Discord) and `GRAFANA_ADMIN_PASSWORD`.

**Quote every value**, e.g. `DISCORD_GUILD_ID: "1572977069791514714"`. An unquoted number is read
as an integer and `kubectl apply` rejects the whole Secret ("cannot convert int64 to string"), and
that error message prints the Secret's values. Check before applying:

```bash
grep -E '^\s+[A-Z_]+: [^"]' k8s/overlays/doks/secret.yaml | cut -d: -f1   # must print nothing (prints only key names)
```

Postgres only reads `POSTGRES_PASSWORD` when the volume is first initialised. To change it later:
apply the new Secret, run `ALTER USER opencloset PASSWORD '...'` in `postgres-0` (pass the SQL on
stdin, not on the command line), then immediately
`D -n opencloset rollout restart deployment/web deployment/worker`.

### Deploy with the script

After the one-time setup, redeploy after any code or config change with:

```bash
./scripts/doks-deploy.sh                 # build + push a new image, migrate, roll out, health check
./scripts/doks-deploy.sh --config-only   # only manifests/config/secret changed: re-apply, no build
```

It always targets the `do-tor1-ece1779-opencloset` context, tags the image with the commit hash
(plus a timestamp if there are uncommitted changes), updates `newTag` in the overlay, re-runs the
migration Job, restarts the web and worker pods when only the ConfigMap or Secret changed, waits for
web, worker, Prometheus and Grafana, and finally checks `https://opencloset.me/healthz`. Commit the
updated `k8s/overlays/doks/kustomization.yaml` afterwards.

To redeploy under a fixed tag instead (e.g. `1.0`): build and push `...opencloset:1.0`, apply, then
`D -n opencloset rollout restart deployment/web deployment/worker`. The tag doesn't change the pod
spec, so without the restart the pods keep the old image.

### Deploy step by step (without the script)

**1. Build for amd64 and push.** The cluster nodes are amd64; an image built on an Apple Silicon Mac
without `--platform` fails with `exec format error`. Use a new tag for every deploy (e.g. the commit
hash) so the Deployment changes and Kubernetes rolls the pods.

```bash
TAG=$(git rev-parse --short HEAD)
docker buildx build --platform linux/amd64 \
  -t registry.digitalocean.com/opencloset/opencloset:$TAG --push .
```

**2. Point the overlay at the new tag.** Commit this change so git records what is deployed.

```bash
(cd k8s/overlays/doks && kustomize edit set image opencloset=registry.digitalocean.com/opencloset/opencloset:$TAG)
grep newTag k8s/overlays/doks/kustomization.yaml
```

**3. Apply.** The first apply creates the Load Balancer and the Volume, which are billed. The old
migration Job is deleted first because Job specs are immutable; re-creating it re-runs migrations.

```bash
D -n opencloset delete job migrate --ignore-not-found
D apply -k k8s/overlays/doks
```

**4. Wait for migrations and the rollout.**

```bash
D -n opencloset wait --for=condition=complete job/migrate --timeout=300s
D -n opencloset logs job/migrate
D -n opencloset rollout status deployment/web
D -n opencloset get pods,pvc
```

**5. Find the public address.** The Load Balancer takes 1–3 minutes to get an IP on the first deploy.

```bash
D -n opencloset get svc web -w                 # wait for EXTERNAL-IP, then Ctrl-C
curl http://<EXTERNAL-IP>/healthz             # {"status":"ok"}
```

To redeploy after code changes, repeat steps 1–4. If only `secret.yaml` changed, apply it and run
`D -n opencloset rollout restart deployment/web deployment/worker`, since pods read the Secret at startup.

### Logs and troubleshooting

```bash
D -n opencloset logs -l app.kubernetes.io/name=web --prefix -f --tail=50   # all web pods
D -n opencloset logs postgres-0 --tail=100
D -n opencloset logs <pod> --previous           # output from before the last crash
D -n opencloset describe pod <pod>              # events: probe failures, OOMKilled, pull errors
D -n opencloset get events --sort-by=.lastTimestamp
```

| Symptom | Likely cause |
| --- | --- |
| `ImagePullBackOff` | tag not pushed or still `unset`, or `doctl kubernetes cluster registry add` was skipped |
| `exec format error` | image built without `--platform linux/amd64` |
| `migrate` pod stuck in `Init` | Postgres not ready yet: `D -n opencloset describe pod postgres-0` |
| PVC `Pending` | `D -n opencloset describe pvc data-postgres-0` |
| `EXTERNAL-IP` stays `<pending>` | `D -n opencloset describe svc web` for Load Balancer events |
| `cannot convert int64 to string` on apply | an unquoted number in `secret.yaml`; quote every value (see One-time setup, step 3) |
| Worker `CrashLoopBackOff`, `No module named app.worker` | the node runs an old cached image: re-push and `rollout restart`, or use a new tag |
| Worker not ready for ~2 minutes after a restart | normal: the startup probe waits while rembg/numba load the model |
| Outfits always "rule-based fallback" | `D -n opencloset logs -l app.kubernetes.io/name=web --prefix --tail=300 \| grep WARNING` shows Gemini's error (retired model, bad key, quota) |

### HTTPS

HTTPS is always on in the DOKS overlay; the site is served at `https://opencloset.me`.

- `k8s/overlays/doks/service.yaml` makes the web Service a `REGIONAL` (HTTP) DigitalOcean Load
  Balancer that terminates TLS on port 443 with the Let's Encrypt certificate named `opencloset`,
  redirects port 80 to HTTPS, and forwards plain HTTP to the pods.
- `k8s/overlays/doks/config.yaml` sets `SECURE_COOKIES=true`, so session cookies are only sent over
  HTTPS.

The domain is delegated to DigitalOcean DNS (nameservers `ns1/ns2/ns3.digitalocean.com`), which lets
DigitalOcean issue and renew the certificate automatically. To use another domain:

```bash
doctl compute domain create <domain>
doctl compute certificate create --type lets_encrypt --name opencloset --dns-names <domain>
doctl compute certificate list            # wait for State = verified
```

then point the domain's A record at the Load Balancer's IP and update `PUBLIC_URL` in `config.yaml`
and the Discord OAuth2 redirect.

DigitalOcean cannot change the type of an existing Load Balancer (the default `REGIONAL_NETWORK`
type cannot terminate TLS). If the Load Balancer was created with the wrong type, delete the Service
and apply again: `D -n opencloset delete svc web && D apply -k k8s/overlays/doks`. This creates a new
Load Balancer with a **new IP**; DigitalOcean adds an A record for it, but remove the old A record
(`doctl compute domain records list <domain>`), or half of the visits go to the deleted IP.

### Tear down

```bash
D delete namespace opencloset
```

This deletes the Load Balancer and the PVC, but with `do-block-storage-retain` the DigitalOcean Volume
(and the database on it) is kept and still billed. Delete it under **Volumes** in the control panel
once the data is no longer needed.

Resources outside the cluster are not removed by deleting the namespace:

```bash
doctl serverless namespaces delete opencloset           # the daily-run Function and its trigger
doctl monitoring alert list                             # then: doctl monitoring alert delete <uuid>
doctl registry repository list-tags opencloset          # images (registry storage)
```
