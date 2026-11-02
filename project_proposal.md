# OpenCloset: Lifecycle-Aware Outfit Recommendations on DigitalOcean Kubernetes

**Team Members:**   
Luohong Wang - 1005073313  
You Li - 1004891511   

We propose OpenCloset, a smart wardrobe web application that tracks each clothing item's wear-and-wash lifecycle and recommends a weather-appropriate daily outfit from clean/lightly worn cloths. It runs as Docker containers on DigitalOcean Kubernetes (DOKS), with PostgreSQL on a self-managed DigitalOcean Volume.

## 1. Motivation

**Problem.** Every morning, most of us make the same small decision, often half-awake and in a hurry to catch a bus or get to class: what to wear. It sounds trivial, but it goes wrong in predictable ways. We pull on a shirt that has already been worn three times, find our favourite jeans still in the hamper, or leave in a light jacket on a day that drops to 2 °C. The information needed to choose well (which items are clean, how often each has been worn since its last wash, and what the weather will do) is rarely in one place. Most of it lives in the owner's memory, which is not the most reliable if the person just woke up and is in a hurry to leave.

**Users and stakeholders.** Our target users are students and young professionals who do their own laundry and leave early for school or work. Toronto residents are a good example: fall and winter temperatures can swing sharply within a single week, so yesterday's outfit is often a poor guide to today's.

**Why it matters.** Each choice is minor, but it is made every day. Tracking the actual state of each garment reduces accidental re-wears, forgotten laundry and under-dressing for the weather. It also encourages people to wear more of what they already own, rather than cycling through a few favourites or buying more.

**Limitations of existing solutions.** Several wardrobe apps already exist, but none of them knows whether a garment is actually clean.
- **Stylebook** ($4.99 one-time, iPhone and iPad only) [1], [2] is designed for manual cataloguing and collage-style outfit building; its "Outfit Shuffle" draws random combinations rather than tailored recommendations [2].
- **Acloset** (free for up to 100 items) offers AI-generated daily suggestions based on weather and schedule [3]. A comparison published by competitor Indyx cites user complaints about "nonsensical outfit pairings" and the same items being "consistently restyled," although that source is not neutral [4].
- **Indyx** and **Whering** focus on cataloguing, outfit calendars and cost-per-wear tracking [5], [6]. Indyx also sells stylist-made lookbooks and a $12.99/month membership [1], [5], while Whering adds weather-aware outfit suggestions and a "Dress Me" wardrobe shuffle [6].

Across these products, wear history feeds analytics such as cost-per-wear rather than deciding what is available to wear. Based on the feature descriptions we reviewed, none of them models wash state (wears since last wash, in the hamper, in the wash) or uses it to filter recommendations, and none lets users see why an outfit was suggested.

OpenCloset fills that gap. It recommends only from clothes that are ready to wear and explains each pick in plain terms, for example: "clean; navy and grey pair well; you rated this combination 4/5; feels like 6 °C, so a wool coat is recommended."

## 2. Objectives, Architecture, and Key Features

### 2.1 Objectives and core functionality
1. Wardrobe CRUD with photos, categories, colours, materials and flexible attributes.
2. Lifecycle tracking: log wears and washes, and move items to the hamper automatically when they reach their wear threshold.
3. Daily outfit recommendations based on clean items, weather and the requested formality, with user ratings.
4. A cloud deployment that is orchestrated, persistent and monitored.

### 2.2 Architecture

```mermaid
flowchart LR
  U[Browser: HTML/CSS/JS] -->|HTTPS| LB[DO Load Balancer + Let's Encrypt cert]
  LB --> SVC[Service: api]
  subgraph DOKS
    SVC --> A1[FastAPI pod] & A2[FastAPI pod]
    A1 & A2 --> HS[Headless Service: postgres]
    HS --> PG[(Postgres StatefulSet, 1 replica)]
    PG --- PVC[[PVC: do-block-storage, RWO]]
    MIG[Job: alembic upgrade] --> PG
  end
  A1 -->|presigned URLs| SP[(Spaces, private: photos)]
  FN[DO Function: scheduled morning job] -->|secret-header call| LB
  A1 --> OW[OpenWeather] & DC[Discord API: bot DMs]
  MON[DO Monitoring agent + alert policies] -.-> DOKS
```

