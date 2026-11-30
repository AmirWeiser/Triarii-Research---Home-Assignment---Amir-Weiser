# RF Alert Manager

Backend for an RF spectrum-monitoring network: an **ingestion** service validates and stores sensor
observations and evaluates rules; an **alert-manager** service consumes rule events asynchronously from a
**Redis Stream** and manages the alert lifecycle (persistence → OPEN → ACKNOWLEDGED → RESOLVED). Both run from
one container image behind a **Caddy** reverse proxy, with **PostgreSQL** for state, deployed to an
**Ubuntu 24.04 EC2 VM** by a **GitHub Actions** pipeline (test → build → deploy via SSM → verify → rollback).

- [ARCHITECTURE.md](ARCHITECTURE.md) — components, data flow, data model, deployment topology (diagrams)
- [DECISIONS.md](DECISIONS.md) — trade-offs, late-event policy, message guarantees, limitations
- [AI_USAGE.md](AI_USAGE.md) — how AI was used and where it was wrong
- [evidence/](evidence/) — captured test runs and screenshots

**Deployment status:** the AWS environment was deployed and verified end to end through the pipeline (see
[evidence/](evidence/)), then removed with `terraform destroy` to avoid ongoing cost. It is **not currently
running**; it can be recreated on demand in about 10 minutes (see *Recreating the environment* below). While it is
removed, the repository variable `DEPLOY_ENABLED=false` skips only the deploy job; lint, tests and the SHA-tagged
image publish still run on every push to `main`.

## API (through the proxy)

| Method | Path | Service |
|---|---|---|
| POST | `/api/v1/observations` (object or array; batches are atomic) | ingestion |
| GET | `/api/v1/observations?sensor_id=&min_freq_mhz=&max_freq_mhz=&start=&end=&limit=&offset=` | ingestion |
| GET | `/api/v1/sensors` | ingestion |
| GET/POST | `/api/v1/rules` | ingestion |
| GET/PUT/DELETE | `/api/v1/rules/{rule_id}` (PUT accepts partial body, e.g. `{"enabled": false}`) | ingestion |
| GET | `/api/v1/alerts?state=&severity=&sensor_id=&rule_id=&min_freq_mhz=&max_freq_mhz=` | alert-manager |
| GET | `/api/v1/alerts/{alert_id}` (includes contributing observations) | alert-manager |
| POST | `/api/v1/alerts/{alert_id}/ack`, `/api/v1/alerts/{alert_id}/resolve` | alert-manager |
| GET | `/health` (= `/health/ingestion`), `/health/alert-manager` — DB connectivity, Redis/worker status, deployed `version` | both |
| GET | `/metrics` (= `/metrics/ingestion`), `/metrics/alert-manager` — Prometheus format | both |

Interactive docs: `/docs` (ingestion).

## Run locally

Requirements: Docker with Compose v2.

```bash
cp .env.example .env            # set POSTGRES_PASSWORD to a random value (HTTP_PORT=8088 locally)
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build --wait
curl -s localhost:8088/health; curl -s localhost:8088/health/alert-manager
```

`docker-compose.local.yml` builds the image from source and exposes Postgres/Redis on `127.0.0.1` for tests.
Rules are seeded once from [`config/rules.yaml`](config/rules.yaml).

## Tests

