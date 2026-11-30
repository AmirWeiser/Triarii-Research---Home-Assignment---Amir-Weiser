# Decisions and trade-offs

## Stack

| Choice | Why |
|---|---|
| **Python 3.12 + FastAPI + Pydantic v2** | Fast to write, strict request validation with good error messages, OpenAPI for free (`/docs`). |
| **PostgreSQL 16 + SQLAlchemy 2** | Transactions, row locks and advisory locks make the lifecycle logic correct under concurrency; `timestamptz`, arrays, `ON CONFLICT` upserts. |
| **Redis Streams (consumer group)** | Durable append-only log with consumer groups, explicit acks, a pending-entries list and `XAUTOCLAIM` — enough at-least-once semantics for this scale with one small container. Kafka/RabbitMQ would add operational weight without benefit here. |
| **Caddy** | Tiny config, sane defaults; can do automatic HTTPS once a DNS name exists. |
| **One image, two services** | Both services share models/config code; one SHA-tagged image means the two can never be deployed at mismatched versions. Each runs as its own container/process with its own health check. |
| **AWS EC2 (t3.small, Ubuntu 24.04) + Terraform + cloud-init** | Reachable by GitHub-hosted runners via AWS APIs, reproducible from code, 2 GB RAM is comfortable for PG + Redis + 2 Python services + Caddy. Instance type is a variable. |

## Shared database (trade-off)

One PostgreSQL instance is shared for simplicity, but **ownership is strict**: ingestion owns `observations`,
`sensors`, `rules`, `rule_seed_log`; alert-manager owns `alerts`, `alert_observations`, `signal_trackers`,
`processed_events`. Neither service reads the other's tables — the event carries a rule snapshot and an
observation snapshot. Splitting into two databases later is a connection-string change. The cost of sharing:
one failure domain and shared resource contention.

## Validation

- All fields required, unknown fields rejected, no type coercion of strings to numbers
  (`"power_dbm": "-40"` is rejected), NaN/Inf rejected.
- `timestamp` must be an ISO-8601 string with an explicit UTC designator (`Z` or `+00:00`). Naive or
  non-UTC offsets are rejected (rather than silently converted) because the sensor contract says UTC.
- Timestamps more than `MAX_FUTURE_SKEW_S` (300 s) in the future are rejected: a sensor with a bad clock
  would otherwise keep alerts open indefinitely.
- **Batches are atomic**: if any item is invalid the whole batch is rejected with `422` listing every error by
  index, and nothing is stored. Rationale: the client gets one unambiguous outcome and can fix and resend
  without having to work out which items were stored (no partial duplicates on retry). Max batch size 1000.

## Rules

- Seeded from `config/rules.yaml` at ingestion startup. Seeding is **idempotent and non-destructive**: a rule
  is inserted only the first time its `rule_id` is seen (recorded in `rule_seed_log`), so API edits are not
  overwritten and API deletions are not resurrected on restart. A Postgres advisory lock serializes seeding
  across replicas.
- `PUT /api/v1/rules/{id}` accepts any subset of fields (e.g. `{"enabled": false}`); the merged rule is
  re-validated. Each update bumps `version`.
- Changes affect new observations only. Active alerts keep their identity; disabling/deleting a rule stops
  new events, so its active alerts auto-resolve after `resolve_after_s`.
- `multi_sensor` was **not implemented** (optional).

## Event-time semantics and the persistence condition

- All alert timestamps (`first_seen`, `last_seen`) come from observation timestamps, never arrival time.
- **Why reset events exist**: if only matches were published, an emitter that dips below threshold between two
  matches would look continuous. Ingestion therefore publishes an event for **every in-band observation** of an
  enabled rule: `match` (power > threshold) or `reset` (power ≤ threshold). Out-of-band observations produce no
  events.
- **Continuity definition**: a *run* is a sequence of matches **from one sensor**, for one rule and signal, with
  event-time gaps ≤ `CONTINUITY_GAP_S` (default 5 s) and **no reset from that sensor in between**. The alert
  opens when the latest run spans ≥ `min_duration_s` of event time (`last.ts - first.ts`). Message count is
  irrelevant: 200 messages within 2 s do not open a 10 s rule.
- Persistence is per sensor because a reset is a statement by one sensor; a weak report from a distant sensor
  must not cancel a strong report from a near one. Once open, an alert aggregates all sensors.
- A tracker stores the matches of its current run. A reset at time `r` removes all matches with `ts ≤ r`, which
  is correct even when the reset arrives late. A late match with `ts ≤ last_reset` is ignored.