FastAPI serves both the JSON API and the static frontend, so there is one image and one Service. We considered a separate nginx container, but that adds a deployment unit for little gain at our traffic level.

**Why FastAPI.** Pydantic validation and automatic OpenAPI docs at `/docs` give the two of us a live API contract. Async I/O suits the outbound weather and Discord calls. Django's admin, templates and ORM are mostly unused weight here, and Flask would need several extensions. The tradeoff is that we build auth ourselves, using SQLAlchemy 2.0 with Alembic.

**Why DigitalOcean over Fly.io.** The course says Fly's built-in scaling does not count as orchestration, and running Swarm on Fly is awkward. DOKS is standard Kubernetes with a free control plane, a native block-storage CSI driver and Load Balancer integration.

### 2.3 Required technologies

**Docker and Compose.** The API image is built on `python:3.13` and runs Uvicorn, and the database uses the official `postgres:18` image. `docker-compose.yml` runs the API and Postgres with a named volume (`pgdata`) and a gitignored `.env`, so one command starts the full local stack.

**PostgreSQL and persistent storage.** Postgres runs as a **single-replica StatefulSet**. Its `volumeClaimTemplate` requests a 10 GiB **ReadWriteOnce** volume from the `do-block-storage` StorageClass, which DigitalOcean's CSI driver provisions dynamically as a DigitalOcean Volume (block storage) attached to the Postgres node.
- A **headless Service** gives the pod a stable DNS name (`postgres-0.postgres`). Postgres has no external exposure.
- We set `PGDATA=/var/lib/postgresql/data/pgdata` because a freshly formatted volume contains `lost+found`, and initdb refuses a non-empty mount root.
- Credentials live in a Kubernetes **Secret** and are injected with `envFrom`.
- **Data-loss guards.** StatefulSet PVCs are retained by default, and we set `persistentVolumeClaimRetentionPolicy.whenDeleted: Retain` explicitly. Dynamically provisioned DO volumes default to the `Delete` reclaim policy, so we patch the bound PV to `Retain`.
- **Why one replica.** DO block storage supports only RWO; RWX requires NFS. Replicated Postgres (Patroni or an operator) adds failover paths that we cannot test properly in five weeks. The cost is a few minutes of downtime if the pod reschedules, during which the data stays safe on the volume.
- **Why not a managed database.** The course says managed databases do not count as implementing persistent storage.

**Spaces is not our persistent-storage implementation.** It holds only clothing photos. The bucket is private, and the API issues short-lived presigned PUT and GET URLs. Object keys follow `users/{user_id}/items/{uuid}.jpg`, and Postgres stores only `photo_key`. Keeping images out of the database keeps the volume small.

**Kubernetes.** Kustomize has a `base/` plus two overlays:
- `overlays/minikube` uses `standard`, the minikube hostpath default StorageClass, and a NodePort.
- `overlays/doks` uses `do-block-storage`, a LoadBalancer with HTTPS annotations and two nodes.

The API Deployment has two replicas, readiness and liveness probes on `/healthz`, resource requests and limits, and rolling updates. Alembic migrations run as a **Job** (`alembic upgrade head`) before each rollout, so replicas never race to migrate. Secrets are created from gitignored files and never committed.

**DigitalOcean resources.** The DOKS control plane is free. We pay for two small nodes (from $12/month each), one Load Balancer ($12/month), the volume, and Spaces (from $5/month for 250 GiB of storage and 1 TiB of outbound transfer).

