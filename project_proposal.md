# **OpenCloset: Lifecycle-Aware Outfit Recommendations on DigitalOcean Kubernetes**

**Team Members:** Luohong Wang \- 1005073313; You Li \- 1004891511

OpenCloset tracks each garment's lifecycle and recommends a styled, weather-appropriate daily outfit from clothes that are ready to wear. The app runs on DigitalOcean Kubernetes (DOKS) with PostgreSQL on a self-managed Volume.

## **1. Motivation**

**Problem**

Deciding what to wear adds stress to a busy morning, and mistakes are common: re-wearing a shirt worn three times, picking a garment from the hamper, or wearing a jacket too light for the forecast. The information needed to choose well (what is clean, how often each item has been worn since its last wash, the weather) is rarely in one place.

**Users**

The intended users are students and professionals who must dress appropriately daily, especially in cities such as Toronto where temperatures swing sharply.

**Existing solutions**

Stylebook's "Outfit Shuffle" draws random combinations [1], [2]. Acloset suggests outfits from weather and schedule [3]. Indyx and Whering focus on cataloguing and cost-per-wear [4], [5]. In all of them, wear history feeds analytics rather than deciding what is wearable; none appears to model wash state or explain its picks. OpenCloset recommends only from wearable clothes and says why, e.g. "clean; navy and grey pair well; feels like 6 °C, so the wool coat."

## **2. Objectives, Architecture, and Key Features**

### **2.1 Objectives**

1. **A multi-user digital wardrobe.** Users catalogue clothes with photos, colours and materials; uploaded photos get their background removed.
2. **Accurate clothing lifecycle.** The app tracks each item's wear count and state, and notifies the user when an item needs washing.
3. **Useful daily recommendations.** Each morning, users receive a weather-appropriate outfit chosen only from clothes that are ready to wear.
4. **A reliable, monitored cloud deployment.** DigitalOcean alerts and an in-cluster Prometheus and Grafana dashboard monitor the system.

### **2.2 Architecture**

```mermaid
flowchart TB
    U["Browser"] -->|HTTPS| LB["DigitalOcean Load Balancer<br/>TLS termination<br/>Let's Encrypt cert"]

    subgraph DOKS["DigitalOcean Kubernetes (DOKS)"]
        direction TB

        LB --> SVC["Kubernetes Web Service"]

        SVC --> WEB["Web Deployment<br/>FastAPI + Jinja/HTMX<br/>3 replicas"]

        WEB -->|"Read/write wardrobe data<br/>Enqueue photo jobs<br/>Enqueue daily outfit jobs"| PG

        WK["Worker Deployment<br/>1 replica<br/>Photo cutouts + daily outfits"] -->|"Claim jobs with SKIP LOCKED<br/>Store cutouts and outfits"| PG

        PG[("PostgreSQL StatefulSet<br/>1 replica<br/>Wardrobe + job queues")]

        PG --- PVC[("5 GiB PVC<br/>do-block-storage<br/>ReadWriteOnce")]

        MIG["Alembic Migration Job"] -->|"Schema migrations"| PG

        PROM["Prometheus<br/>1 replica, emptyDir<br/>7-day retention"] -->|"Scrape /metrics"| WEB
        GRAF["Grafana<br/>Provisioned dashboard<br/>(ConfigMap)"] -->|"PromQL queries"| PROM
    end

    FN["Scheduled DO Function<br/>Hourly"] -->|"HTTPS POST /internal/daily-run<br/>Shared-secret header<br/>202 Accepted"| LB

    WK -->|"Daily outfit recommendations"| GEM["Gemini API"]
    WK -->|"Weather forecasts"| OM["Open-Meteo API"]
    WK -->|"Outfit and laundry DMs"| DC["Discord API"]

    WEB -.->|"On-demand outfit"| GEM
    WEB -.->|"On-demand forecast"| OM
    WEB -.->|"OAuth2 account linking"| DC

    MON["DigitalOcean Monitoring<br/>Node CPU, memory, disk alerts<br/>(email)"] -.-> DOKS
```

One image runs two roles: the web Deployment (FastAPI, server-rendered Jinja/HTMX, 3 replicas) serves requests, and the worker processes two Postgres-backed job queues, background removal and daily outfit generation.

### **2.3 Required technologies**

**Docker and Compose.** One Dockerfile packages the Python application on `python:3.13-slim`. `docker-compose.yml` runs `web` and `worker` (same image, different commands) and `db` (`postgres:18`) with a named volume `pgdata`.

**PostgreSQL and persistent storage.** Postgres is a **single-replica StatefulSet** requesting a 5 GiB **ReadWriteOnce** volume from `do-block-storage`, provisioned as a DigitalOcean Volume. A headless Service gives it a stable DNS name, and credentials live in a Secret. PVC retention and PV reclaim policies are both Retain, so deleting a workload does not delete the data.

