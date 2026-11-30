# Architecture

## Components

| Component | Process | Responsibility |
|---|---|---|
| **ingestion** | `uvicorn rfam.ingestion.app:app` | Observation ingest (single/batch, atomic validation), observation & sensor queries, rules CRUD, rule seeding from `config/rules.yaml`, rule evaluation, publishing events to Redis |
| **alert-manager** | `uvicorn rfam.alertmanager.app:app` (+2 threads) | Redis Streams consumer (consumer group, explicit `XACK`, `XAUTOCLAIM` recovery), persistence tracking, alert lifecycle, periodic auto-resolver, alerts API |
| **PostgreSQL 16** | `postgres:16-alpine` | Durable state for both services (separate table ownership) |
| **Redis 7** | `redis:7-alpine`, AOF | Asynchronous broker: stream `rf.matches`, consumer group `alert-manager` |
| **Caddy 2** | `caddy:2-alpine` | Reverse proxy; the only published port (80) |

Both backend services run from **one image** (`ghcr.io/amirweiser/rf-alert-manager:<git-sha>`) with different
commands, so one build/tag represents a consistent release of both. There are no synchronous HTTP calls
between the services.

```mermaid
flowchart LR
    S[Sensors / simulator] -->|POST /api/v1/observations| C[Caddy :80]
    U[Operator / CI smoke test] -->|/api/v1/alerts, /health...| C
    C -->|observations, sensors, rules, /health, /metrics| I[ingestion]
    C -->|/api/v1/alerts*, /health/alert-manager| A[alert-manager]
    I -->|1. INSERT observations, UPSERT sensors, COMMIT| PG[(PostgreSQL)]
    I -->|2. XADD match / reset events| R[(Redis Stream rf.matches)]
    R -->|XREADGROUP / XAUTOCLAIM| A
    A -->|handle event + idempotency key in ONE txn, then XACK| PG
    A -.->|resolver thread every 2s| PG
```

## Data flow

1. `POST /api/v1/observations` accepts an object or an array. The whole batch is validated first; any invalid
   item rejects the request with `422` and per-item errors (nothing stored).
2. Observations are inserted and the `sensors` table is upserted (`last_seen = GREATEST(...)`, so late data
   never moves it backwards). The transaction commits.
3. For each observation × enabled rule whose band contains the frequency, one event is published:
   `kind=match` (power > threshold) or `kind=reset` (power ≤ threshold). The event carries a snapshot of the
   rule (threshold, durations, severity, version), so the alert-manager never reads ingestion tables.
   `event_id = "<observation_id>:<rule_id>"`.
4. The alert-manager consumer reads with `XREADGROUP`, applies the event in a single DB transaction that also
   inserts `event_id` into `processed_events` (duplicates are no-ops), commits, then `XACK`s. Failures are not
   acked and are retried by `XAUTOCLAIM` after 60 s idle.
5. The resolver thread periodically runs one atomic `UPDATE ... WHERE last_seen < now() - resolve_after_s`.

## Alert lifecycle

```mermaid
stateDiagram-v2
    [*] --> Pending: match (per rule+sensor+signal tracker)
    Pending --> Pending: match, run < min_duration_s
    Pending --> [*]: reset / gap > CONTINUITY_GAP_S (run restarts)
    Pending --> OPEN: latest continuous run spans >= min_duration_s
    OPEN --> ACKNOWLEDGED: POST /ack
    OPEN --> OPEN: match (dedup update)
    ACKNOWLEDGED --> ACKNOWLEDGED: match (dedup update)
    OPEN --> RESOLVED: idle > resolve_after_s (auto) / POST /resolve (manual)
    ACKNOWLEDGED --> RESOLVED: idle > resolve_after_s (auto) / POST /resolve (manual)
    RESOLVED --> [*]: a later match starts a NEW tracker / alert
```

- **Signal identity**: `(rule_id, frequency within ±SIGNAL_FREQ_TOLERANCE_MHZ of the alert's reference
  frequency)`. Sensors are not part of the identity: one emitter seen by several sensors is one alert with
  several `sensor_ids`. The nearest reference frequency wins (ties: oldest `first_seen`, then `alert_id`).
- **Persistence** is evaluated per `(rule, sensor, signal)` tracker; see DECISIONS.md.

## Data model (PostgreSQL)

Owned by **ingestion**:

| Table | Key columns |
|---|---|
| `observations` | `id` bigserial, `sensor_id`, `timestamp` (event time, timestamptz), `frequency_mhz`, `bandwidth_khz`, `power_dbm`, `lat`, `lon`, `received_at` — indexes on (sensor_id, timestamp), timestamp, frequency |
| `sensors` | `sensor_id` PK, `last_seen` (max event time), `last_lat/lon`, `observation_count` |
| `rules` | `rule_id` PK, band, `threshold_dbm`, `min_duration_s`, `resolve_after_s`, `severity`, `enabled`, `version` |
| `rule_seed_log` | `rule_id` PK — config rules already seeded once (makes seeding idempotent) |

Owned by **alert-manager**:

| Table | Key columns |
|---|---|
| `alerts` | `alert_id` PK, `rule_id`, `state`, `severity`, `frequency_mhz`, `sensor_ids text[]`, `first_seen`, `last_seen`, `occurrences`, `peak_power_dbm`, `resolve_after_s`, `acknowledged_at`, `resolved_at`, `resolution` (auto/manual/expired) |
| `alert_observations` | (`alert_id`, `observation_id`) PK + snapshot (sensor, timestamp, frequency, power) |
| `signal_trackers` | pending condition per (rule, sensor, signal): reference frequency, `last_reset`, current run of matches (JSON) |
| `processed_events` | `event_id` PK — idempotency log (GC after 1 day) |

Each service creates only its own tables at startup (`create_all`); no migrations tool (see DECISIONS.md).

## Deployment topology

```mermaid
flowchart TB
    subgraph GH[GitHub]
      CI[Actions: lint-and-test] --> B[build-and-publish] --> D[deploy-and-verify<br/>environment: production]
      B -->|push :sha| GHCR[(GHCR)]
    end
    D -->|OIDC AssumeRoleWithWebIdentity| IAM[AWS IAM role<br/>ssm:SendCommand on 1 doc + 1 instance]
    IAM -->|SendCommand rfam-deploy action,sha| SSM[AWS SSM]
    subgraph AWS[AWS us-east-1, default VPC]
      subgraph VM[EC2 t3.small, Ubuntu 24.04, SG: 80/tcp only]
        AG[amazon-ssm-agent] -->|git checkout sha; deploy.sh sha| DC[docker compose project rfam]
        DC --- caddy & ingestion & alert-manager & postgres & redis
      end
    end
    SSM --> AG
    DC -->|anonymous pull :sha| GHCR
    D -->|smoke test http://EIP| caddy
```

- **No inbound SSH.** The security group allows only TCP 80. Administration and deployments use SSM
  (outbound HTTPS from the agent).
- `/opt/rfam/repo` is a git checkout; each deploy checks out the deployed SHA so `docker-compose.yml`,
  `Caddyfile` and `deploy.sh` always match the image version.
- `/opt/rfam/.env` (generated by cloud-init with a random DB password, mode 600) never leaves the VM.
- `/opt/rfam/state/{current_sha,previous_sha,deploy.env,history}` track releases; `rfam.service` (systemd)
  starts the current release at boot; containers also have `restart: unless-stopped`.
- Logs: Docker `json-file` 10 MB × 3 per container (daemon default + per-service in compose); journald capped
  at 200 MB.