**Monitoring.** DOKS nodes ship with the DigitalOcean metrics agent, so CPU, memory, disk and load appear in Insights. We will set email alert policies for node CPU and memory above 70% for 5 minutes (DO's suggested starting threshold) and disk above 80%. We will also install `kube-state-metrics` for deployment-level views. DO alert policies cover nodes, not volumes. To cover the volume, the API exposes a Prometheus-format `/metrics` endpoint with request rate and latency, recommendation runs, and `pg_database_size` relative to the PVC size. Logs are structured JSON.

### 2.4 Data model (relational, in Postgres)
- `users` (email, password_hash, city, lat/lon, `discord_user_id` NULL, notify_opt_in).
- `categories` (name, slot ∈ {top, bottom, outerwear, footwear, accessory}, default_formality).
- `colors` (name, hex, family, is_neutral) and `item_colors` (item_id, color_id, is_primary).
- `materials` (name, warmth_score, breathability, default_wears_before_wash).
- `items` (owner_id, name, category_id, material_id, pattern, formality_override, wears_before_wash_override, state, wears_since_wash, last_worn_at, photo_key, `attributes JSONB`).
- `wear_events` and `wash_events`, both append-only.
- `color_compatibility` (color_a, color_b, score), seeded with rules.
- `outfits` (user, date, weather snapshot, rating NULL) and `outfit_items`.

**Hybrid tradeoff.** Fields the engine filters or joins on are typed columns with foreign keys and indexes. Long-tail data such as brand, fit, season and size goes in JSONB, which avoids a migration for every new attribute and can take a GIN index. The cost is weaker database-level validation, which Pydantic schemas compensate for.

**Lifecycle state machine.** `clean → worn` happens on a wear event and increments the count. `worn → in_hamper` happens when the count reaches the threshold or the user marks the item. Then `in_hamper → washing → clean`, where the wash event resets the count. Each transition is one transactional service function, and invalid transitions return 409. Because the event logs are append-only, the state can be audited and reconstructed.

### 2.5 Recommendation engine (LLM-assisted, with validated output)
Outfit selection is delegated to a Google Gemini model through the Gemini API. Deterministic code runs before and after the call, so the model never decides what is clean or what the user owns.

1. **Pre-filter (code).** Query the user's wearable items: `clean`, or `worn` but below their wear threshold, and within ±1 of the requested formality. The list is capped at about 40 items, least recently worn first, to bound prompt size and cost.
2. **Prompt.** We send compact JSON only: each candidate's item ID, slot, colours, material and warmth score, pattern, formality, wears since wash and days since last worn; today's forecast (feels-like high and low, precipitation); the requested occasion; and the last 7 days of outfits with their ratings. Photos, names, emails and exact location are never sent.
3. **Structured output.** Gemini is asked for JSON matching a Pydantic schema: up to 3 outfits, each with one item ID per slot (outerwear when cold or wet) and a one-sentence explanation. The API guarantees syntactically valid JSON, but not that the values make sense.
4. **Validate (code).** We reject any outfit that uses an item outside the candidate list, repeats or misses a required slot, or omits outerwear below 12 °C or in rain. Failures are retried once with the errors included in the prompt. If the retry fails, or the API is down or over quota, a deterministic fallback picks the least recently worn candidate for each slot.
5. **Store and deliver.** Results are saved in `outfits` and `outfit_items` with the weather snapshot, model name and prompt version, then shown in the app and sent in the morning Discord DM. The morning job generates each user's outfit once a day, so page loads read from Postgres instead of calling Gemini.

**Why an LLM, and the tradeoffs.** Good pairing depends on taste (colour harmony, style, occasion), which is hard to encode in hand-tuned weights but which a general-purpose model handles well, and it explains its choices in natural language. We call a hosted API rather than training a model, which keeps us within the course's scope warning about ML. The costs:
- **Non-determinism.** Responses vary and cannot be unit-tested like rules, so correctness comes from the validation layer, not from trusting the model. Tests cover the validator and fallback with recorded responses.
- **Latency.** A call takes seconds, which is why outfits are precomputed daily.
- **Data and cost.** Wardrobe data leaves our system, so prompts are minimised. Free-tier prompts may be used by Google to improve its models, so we use the free tier only for development with test data; on the paid tier, one Flash-Lite call per user per day costs well under a cent.

The model name is a configuration value behind an `OutfitRecommender` interface, so we can swap models, or use the deterministic fallback alone, without changing callers. The Gemini API key is stored as a Kubernetes Secret. Future work: learn from ratings, and detect colours from photos.

### 2.6 Advanced features (three planned)
1. **Serverless integration (DigitalOcean Functions).** A Python 3.13 function (the newest Python runtime DigitalOcean Functions supports), `morning-digest`, runs on a scheduled cron trigger. It holds no state and no database credentials. It calls `POST /internal/daily-run` with a shared-secret header, and the API then generates each user's recommendations, finds items at their wear limit and sends each linked user a Discord DM.
2. **External services.**
   - **Weather:** OpenWeather One Call API 3.0 provides hourly feels-like temperature and precipitation by latitude/longitude, with 1,000 free calls/day under the "One Call by Call" subscription. It requires a card on file, and because the subscription defaults to a 2,000-call daily cap, we will lower the cap to 1,000 to avoid charges and pin the API version. Results are cached per city per hour, so one call serves all users. It sits behind a `WeatherProvider` interface. The fallback is Environment Canada's MSC GeoMet OGC API (`citypageweather-realtime`), which is free, keyless and official. It is labelled experimental, covers Canada only and has a nested bilingual schema.
   - **Notifications (Discord bot DMs):** a free Discord bot sends each user a private DM with the daily outfit and laundry reminders. Users click "Connect Discord" in their settings, which runs Discord OAuth2 (`identify` and `guilds.join` scopes); we store their Discord user ID and add them to a small OpenCloset server so the bot shares a server with them, which Discord requires for bot DMs. The morning job then opens a DM channel and posts the message through two REST calls, so no long-running bot process is needed. If a user has disabled DMs from server members, the send fails; we mark notifications as undeliverable and show a hint in the app. Sending sits behind a `Notifier` interface with a log-only fallback, and notification failures never block recommendations. We chose Discord over email because SendGrid no longer has a free plan and Discord is free; the tradeoff is that users need a Discord account, so email remains future work.

### 2.7 Scope and feasibility
In scope: everything mentioned above.    
Out of scope: ML, mobile apps, social features and household mode. The design is feasible for two people in about five weeks: one API image, one database, one function and well-documented managed primitives, split into two parallel tracks with an OpenAPI contract between them.

## 3. Project Plan and Team Responsibilities

| Dates | Stage | Key outputs |
|---|---|---|
| Nov 1–7 | Proposal and setup | Proposal (due Nov 7), repo skeleton, DO account, Functions preview request, API keys |
| Nov 8–14 | Foundations | Compose stack; schema, Alembic and seeds; auth; minikube manifests (StatefulSet, PVC, Secret, migration Job) |
| Nov 15–20 | Core features | Items and photos (Spaces), lifecycle, engine v1 with weather, frontend pages; DOKS, LB and HTTPS; **Team Health Check Nov 16** |
| Nov 21–24 | Demo freeze | Core demo-ready on minikube and DOKS; alerts; **slides due Nov 24** |
| Nov 25–Dec 1 | Advanced features | Functions morning job, Discord bot DMs, isolation tests; **presentation Nov 25 or Dec 2** |
| Dec 2–5 | Final | Fixes, README report, `ai-session.md`, 2–5 min video, live URL; **due Dec 5** |

**Ownership.**
- **[Luohong Wang]: platform and operations.** Dockerfiles and Compose; Kustomize base and overlays; StatefulSet, PVC and Secrets; DOKS, Load Balancer and HTTPS; monitoring and alerts; Function deployment; shared frontend layout and auth pages
- **[You Li]: application.** Schema and Alembic; FastAPI endpoints; authentication and authorization; lifecycle state machine; recommendation engine and its tests; weather provider; Discord bot and OAuth2 linking; the internal daily-run endpoint; presigned URLs; wardrobe and outfit pages.
- **Both:** code review, the final report, the video and the presentation.

**Integration.** We use one GitHub repo with a protected `main`. Work happens on feature branches, and each PR needs a review from the other member plus passing tests. GitHub Issues are grouped into milestones per stage. You Li publishes endpoint stubs in week 1 so the frontend and Function can be built against the OpenAPI spec. Each Friday we deploy `main` to minikube, then to DOKS.

**Dependencies.** The schema must exist before the engine and frontend. Auth comes before user endpoints. The base manifests come before DOKS. The internal endpoint comes before the Function, and the Spaces bucket before photos.

| Risk | Mitigation |
|---|---|
| Functions preview access not granted | Request in week 1; fall back to a CronJob calling the same endpoint |
| Discord DMs blocked or account not linked | Detect the send error, flag the user in the app; log-only `Notifier` fallback |
| Database loss on DOKS | PVC and PV `Retain` policies; never delete the namespace without checking the volume |
| Cost overrun | Two small nodes and one LB; billing alert; tear down after grading |
| Weather API limits or card requirement | Hourly caching; GeoMet fallback |
| Member unavailable or uneven load | Clear owners, cross-reviews, runbooks in the README |
| Scope creep (ML, households) | Placeholders only; freeze on Nov 24 |

## 4. Initial Team Reasoning and AI-Assisted Exploration

### 4.1 Initial Team Reasoning
- **Problem framing:** 
Personally having to pick the appropriate cloth to wear every morning before leaving for work has become a mundane task. I would gladly save some time and thinking effort if an app can tell me how to dress up/layer every morning to help me save some time.
- **Initial technical hypotheses:** 
We will need somewhere to store the cloths related data. Such as image, type, material, color, style, etc. Since postgres is mandatory our original idea was to store everything in postgres. Also we were debating whether the cloths data should be manual user input or LLM based.
- **Open questions:** The cloth recommendation part remains as open question. If we really want to tailor to each user then we will need to somehow store the user preference in our system. Then feed it to the LLM. Also whether we should rely on LLM to give the recommendation or develop our own scoring metrics remain debated. 

### 4.2 Exploration and Evaluation
- **(a) Platform.** We initially wanted to deploy to Fly.io since it worked better as a PAAS. But then due to the mandatory orchestration requirement switching to DigitalOcean seemed like a better choice. 
- **(b) Storage.** The AI suggested Spaces for photos. We checked this against the handout rule that managed services do not count as persistent storage, so Spaces stores only photos, and Postgres stays on a self-managed PVC.
- **(c) Recommendations.** We weighed ML-based recommendations against the handout's scope warning and decided to proceed with going through an LLM gateway with validation layer to avoid scope creep.
## References

[1] J. Kelly, "Can you really organize your closet with an app? How to tell if it's worth your time to set one up," WFTV (distributed by Stacker), Oct. 28, 2026. Accessed: Nov. 1, 2026. [Online]. Available: https://www.wftv.com/news/can-you-really/SAF5WKSDZI3OTFHMH74AFBUQUY/

[2] left brain / right brain, LLC, "Stylebook," Apple App Store. Accessed: Nov. 1, 2026. [Online]. Available: https://apps.apple.com/us/app/stylebook/id335709058

[3] Looko Inc., "Acloset - AI Fashion Assistant," Apple App Store. Accessed: Nov. 1, 2026. [Online]. Available: https://apps.apple.com/us/app/acloset-ai-fashion-assistant/id1542311809

[4] The Indyx Team, "Acloset vs. Indyx: Compare the pros & cons of all the best wardrobe apps," Indyx. Accessed: Nov. 1, 2026. [Online]. Available: https://myindyx.com/versus/acloset-vs-indyx

[5] Indyx Inc., "Indyx: Wardrobe & Outfit App," Apple App Store. Accessed: Nov. 1, 2026. [Online]. Available: https://apps.apple.com/us/app/indyx-wardrobe-outfit-app/id1599179405

[6] Whering Ltd, "Whering: Your Digital Wardrobe," Apple App Store. Accessed: Nov. 1, 2026. [Online]. Available: https://apps.apple.com/gb/app/whering-your-digital-wardrobe/id1519461680