Tests run against real PostgreSQL and Redis (a separate `rfam_test` database and Redis DB 15, so a running
dev stack is not affected).

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
# with the local stack running (see above):
export TEST_DATABASE_URL="postgresql+psycopg://rfam:<POSTGRES_PASSWORD>@127.0.0.1:5432/rfam_test"
ruff check . && ruff format --check .
pytest -v
```

Coverage: validation (`tests/test_validation.py`); lifecycle — short burst, count≠duration, persistence,
interrupted persistence (incl. late reset), gap, dedup, multi-sensor, deterministic signal matching, ack,
auto-resolve + new alert, late events, stale events after resolution, lateness bound, duplicate delivery,
event-time expiry (`tests/test_lifecycle.py`); API + end-to-end ingest → Redis → consumer → alerts API
(`tests/test_api_e2e.py`).

## Simulator

Stdlib-only; runs four scenarios against `rule-ism-high-power` and checks the expected outcome of each.

```bash
python simulator/simulate.py --url http://localhost:8088 --rate 2
python simulator/simulate.py --url http://<VM_IP> --rate 2          # against the deployed VM
```

| Phase | Traffic | Expected |
|---|---|---|
| 1 background | 5 sensors, out-of-band or in-band below −50 dBm | no alert |
| 2 burst | sensor-02 @ 2462 MHz, −35 dBm for 3 s | no alert (< `min_duration_s`=10) |
| 3 persistent | sensor-01 + sensor-03 @ 2437 MHz, ≈−38 dBm for 20 s | one OPEN alert with both sensors |
| 4 disappear | emitter stops, background continues 75 s | alert auto-RESOLVED (`resolve_after_s`=60) |

Options: `--rate` (ticks/s), `--background-s`, `--burst-s`, `--persist-s`, `--resolve-wait`,
`--time-offset-s` (shift event timestamps). Exit code is non-zero if an expectation fails.

## Provision the VM (AWS, Terraform)

Requirements: Terraform ≥ 1.6, AWS credentials with rights to create EC2/IAM/SSM resources.

```bash
cd infra/terraform
terraform init
terraform apply            # -var instance_type=t3.small (default) -var region=us-east-1 (default)
terraform output github_environment_variables
```

Creates: Ubuntu 24.04 EC2 (`t3.small`, encrypted gp3, IMDSv2), Elastic IP, security group with **only TCP 80**
inbound (no SSH), instance role for SSM, the `rfam-deploy` SSM document, and a GitHub OIDC provider + deploy
role restricted to this repo's `production` environment. If the account already has the GitHub OIDC
provider, add `-var create_github_oidc_provider=false`.

cloud-init installs Docker + Compose, configures log rotation and swap, ensures the SSM agent runs, clones the
repo to `/opt/rfam/repo`, generates `/opt/rfam/.env` with a random DB password (never leaves the VM) and
enables `rfam.service`, which starts the deployed release on boot. Nothing runs until the first deployment.

Shell access for debugging (no SSH needed): `aws ssm start-session --target <instance_id>`.

## CI/CD setup (one-time)

1. GitHub → Settings → Environments → `production`: deployment branches = `main`; add the variables from
   `terraform output github_environment_variables` (`AWS_REGION`, `AWS_DEPLOY_ROLE_ARN`, `DEPLOY_INSTANCE_ID`,
   `SSM_DOCUMENT_NAME`, `PUBLIC_URL`). No secrets are needed (OIDC; `GITHUB_TOKEN` for GHCR).
2. Settings → Rules → Rulesets: ruleset on the default branch requiring a pull request and the
   **`lint-and-test`** status check, with an empty bypass list, so a failing test blocks the merge. All changes to
   `main` then go through PRs; merging a PR is the push that triggers build and deploy.
3. The GHCR package `ghcr.io/amirweiser/rf-alert-manager` must be **public** so the VM pulls without
   credentials (it inherits the public repository's visibility; verify under the package settings).

## Deployment pipeline (`.github/workflows/ci-cd.yml`)

| Stage | Trigger | What happens |
|---|---|---|
| `lint-and-test` | every push and PR | Ruff + pytest against Postgres/Redis service containers |
| `build-and-publish` | push to `main`, after tests | builds the image, pushes `ghcr.io/amirweiser/rf-alert-manager:<commit-sha>` |
| `deploy-and-verify` | after build (unless repository variable `DEPLOY_ENABLED` is `false`) | OIDC → AWS; `aws ssm send-command rfam-deploy action=deploy sha=<sha>`; the VM checks out that commit (compose/Caddy/scripts) and runs `deploy/deploy.sh`, which pulls the image, waits for health checks, verifies both services report `version == sha`, and **auto-rolls back** on failure. Then `deploy/smoke-test.sh` checks from the runner, through the public proxy: both health endpoints (incl. DB), rules/alerts/sensors APIs, a real ingest, metrics. If that fails, CI triggers a rollback. |

## Rollback

- **Automatic**: on failed verification on the VM (redeploys last good SHA; the job fails), or when the external
  smoke test fails.
- **Manual (GitHub)**: Actions → `rollback` → Run workflow. Empty input = previous deployed SHA; or enter any
  40-char commit SHA from `main`. The old commit's compose/Caddy config is restored together with its image.
- **Manual (CLI)**, with AWS credentials:
  ```bash
  INSTANCE_ID=<id> SSM_DOCUMENT=rfam-deploy deploy/ci-ssm.sh rollback ""
  ```
- Release state on the VM: `/opt/rfam/state/current_sha`, `previous_sha`, `history`.

## Recreating the environment

The VM, Elastic IP, IAM roles, OIDC provider, security group and SSM document were removed with
`terraform destroy`. The repository, GHCR images (`ghcr.io/amirweiser/rf-alert-manager:<sha>`, public) and
pipeline history are unchanged. To bring the live system back (requires AWS credentials):

1. **Provision** (≈3 min, then ≈3 min for cloud-init and the SSM agent):
   ```bash
   cd infra/terraform
   terraform init && terraform apply
   terraform output github_environment_variables
   ```
2. **Update GitHub** → Settings → Environments → `production` → variables: set `DEPLOY_INSTANCE_ID` and
   `PUBLIC_URL` from the output (`AWS_REGION`, `AWS_DEPLOY_ROLE_ARN` and `SSM_DOCUMENT_NAME` are unchanged because
   their names are fixed). Then Settings → Secrets and variables → Actions → set repository variable
   `DEPLOY_ENABLED` to `true` (or delete it).
3. **Wait for the SSM agent** (`Online`):
   ```bash
   aws ssm describe-instance-information --region us-east-1      --filters Key=InstanceIds,Values=<instance_id> --query 'InstanceInformationList[].PingStatus' --output text
   ```
4. **Deploy the existing image of the latest `main` commit** (no rebuild): Actions → `rollback` → Run workflow
   with the 40-character SHA of `main` as input. It runs the same SSM deploy, health/version checks and smoke
   test as the pipeline. (Or merge any PR to `main`, which builds and deploys through the full pipeline.)
5. **Verify and demo**:
   ```bash
   deploy/smoke-test.sh http://<public_ip> "$(git rev-parse origin/main)"
   python simulator/simulate.py --url http://<public_ip> --rate 2      # expect SUMMARY: 4/4
   ```

The database starts empty (the earlier demo data was not kept); rules are re-seeded from `config/rules.yaml`.
To remove everything again: set `DEPLOY_ENABLED=false`, then `terraform destroy` in `infra/terraform`.

## Configuration (environment variables)

| Variable | Default | Used by |
|---|---|---|
| `DATABASE_URL`, `REDIS_URL` | built in compose from `.env` | both |
| `POSTGRES_PASSWORD` | — (required, generated on VM) | compose |
| `IMAGE_TAG` | — (commit SHA) | compose |
| `MAX_FUTURE_SKEW_S` | 300 | ingestion |
| `CONTINUITY_GAP_S` | 5 | alert-manager |
| `SIGNAL_FREQ_TOLERANCE_MHZ` | 0.5 | alert-manager |
| `MAX_EVENT_LATENESS_S` | 120 | alert-manager |
| `RESOLVER_INTERVAL_S` | 2 | alert-manager |
