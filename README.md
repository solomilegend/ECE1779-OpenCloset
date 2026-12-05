# OpenCloset: Lifecycle-Aware Outfit Recommendations Application on DigitalOcean Kubernetes

**Live app:** https://opencloset.me

OpenCloset is a multi-user digital wardrobe. It tracks how many times each garment has been worn since its last wash, and every morning it recommends a weather-appropriate outfit chosen only from clothes that are ready to wear, with a short explanation of why. The system runs on DigitalOcean Kubernetes (DOKS), keeps all of its state in PostgreSQL on a DigitalOcean Volume, and is monitored with Prometheus, Grafana and DigitalOcean alerts.

## Team Information

| Name | Student number | Preferred email |
| --- | --- | --- |
| Luohong Wang | 1005073313 | luohong.wang@mail.utoronto.ca |
| You Li | 1004891511 | youforest.li@mail.utoronto.ca |

## Video Demo

The demo video is included in the root of the repository: [`demo_recording.mov`](demo_recording.mov).

## Motivation

Deciding what to wear adds stress to a busy morning, and mistakes are common: re-wearing a shirt that was already worn multiple times, reaching for something that is in the hamper, or wearing a jacket too light for the forecast. The information needed to choose well (what is clean, how often each item has been worn since its last wash, and today's weather) is rarely in one place.

Existing wardrobe apps such as Stylebook, Acloset, Indyx and Whering focus on cataloguing, random outfit shuffles or cost-per-wear analytics. In them, wear history feeds statistics rather than deciding what is wearable, and none of them tracks wash state or explains its picks. OpenCloset recommends only from clothes that are actually ready to wear and says why, for example "clean; navy and grey pair well; feels like 6 °C, so the wool coat."

Our intended users are students and professionals who dress for the day every morning, especially in cities like Toronto where temperatures swing sharply. The project also suited the course well: it needs persistent relational state (wardrobe, lifecycle, history), background work that should not block web requests (photo processing, AI calls, notifications) and a daily scheduled task, which together exercise containerization, orchestration, persistent storage and monitoring.

## Objectives

1. **A multi-user digital wardrobe.** Users catalogue clothes with photos, categories, colours and materials, and uploaded photos get their background removed automatically.
2. **An accurate clothing lifecycle.** Every item moves through clean → worn → in hamper → washing → clean, with a per-item wear threshold, so the app always knows what is wearable.
3. **Useful daily recommendations.** Each morning, every user gets an outfit chosen by Gemini from wearable items only and suited to the local forecast, with a deterministic rule-based fallback so a recommendation is always produced.
4. **A reliable, monitored cloud deployment.** A stateless web Deployment with three replicas and a queue-driven worker on Kubernetes, PostgreSQL on persistent block storage, HTTPS on a custom Namecheap domain, and both in-cluster (Prometheus/Grafana) and provider (DigitalOcean) monitoring.
5. **Advanced features:** serverless scheduling with a DigitalOcean Function, HTTPS security, and integration with three external services (Discord, Open-Meteo and Gemini).

## Technical Stack

| Layer | Technology |
| --- | --- |
| Orchestration | **Kubernetes**: minikube locally and DigitalOcean Kubernetes (DOKS, region tor1), configured with Kustomize (one base, two overlays) |
| Containers | Docker (one multi-stage image for web, worker and migrations), Docker Compose for local development and tests |
| Application | Python 3.13, FastAPI, server-rendered Jinja2 templates with HTMX, SQLAlchemy 2, argon2 password hashing, signed-cookie sessions |
| Database | PostgreSQL 18 as a Kubernetes StatefulSet with a 5 GiB DigitalOcean Volume (`Retain` reclaim policy), schema managed with Alembic migrations |
| Background work | A worker process with three PostgreSQL-backed job queues (`SELECT … FOR UPDATE SKIP LOCKED`), so no separate message broker is needed |
| Image processing | `rembg` (U²-Net-p via ONNX Runtime) for background removal, Pillow for resizing, EXIF stripping and the Discord collage |
| Recommendations | Google Gemini (`gemini-3.8-flash`, structured JSON output) with a rule-based fallback; Open-Meteo for weather |
| Networking | DigitalOcean Load Balancer with a Let's Encrypt certificate for `opencloset.me` (TLS terminated at the load balancer, HTTP→HTTPS redirect) |
| Monitoring | Prometheus and Grafana in the cluster (a provisioned dashboard), DigitalOcean Monitoring alerts on CPU, memory and disk |
| Serverless | DigitalOcean Functions (`opencloset/daily-run`, hourly trigger) |
| Integrations | Discord OAuth2 and a Discord bot for direct messages |
| Registry | DigitalOcean Container Registry |
| Testing | pytest (103 tests) running against a real PostgreSQL in Compose |

We chose Kubernetes over Docker Swarm because it gives us StatefulSets with volume claims for the database, rolling updates with readiness gates, startup/liveness probes, CronJobs and Jobs for migrations, and first-class support on DigitalOcean, which handles the load balancer and block storage for us.

## Features

### Architecture overview

![Architecture diagram](docs/images/architecture.png)

The web, worker and migration pods run the same image with different commands; Postgres, Prometheus and Grafana use their official images. Every piece of state lives in PostgreSQL: users, items and their lifecycle state, photos (original and cutout), wear and wash history, outfits, and the job queues themselves. Web and worker pods hold no state, so any of them can be killed, rescheduled or scaled at any time.

### Data model

| Table | Holds |
| --- | --- |
| `users` | Email, argon2 password hash, time zone, morning hour, rounded location, Discord link details |
| `items` | Name, category, colour, material, lifecycle `state`, `wears_since_wash`, optional `wear_threshold`, `last_worn_at` |
| `photos` | Original and background-removed image bytes, plus the cutout job's `status`, `attempts` and `claimed_at` |
| `wear_events`, `wash_events` | One row per wear and per wash, appended in the same transaction as the state change |
| `outfits` | One row per user per day (`UNIQUE(user_id, date)`): job status, source (Gemini or fallback), explanation, forecast, worn time, Discord delivery state |
| `outfit_items` | The items chosen for each outfit |

The database enforces the rules as well as the code. `CHECK` constraints limit item states, job statuses, morning hours and coordinates to valid values, and `wears_since_wash` can't go negative. Deleting a user cascades to all of their data. The photo and outfit queues have partial indexes covering only waiting and in-progress rows, so claiming the next job stays fast as history grows. Because every wear and wash is recorded as an event, the counters on `items` can always be rebuilt from history.

The schema evolved through five Alembic migrations:

- 0001 created the initial schema.
- 0002 records when an outfit was worn, so it can't be worn twice.
- 0003 and 0004 made the wear threshold optional, with no threshold as the default for shoes and outerwear. Values a user had typed in were kept.
- 0005 added Discord linking and the notification queue.

### Concurrency and failure handling

Running three web replicas and a separate worker means two processes can act on the same row at the same time. We handled this in PostgreSQL rather than in process memory:

- **Lifecycle changes lock the row.** Each transition loads the item with `SELECT … FOR UPDATE`, so if a double-click reaches two different web pods, the second request waits, sees the first one's result, and gets a 409 instead of counting the wear twice. "Wear this outfit" locks the outfit, then its items in ascending id order, so two concurrent requests can't deadlock. The outfit is marked worn in the same transaction.
- **Jobs are claimed with `SKIP LOCKED`.** A worker claims a job in a short transaction that sets it to `processing`, increments `attempts` and records `claimed_at`, then commits. The slow work (rembg, the Gemini call) runs outside any transaction, so database locks are never held for seconds. Concurrent workers skip rows another worker has locked, so two workers never take the same job.
- **Crashed work is picked up again.** A job left in `processing` for more than five minutes, because its pod was killed or rescheduled, becomes claimable again. Photo and outfit jobs are marked `failed` after three attempts. Discord sends work the same way through a five-minute lease, with retries after 1, 2, 4 and 8 minutes for up to five attempts. A permanent error, such as a user blocking DMs, stops the retries immediately and is shown on the user's Settings page.
- **Shutdowns are graceful.** On `SIGTERM` the worker finishes its current job before exiting. Its 60-second termination grace period covers the worst case of two 20-second Gemini calls, so rolling updates don't interrupt jobs.
- **Schema changes happen once.** Migrations run in a Kubernetes Job before each rollout, never at pod start-up, so three web replicas never race to migrate the schema.
- **On-demand and scheduled requests can't collide.** The web pod ("Suggest an outfit") and the worker (the morning run) create today's outfit through the same `INSERT … ON CONFLICT DO NOTHING` on `(user_id, date)`, then lock that row. If one is already generating, the other tells the user it is in progress instead of calling Gemini a second time.

### Application features

- **Accounts.** Sign-up and login; every page shows only the logged-in user's data (details under Security below).
- **Wardrobe.** Users add items with a name, category, colour, material and an optional photo, and can filter the wardrobe by category. Uploads are validated (JPEG, PNG or WebP, up to 10 MB), resized to 800 px and re-encoded, which also strips EXIF data such as GPS location.
- **Background removal.** Each new photo is queued; the worker produces a cutout and the item page updates itself (HTMX polling). Each photo gets up to three attempts; if all fail, the page says so and shows the original photo.
- **Lifecycle.** Wearing an item increments its wear count. When the count reaches the item's threshold, OpenCloset moves it to the hamper. Users move items from the hamper to washing and back to clean, and every wear and wash is recorded as an event. Shoes and outerwear default to no threshold, since they don’t require frequent washing.
- **Daily outfit.** Each morning the worker prepares an outfit chosen by Gemini or the rule-based fallback (see *How a recommendation is made* below). "Suggest another" avoids the previous outfit, and "Wear this outfit" updates every item in one transaction.

### How a recommendation is made

The engine runs code before and after the language model, so Gemini can only choose among valid options and its answer is checked before anyone sees it.

1. **Filter.** Candidates are the user's items that are `clean` or `worn` and still below their wear threshold. Items with no threshold are always candidates while clean or worn. If there is no candidate top, bottom or pair of shoes, the user is told what's missing ("you have no clean shoes") instead of getting an incomplete outfit.
2. **Decide the slots.** Top, bottom and shoes are always required. Outerwear is also required when the forecast feels colder than 15 °C, the chance of precipitation is at least 50%, or at least 1 mm of rain is expected. The forecast comes from Open-Meteo for the user's rounded location and local date.
3. **Prompt.** Gemini receives compact JSON: each candidate's id, category, slot, colour, material, days since last worn and wears left, plus the forecast. Item names, photos and the user's location are never sent. The response is forced into a JSON schema of `item_ids` plus `explanation`.
4. **Validate.** The answer is rejected if an id isn't a candidate, an item is chosen twice, a slot has more than one item, a required slot is missing, or the explanation is empty. An invalid answer gets one retry, with the reason added to the prompt.
5. **Fall back.** If the retry also fails, or Gemini is unconfigured, unreachable, rate-limited or rejects the model, a deterministic rule picks the least recently worn candidate for each slot. Never-worn items come first; ties go to the item with the most wears left. The rule writes its own explanation, including the weather.

Each outfit records whether Gemini or the fallback chose it. Users see this on the page, and the Grafana dashboard graphs the fallback rate. We set Gemini's thinking budget to zero. In three runs each on `gemini-3.8-flash`, this cut the median response time from 7.5 s to 3.8 s, and every answer was still valid.

### Core Requirements

| Requirement | Implementation |
| --- | --- |
| Docker and Compose | Multi-stage `Dockerfile` (base, test, runtime) with the background-removal model baked in; `docker-compose.yml` runs Postgres, migrations, web, worker and the test suite |
| PostgreSQL | Seven tables, which also hold the job queues; Alembic migrations 0001–0005 run by a Kubernetes Job before each rollout |
| Persistent storage | StatefulSet `postgres` with a volume claim template; on DOKS a 5 GiB DigitalOcean Volume whose storage class retains the data if the claim is deleted |
| Orchestration | Kubernetes Deployments for web (3 replicas, rolling updates with `maxUnavailable: 0`) and worker; readiness, liveness and startup probes; resource requests and limits; a migration Job and a fallback CronJob; Kustomize overlays for minikube and DOKS |
| Deployment on a provider | DOKS cluster in Toronto, images in DigitalOcean Container Registry, HTTPS load balancer on `opencloset.me` |
| Monitoring and observability | `/metrics` on an internal port; Prometheus scrapes pods discovered by annotation; a provisioned Grafana dashboard shows request rate and latency, 5xx errors, queue lengths, job durations, failed jobs, outfits by source, the Gemini fallback rate and database size. DigitalOcean alerts email us when CPU or memory exceeds 70% for 5 minutes or disk exceeds 80% |

**What we measure.** Web and worker pods expose Prometheus metrics on port 9100, and Prometheus finds them by pod annotation.

- Request latency is recorded by route template (`opencloset_http_request_duration_seconds`), so `/items/17` and `/items/18` count as one route.
- The worker reports jobs by queue and result (`opencloset_jobs_total`) and how long each job took (`opencloset_job_duration_seconds`).
- Further counters track outfits by source and by where they were generated, Discord DMs by kind and result, and outfits queued by the daily run.
- On each scrape, the app queries PostgreSQL for queue lengths by status, outfits in the last 24 hours, and the database size against the volume size.

The Grafana dashboard is provisioned from a JSON file in the repository, so a fresh cluster gets the same dashboard.

**Resources.** Every container has requests and limits. The web container requests 100m CPU and 128 MiB, with limits of 500m and 384 MiB. The worker requests 100m CPU and 512 MiB, with limits of one CPU and 1 GiB, because the background-removal model is memory-heavy. These limits are what the DigitalOcean CPU and memory alerts warn about before pods are throttled or killed.

### Advanced features

1. **Serverless daily run (DigitalOcean Functions).** An hourly function calls `POST /internal/daily-run` with a shared secret. The endpoint queues a daily-outfit job for every user whose local morning hour has arrived, using an idempotent `INSERT … ON CONFLICT` so repeated calls never duplicate work or call Gemini twice. A suspended Kubernetes CronJob is kept as a fallback (and runs on minikube).
2. **External service integration.** Users link Discord through OAuth2 and the bot adds them to the OpenCloset server and sends a welcome DM. Each morning the worker DMs the outfit with an image plus the explanation and weather, as well as a laundry reminder listing items in the hamper. Sends are queued and retried with exponential backoff. Permanent failures (for example, DMs blocked) are shown on the OpenCloset settings page. The Open-Meteo API is called with the user's latitude and longitude to retrieve the forecast, which is passed to Gemini so it can pick a weather-appropriate, well-matched outfit.
3. **Security.** HTTPS is one layer of several:
    - **Transport.** The DigitalOcean Load Balancer terminates TLS with a Let's Encrypt certificate for `opencloset.me` and redirects HTTP to HTTPS.
    - **Accounts.** Passwords are hashed with argon2. Sessions are signed cookies that last 14 days, are `SameSite=Lax`, and are HTTPS-only on DOKS.
    - **CSRF.** As well as `SameSite` cookies, a middleware rejects any POST, PUT, PATCH or DELETE whose `Origin` header names a different host.
    - **Isolation between users.** Every query is filtered by the logged-in user's id. Asking for another user's item, photo or outfit returns 404, so the response doesn't even reveal whether it exists.
    - **Uploads.** Photos are checked to be JPEG, PNG or WebP and at most 10 MB, then decoded and re-encoded. This strips EXIF metadata such as GPS location and means no uploaded file is stored as-is.
    - **Internal endpoints.** `POST /internal/daily-run` requires a shared secret in a header, compared in constant time (`hmac.compare_digest`). `/metrics` is served on a separate port (9100) that the load balancer doesn't expose. The automatic FastAPI API docs are switched off.
    - **Secrets.** Credentials live in a Kubernetes Secret that isn't in git, with only templates committed. Every value is quoted, and every credential was rotated after one leaked into an error message (see Lessons Learned).
    - **Privacy toward third parties.** Locations are rounded to one decimal place (about 11 km) before they're stored, and Gemini never receives item names, photos or locations.
4. **Background removal and AI recommendations** run asynchronously in the worker, so slow model and API calls never block a web request.

## User Guide

Open https://opencloset.me in a browser and follow the steps below.

1. **Create an account.** Choose *Create an account*, enter an email and password, then on the settings page set your time zone, your morning hour and your location (latitude and longitude, used for the forecast).

   ![Create an account page](docs/images/register.png)

   ![Settings page](docs/images/settings.png)

2. **Add clothes.** Choose *Add item*, fill in the name, category, colour and material, optionally set *Wears before washing*, and upload a photo. The item page shows "Removing background…" until the cutout is ready.

   ![Add an item form](docs/images/add-item.png)

   ![Item page with background-removed photo](docs/images/item.png)

3. **Browse the wardrobe.** The *Wardrobe* page lists every item with its state and wear count, and can be filtered by category.

   ![Wardrobe page](docs/images/wardrobe.png)

4. **Get today's outfit.** Open *Today's outfit*. If the morning run has not produced one yet, choose *Suggest an outfit*. The page shows the items, the explanation, the forecast and whether Gemini or the rules picked it. *Suggest another* gives a different outfit.

   ![Today's outfit page](docs/images/outfit.png)

5. **Wear it.** Choose *Wear this outfit*. Wear counts go up, and any item that reaches its threshold moves to the hamper; you can also mark single items as worn from their page.
6. **Do the laundry.** The *Laundry* page lists the hamper. Choose *Wash all* to move them to the wash, then *All clean* when they are done, which resets their wear counts.

   ![Laundry page](docs/images/laundry.png)

7. **Link Discord (optional).** On Settings, choose *Link Discord* and approve access. You join the OpenCloset server, get a welcome DM, and from the next morning receive your outfit and laundry reminder by DM. *Unlink* stops the messages.

   ![Morning outfit DM in Discord](docs/images/discord-dm.png)

## Development Guide

The full guide, with every command, troubleshooting tips and tear-down steps, is in [`USER_MANUAL.md`](USER_MANUAL.md). This section summarizes it.

**Credentials sent to TA.** A password-protected archive with the required secrets (database, Gemini, Discord and DigitalOcean Function values) and its password were emailed separately to the TA.

**Using the credentials.** The archive contains a `.env` file.

1. For Docker Compose, put `.env` in the repository root, next to `docker-compose.yml`, then run `docker compose up --build` and open http://localhost:8000.
2. The `.env` file is used by Compose only. On minikube, `scripts/minikube-deploy.sh` creates its own `k8s/overlays/minikube/secrets.env` with random database, session and daily-run secrets, but no Gemini or Discord keys. To enable those, copy the five lines `GEMINI_API_KEY`, `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`, `DISCORD_BOT_TOKEN` and `DISCORD_GUILD_ID` from `.env` into that file, then run the script again.

### Repository layout

| Path | Contents |
| --- | --- |
| `app/` | FastAPI app, templates, recommendation engine, queues, worker, Discord, metrics |
| `migrations/` | Alembic migrations (database schema) |
| `tests/` | pytest suite (runs against PostgreSQL) |
| `Dockerfile`, `docker-compose.yml` | Image and local stack |
| `k8s/base`, `k8s/overlays/{minikube,doks}` | Kubernetes manifests (Kustomize), including monitoring |
| `functions/` | DigitalOcean Function for the daily run |
| `scripts/` | `minikube-deploy.sh`, `doks-deploy.sh`, `do-alerts.sh` |
| `docs/contract.md` | Environment variables, ports and endpoints shared by all components |
| `USER_MANUAL.md` | Full setup, deployment, monitoring and troubleshooting guide |
| `ai-session.md` | Representative AI interactions and how we verified them |

### Environment configuration

Settings come from environment variables (see `docs/contract.md`). Templates are provided and the real files are git-ignored:

- `.env.example` → `.env` for Docker Compose
- `k8s/overlays/minikube/secrets.env` for minikube
- `k8s/overlays/doks/secret.example.yaml` → `secret.yaml` for DOKS (quote every value)
- `functions/.env.example` → `functions/.env` for the DigitalOcean Function

The app runs without optional keys: without `GEMINI_API_KEY` it uses the rule-based recommender, and without the `DISCORD_*` values Discord linking is hidden.

### Database and storage

PostgreSQL 18 holds all data, including photos (stored as bytes, at most 800 px). Migrations run with `alembic upgrade head`; in Compose this is the `migrate` service and in Kubernetes the `migrate` Job. Locally, Compose keeps data in a named volume; on minikube the StatefulSet's claim uses the default storage class; on DOKS it uses a retained DigitalOcean Volume.

### Run and test locally

```bash
cp .env.example .env                       # then fill in SECRET_KEY and POSTGRES_PASSWORD
docker compose up --build                  # db, migrations, web on http://localhost:8000, worker
docker compose --profile test run --rm --build test   # the pytest suite against Postgres
```

### Verify the key workflows

With the Compose stack running, these checks cover each main feature end to end. No API keys are needed: without `GEMINI_API_KEY` every outfit comes from the rule-based fallback.

1. **Accounts and isolation.** Register at http://localhost:8000, then set a time zone, morning hour and location in *Settings*. Register a second account in a private window and open the first account's item URL (`/items/<id>`): it returns 404.
2. **Photos and the worker.** Add an item with a photo. The item page shows "Removing background…" and switches to the cutout when the worker finishes (the first job takes longer while the model loads). `docker compose logs worker` shows the job.
3. **Lifecycle.** Add at least one top, bottom and pair of shoes. Mark a T-shirt (default threshold 1 wear) as worn: it goes straight to the hamper. A pair of shoes (no threshold) stays wearable however many times it is worn.
4. **Outfit.** On *Today's outfit*, choose *Suggest an outfit*. The page shows the items, the explanation and that the rules picked it. *Wear this outfit* raises every item's wear count; choosing it again is refused with "You already wore this outfit."
5. **Laundry.** On *Laundry*, choose *Wash all*, then *All clean*: the items return to clean with their wear counts reset to 0.
6. **Daily run.** Set `DAILY_RUN_SECRET` in `.env`, restart the stack, then call the endpoint twice. The first call queues an outfit for each user whose morning hour has passed and who has no outfit today; the second returns `"queued": 0`, because the insert is idempotent.

```bash
curl -X POST -H "X-Daily-Run-Secret: <your secret>" http://localhost:8000/internal/daily-run
```

7. **Database state.** Query PostgreSQL directly to confirm what the pages show:

```bash
docker compose exec db psql -U opencloset -d opencloset -c "SELECT state, count(*) FROM items GROUP BY state;"
docker compose exec db psql -U opencloset -d opencloset -c "SELECT status, count(*) FROM photos GROUP BY status;"
```

8. **Metrics.** The metrics port (9100) is not published, so read it from inside the container:

```bash
docker compose exec web python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:9100/metrics').read().decode())" | grep opencloset_
```

9. **Persistence.** Run `docker compose down` and then `docker compose up` again (without `-v`): accounts, items and photos are still there, because the database lives in the `pgdata` volume.

### Run on minikube

```bash
minikube start --driver=docker
./scripts/minikube-deploy.sh               # build, load the image, migrate, roll out
kubectl --context minikube -n opencloset port-forward svc/web 8080:80   # http://localhost:8080
```

### Deploy to DigitalOcean

One-time setup (cluster, registry, domain, certificate, `secret.yaml`, alerts and the Function) is described step by step in `USER_MANUAL.md`. Each redeploy is:

```bash
./scripts/doks-deploy.sh    # build for linux/amd64, push to DOCR, run migrations, roll out web and worker
```

## Deployment Information

- **Live URL:** https://opencloset.me
- **Cluster:** DigitalOcean Kubernetes, region Toronto (tor1), namespace `opencloset`
- **Image:** `registry.digitalocean.com/opencloset/opencloset`
- **Daily run:** DigitalOcean Function `opencloset/daily-run`, triggered hourly
- **Monitoring:** Grafana is reached through `kubectl port-forward` (not exposed publicly), and DigitalOcean alerts email the team.

The deployment will remain online until grading is complete.

## AI Assistance & Verification (Summary)

We used an AI coding assistant (Claude Code) throughout the project. Full examples are in [`ai-session.md`](ai-session.md).

**Where AI contributed meaningfully**

- Exploring the architecture, such as Kubernetes versus Swarm and a PostgreSQL-backed job queue instead of a separate broker.
- Debugging production problems from logs and cluster state: the HTTPS load balancer, a crash-looping worker, Gemini silently falling back to rules, and Discord timing bugs.
- Drafting unit tests to improve coverage, and documentation, including `USER_MANUAL.md`.

**A representative mistake.** The AI's first HTTPS configuration attached the certificate but left the load balancer at DigitalOcean's default layer-4 type, which cannot terminate TLS, so the browser showed `ERR_SSL_PROTOCOL_ERROR`. In another case it chose a Gemini model that Google had retired for new keys, and logged the error at a level the pods did not print, so the app quietly used the fallback. We caught the first by reproducing the error with `curl` and inspecting the load balancer with `doctl`, then switched it to a layer-7 (HTTP) forwarding rule; we caught the second through the rising Gemini fallback rate on the Grafana dashboard, then changed the model and raised the log level to WARNING. Details are in `ai-session.md`.

**How we verified correctness**

- An automated test suite (103 tests) runs against a real PostgreSQL before every deploy, and each bug fix added a regression test.
- We checked the live system directly: `curl` against the HTTPS endpoint, `kubectl logs` and `describe`, `doctl` for load balancer and alert settings, and read-only queries on the production database.
- The Grafana dashboard (for example the Gemini fallback rate) and DigitalOcean alerts.
- Manual end-to-end checks in the browser and in Discord.

## Individual Contributions

- **Luohong Wang (platform):** Kubernetes and Kustomize setup for minikube and DOKS, the PostgreSQL StatefulSet and volume, HTTPS and DNS, the deploy scripts, Prometheus and Grafana, DigitalOcean alerts, the DigitalOcean Function.
- **You Li (application):** database schema and migrations, accounts, items and photos, the clothing lifecycle and laundry, the worker and its job queues, the outfit recommendation engine (Gemini prompt, validator and rule-based fallback) with Open-Meteo weather, and the Discord integration (OAuth2 linking, bot and morning DMs).
- **Both:** code review, testing, the presentation, this report and the video.

**A note on the commit history.** Much of the code was written together in live coding sessions, which is why most commits come from Luohong's account (`solomilegend`), including application work listed under You Li above.

## Lessons Learned and Concluding Remarks

- **Keep state in one place.** Putting everything, including the job queues, in PostgreSQL made the web and worker pods disposable and made the system easy to reason about: deleting any pod loses nothing, and the volume keeps the database safe.
- **Defaults on the provider matter.** The default load balancer type and a reused image tag both produced failures that looked like application bugs. Reading the provider documentation and checking actual cluster state found the cause quickly.
- **Make fallbacks visible.** The rule-based fallback kept the app working when Gemini failed, but also hid the failure. Logging the reason at WARNING and graphing the fallback rate fixed that.
- **Probes need to match real start-up times.** The worker takes about 100 seconds to load its model on DOKS; a startup probe stopped the liveness probe from killing it during that time.
- **Handle secrets defensively.** A YAML typing error made `kubectl` print the whole Secret in an error message. We rotated every credential, quoted every value and stopped printing `kubectl` output for Secrets.
- **AI speeds work up but needs checking.** It was most useful for configuration and debugging, and every suggestion still needed verification against tests, logs or the live system.

**Concluding remarks.** OpenCloset meets its objectives: it tracks each garment's lifecycle, recommends a weather-appropriate outfit from wearable clothes every morning, and runs as a monitored, stateless-by-design deployment on DOKS. The project showed us that most of the hard problems in cloud deployment are operational (provider defaults, start-up timing, secret handling, silent fallbacks) rather than in application code. With more time, we would keep a per-day history of suggestions, add a Horizontal Pod Autoscaler for the web and worker Deployments, and move to scheduled, tested database backups or a managed PostgreSQL service.