* **Why one replica:** DO block storage is RWO only, and replicated Postgres (Patroni or an operator) adds failover paths we cannot test in five weeks. A rescheduled pod costs minutes of downtime; data stays on the volume.

**Designing for replicas.** Web pods are stateless: sessions are signed cookies any replica can verify, and shared state such as the one-outfit-per-day constraint lives in Postgres. Both job queues are Postgres tables read with `SELECT … FOR UPDATE SKIP LOCKED`, so workers never take the same job and no message broker is needed.

**Kubernetes.** Kustomize `base/` with `overlays/minikube` (hostpath storage, NodePort) and `overlays/doks` (`do-block-storage`, LoadBalancer with HTTPS). Deployments have `/healthz` probes, resource limits and rolling updates. Migrations run as a Job before each rollout, so replicas never race.

**Monitoring.** DigitalOcean Monitoring emails alerts when node CPU or memory stays above 70% for 5 minutes or disk exceeds 80%. Since DO alerts don't cover volumes, web pods also expose Prometheus `/metrics`: request latency, queue lengths, today's fallback rate and database size against the 5 GiB PVC. An in-cluster Prometheus scrapes them and a ConfigMap-provisioned Grafana dashboard displays them.

### **2.4 Database Design**

* users (user\_id, email, password\_hash, lat, lon, timezone, morning\_hour, discord\_user\_id NULL). Location is rounded to about 10 km.
* items (item\_id, user\_id, category, material, colour, state, wears\_since\_wash, wear\_threshold, last\_worn\_at, photo\_id NULL). wear\_threshold defaults by category (e.g. jeans 4, T-shirts 1) and the user can change it.
* photos (photo\_id, user\_id, original BYTEA, cutout BYTEA NULL, status, attempts, created\_at). Status (queued, processing, done, failed) makes this table the cutout queue. Uploads are resized to 800 px max.
* wear\_events and wash\_events (item\_id, timestamp), append-only, so wear counts can be audited and rebuilt.
* outfits (outfit\_id, status, attempts, notified\_at, user\_id, date, weather JSONB, source, model, explanation) with UNIQUE(user\_id, date). Source records Gemini or fallback.
* outfit\_items (outfit\_id, item\_id).

**Lifecycle.** `clean → worn` on wear; `worn → in_hamper` at the threshold or manually. `in_hamper → washing → clean` resets the count. Each transition is one transaction; invalid transitions return 409.

### **2.5 Outfit Recommendation Engine**

The worker runs the engine for scheduled outfits; the web pod runs it only for early on-demand requests. An LLM chooses the outfit, but code runs before and after the call:

* **Filter.** Select the user's clean items or those worn below threshold.
* **Prompt.** Send compact JSON: each candidate's item ID, category, colour, material and days since last worn, plus the day's forecast. No photos, names or exact location are sent. Gemini returns item IDs and a short explanation.
* **Validate.** Check that every item came from the candidate list and that a top, bottom and shoes are present, plus outerwear when cold or wet. An invalid answer is retried once.
* **Fallback.** If the retry fails or Gemini is unavailable or over quota, code picks the least recently worn candidate in each category, stored with source = fallback (feeding the fallback-rate metric) and a templated explanation.

**Why an LLM.** Rules can pick clean, weather-appropriate items but can't judge style or explain picks, and training our own model is out of scope. The LLM only chooses among pre-filtered candidates, answers are validated, and failures fall back to rules.

### **2.6 Background Removal**

Uploaded photos are resized and stored with `status = queued`, so the upload returns immediately. The worker claims each photo and runs rembg [6], a Python library using ONNX Runtime to run U²-Net-p [7], a 4.6 MB pretrained segmentation model built into the image so pods start without downloading it. The transparent result is saved in `photos.cutout`. A failing photo is retried, then marked failed; the item keeps its original photo.

### **2.7 Advanced features**

1. **Serverless (DigitalOcean Functions).** A stateless hourly function holds no database credentials; it calls `POST /internal/daily-run` with a shared-secret header. The endpoint enqueues a `pending` outfit for each user whose local morning hour has arrived and returns `202 Accepted` immediately, so nothing times out. `UNIQUE(user_id, date)` makes repeated calls harmless. The worker generates each outfit and sends the Discord DM, retrying failed notifications without regenerating. Fallback: a Kubernetes CronJob calling the same endpoint.
2. **External services.**
   1. *Discord DMs:* Users link Discord via OAuth2. The worker sends outfits and laundry reminders through two REST calls, so no bot process runs. Failures are flagged in the app without blocking recommendations.
   2. *Weather:* Open-Meteo, free and keyless, cached per location per hour.
3. **Security.**
   1. Per-user accounts with hashed passwords, ownership checks on every query, and credentials in Kubernetes secrets.
   2. A low-cost domain is delegated to DigitalOcean, which issues a free autorenewing Let's Encrypt certificate. The Load Balancer terminates TLS and redirects HTTP to HTTPS; traffic to the pods is plain HTTP inside the private network.