- **Limitation**: a sensor that simply stops reporting the signal (no reset) is detected only by the gap rule.
  `CONTINUITY_GAP_S` must be larger than the sensors' reporting interval.

## Signal identity

`(rule_id, frequency)` where frequencies within `SIGNAL_FREQ_TOLERANCE_MHZ` (default ±0.5 MHz) of an active
alert's reference frequency (the first match's frequency, fixed for the alert's life) are the same signal.
Matching is deterministic: nearest reference frequency, then oldest `first_seen`, then `alert_id`. All changes
for a rule are serialized by a per-rule Postgres advisory lock, so concurrent consumers cannot create duplicates.

**Assumption / limitation**: nearby frequencies from different sensors are assumed to be the same emitter.
Two unrelated emitters within the tolerance will be merged into one alert, and a wide-band emitter whose
reported centre frequency drifts more than the tolerance can split into two alerts. Location, bandwidth or
direction-finding would be needed to separate them.

## Late and out-of-order events (lateness policy)

1. **Bounded lateness**: events whose timestamp is older than `MAX_EVENT_LATENESS_S` (default 120 s) relative
   to the alert-manager's wall clock when processed are dropped (`outcome="too_late"` metric). Observations are
   still stored and queryable; they just do not change alert state. Trade-off: a backlog older than the bound
   (e.g. a long Redis/consumer outage or backfilled data) will not produce alerts.
2. **`last_seen` never moves backwards**; a late match inside an active alert still counts as an occurrence,
   peak and contributing observation.
3. **Stale events cannot create obsolete alerts**: a match that falls inside an already-resolved episode for the
   same signal is dropped (`stale`). "Inside" means `ts ≤ last_seen + resolve_after_s` for auto/expired
   resolutions (on-time it would have kept that alert alive), or `ts ≤ resolved_at` for manual resolutions.
4. **Event-time expiry on arrival**: if an active alert's `last_seen` is more than `resolve_after_s` behind a new
   match (consumer caught up after lag, or resolver delayed), the old alert is resolved with
   `resolution="expired"` and the match starts a **new** episode, instead of being merged into an alert that
   should already be closed.
5. The periodic resolver uses wall clock vs. event-time `last_seen`. **Limitation**: it assumes sensor clocks are
   roughly synchronized with the server (NTP) and that pipeline lag is well below `resolve_after_s`. A consumer
   outage longer than `resolve_after_s` can resolve an alert that is in fact still active; it would then be
   reopened as a new alert once the backlog is processed (if within the lateness bound).

## Message guarantees

- **At-least-once** delivery: the consumer `XACK`s only after the DB transaction commits; crash ⇒ message stays
  pending ⇒ reclaimed with `XAUTOCLAIM` after 60 s idle.
- **Idempotent handling**: `processed_events(event_id)` is inserted in the same transaction as the state change;
  a redelivered event is a no-op. Contributing observations have a composite PK. Effectively-once *effects*,
  **not** exactly-once delivery.
- Undecodable messages go to a dead-letter stream `rf.matches.dlq` and are acked.
- **Known gap (dual write)**: ingestion commits observations, then publishes to Redis. A crash or Redis outage
  between the two loses those events (the client gets `503` with "stored but not published"; retrying would
  duplicate observations). **Production fix: transactional outbox** — write events to an `outbox` table in the
  same transaction as the observations, and a relay publishes and marks them sent (at-least-once, deduplicated
  downstream by `event_id`, which already works).
- Redis runs with AOF (`appendfsync everysec`): up to ~1 s of acknowledged-by-Redis events can be lost on a
  Redis crash. `noeviction` so stream data is never silently evicted; the stream is capped at ~100k entries.

## Containers & VM

- Multi-stage `python:3.12-slim` image, non-root user (uid 10001), `HEALTHCHECK` on `/health`, no secrets in the
  image. Postgres/Redis on an internal network only; Caddy publishes port 80 only.
- Secrets: the only secret (Postgres password) is generated **on the VM** by cloud-init and stored in
  `/opt/rfam/.env` (mode 600). It is not in git, the image, the Terraform state, or GitHub.
- HTTP only (no domain). With a DNS name, Caddy would obtain TLS automatically by changing `:80` to the hostname
  and opening 443.

## CI/CD

- **Runners**: GitHub-hosted. No self-hosted runner on the VM (public repo ⇒ fork PRs could run code on it).
- **Deploy transport: AWS SSM Run Command, not SSH**. Port 22 is closed. The GitHub job gets short-lived AWS
  credentials via **OIDC** (no stored AWS keys). The IAM trust policy accepts only
  `repo:AmirWeiser/...:environment:production`; the role may only call `ssm:SendCommand` with **one custom
  document** (`rfam-deploy`) on **one instance**, plus read command results. The document accepts only
  `action ∈ {deploy, rollback}` and `sha` matching `^[0-9a-f]{40}$` — CI cannot run arbitrary shell commands.
- **PRs cannot reach production**: only push-to-main runs `build`/`deploy`; the deploy job uses the `production`
  environment restricted to `main`, and OIDC tokens from PR workflows do not match the trust policy's subject.
- **Consistent releases**: the SSM document does `git checkout <sha>` and runs `deploy/deploy.sh` from that
  checkout, so the image, compose file, Caddyfile and scripts are from the same commit. Rollback checks out
  the old commit too.
- **Verification**: `deploy.sh` waits for container health checks (`compose up --wait`) and checks through
  Caddy that both services report `status=ok` with `version == <sha>` and that the rules and alerts APIs
  answer. Then the pipeline runs `deploy/smoke-test.sh` from the runner against the public URL: both health
  endpoints (incl. DB connectivity and SHA), rules/alerts/sensors APIs, a real ingest (an out-of-band
  observation from `sensor_id=smoke-test`), and `/metrics`.
- **Rollback**: automatic on the VM if verification fails (redeploys the last good SHA with its compose/Caddy
  config, and the job fails); automatic from CI if the external smoke test fails; manual via the `rollback`
  workflow or `deploy/ci-ssm.sh rollback` (previous SHA or any SHA).
  *Tested*: automatic restore after a release that really replaced a running container and failed its health
  check (`evidence/auto-rollback-test.md`); manual rollback through the SSM document
  (`evidence/vm-rollback-and-reboot.txt`); and the `rollback` GitHub workflow run from the UI with an empty input
  (run [46415066079](https://github.com/AmirWeiser/Triarii-Research---Home-Assignment---Amir-Weiser/actions/runs/46415066079)),
  which switched the then-live VM from `fb5162c` to the previous release `224777d` in 35 s; the next merge to `main`
  rolled forward again.
- **Merge blocking**: a GitHub ruleset on `main` (active, empty bypass list) requires a pull request and the
  `lint-and-test` check, and blocks force pushes. Verified with PR #1, which added a failing test: the required
  checks failed and the merge button was disabled (`evidence/07-merge-blocked.png`); the PR was closed unmerged.
- Brief downtime during deploys (containers are recreated); zero-downtime was not attempted.
- **Cost control**: after verification the AWS environment was removed with `terraform destroy`. A repository
  variable `DEPLOY_ENABLED=false` then skips only the deploy job, so `main` stays green and keeps publishing
  SHA-tagged images; unset or `true` restores normal deployment. Recreation is documented in the README.

## Known limitations (not production-ready)

- **Unauthenticated plain HTTP.** All endpoints, including rules management, alert actions and `/metrics`, are
  public with no authentication and no TLS (there is no DNS name; Caddy would add TLS automatically with one).
- **DB → Redis publication gap.** Observations are committed before events are published; a crash or Redis
  outage in between loses alert events for stored observations (see *Message guarantees*; fix: transactional
  outbox).
- **Signal identity is frequency-only.** Unrelated emitters within ±0.5 MHz merge into one alert; a drifting
  emitter can split (see *Signal identity*).
- **Time assumptions.** Sensor clocks must be roughly NTP-synced; events older than 120 s are ignored for
  alerting; a consumer outage longer than `resolve_after_s` can resolve an alert that is still active.
- **Single VM, single replica.** No HA; Postgres/Redis run in containers on the same VM with no backups;
  Terraform state is local (not shared/locked).
- **Schema management.** Tables are created with `create_all`; no migrations, and rollback restores code,
  config and images but not data/schema.
- Caddy has no container health check (the image defines none); its health is covered indirectly because every
  deploy check and smoke test goes through it.
- The deploy smoke test writes one observation (`sensor_id=smoke-test`, 5 MHz, out of every rule band) per
  deployment into production data.

## Future improvements

- Transactional outbox; Alembic migrations; retention/partitioning for `observations` and `alert_observations`.
- API authentication (e.g. API keys / OIDC) and HTTPS with a DNS name.
- Managed Postgres/Redis with backups; Terraform remote state (S3 + locking); Prometheus/Grafana and alerting on
  `rfam_alert_event_errors_total` and pending stream messages.
- Load test and multiple consumer replicas (the design — advisory locks, idempotency, `XAUTOCLAIM` — allows it).
- `multi_sensor` and `sensor_silence` rules, webhook notifications, zero-downtime deploys.
- Signal identity using location/bandwidth to avoid merging unrelated nearby emitters.