### **2.8 Scope and feasibility**

Out of scope: training ML models, mobile apps and social features. A simple server-rendered UI lets us spend most of the five weeks on cloud work.

## **3. Project Plan and Team Responsibilities**

| Dates | Stage | Key outputs |
| :---- | :---- | :---- |
| Nov 1–7 | Setup | Proposal, repo skeleton, API keys, register domain |
| Nov 8–14 | Foundations | Schema and migrations, accounts, items and photos, Dockerfile and Compose (You). minikube manifests: StatefulSet, PVC, Secrets, migration Job (Luohong) |
| Nov 15–20 | Core | Worker queues, lifecycle, engine validator (You). DOKS, LB, HTTPS, alerts, `/metrics`, Prometheus and Grafana (Luohong) |
| Nov 21–24 | Demo freeze | Core requirements demo-ready on minikube and DOKS; slides Nov 24 |
| Nov 25–Dec 1 | Advanced | Function, Discord linking and DMs, isolation tests |
| Dec 2–5 | Final | Fixes, README report, `ai-session.md`, video, live URL |

**Ownership.**

* **Luohong Wang: platform.** Kustomize, StatefulSet, DOKS, HTTPS, monitoring and alerts, Function deployment.
* **You Li: application.** Schema, accounts, items and photos, background removal, worker queues, lifecycle, recommendation engine, Discord, daily-run endpoint.
* **Both:** code review, report, video and presentation.

**Integration.** Protected `main`, feature branches, and every PR needs the other member's review and passing tests. The contract between tracks is the image, its environment variables, `/healthz` and `/metrics`, fixed in week 1. Each Friday we deploy `main` to minikube, then DOKS.

| Risk | Mitigation |
| :---- | :---- |
| Regressions as features land | Test suite against Postgres in Compose, run before every deploy |
| Database loss on DOKS | `Retain` policies; check the volume before deleting anything |
| Cost overrun | Billing alert; tear down after grading |

## **4. Initial Team Reasoning and AI-Assisted Exploration**

### **4.1 Initial Team Reasoning**

* **Problem framing:** Picking clothes every morning had become a mundane task. We wanted an app that tells us how to dress for the day.
* **Initial technical hypotheses:** Since Postgres is mandatory, our original idea was to store everything, photos included, in Postgres. We also debated hand entry versus LLM extraction of item data.
* **Open questions:** How to tailor recommendations per user, and whether to rely on an LLM or build our own scoring.

### **4.2 Exploration and Evaluation**

* **Platform.** We first wanted Fly.io as a simpler PaaS, but the orchestration requirement made DigitalOcean Kubernetes the better choice.
* **DB.** We had extensive discussions on the table schemas and what needs to be stored where. In the end we decided to have multiple tables schemas with each one serving a dedicated purpose, while linking them together using unique ids.
* **AI-assisted exploration.** AI was used to evaluate implementation complexity and difficulties. For exmaple, AI helped us explore orchestration via DigitalOcean Kubernetes vs Docker Swarm. Giving us the pros and cons of each orchestration method. 

## **References**

[1] J. Kelly, "Can you really organize your closet with an app? How to tell if it's worth your time to set one up," WFTV (distributed by Stacker), Oct. 28, 2026. Accessed: Nov. 1, 2026. [Online]. Available: https://www.wftv.com/news/can-you-really/SAF5WKSDZI3OTFHMH74AFBUQUY/

[2] left brain / right brain, LLC, "Stylebook," Apple App Store. Accessed: Nov. 1, 2026. [Online]. Available: https://apps.apple.com/us/app/stylebook/id335709058

[3] Looko Inc., "Acloset - AI Fashion Assistant," Apple App Store. Accessed: Nov. 1, 2026. [Online]. Available: https://apps.apple.com/us/app/acloset-ai-fashion-assistant/id1542311809

[4] Indyx Inc., "Indyx: Wardrobe & Outfit App," Apple App Store. Accessed: Nov. 1, 2026. [Online]. Available: https://apps.apple.com/us/app/indyx-wardrobe-outfit-app/id1599179405

[5] Whering Ltd, "Whering: Your Digital Wardrobe," Apple App Store. Accessed: Nov. 1, 2026. [Online]. Available: https://apps.apple.com/gb/app/whering-your-digital-wardrobe/id1519461680

[6] D. Gatis, "rembg," GitHub. Accessed: Nov. 6, 2026. [Online]. Available: https://github.com/danielgatis/rembg

[7] X. Qin, Z. Zhang, C. Huang, M. Dehghan, O. R. Zaiane, and M. Jagersand, "U²-Net: Going deeper with nested U-structure for salient object detection," *Pattern Recognition*, vol. 106, 2020, Art. no. 107404.