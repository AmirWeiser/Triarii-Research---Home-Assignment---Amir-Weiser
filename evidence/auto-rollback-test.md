# Automatic rollback test — 2026-11-30, AWS VM i-0cd93ea4f773720ef

## What was tested
A deployment that really replaces a running service and then fails, not just a failed image pull.

- Last good release before the test: 224777d3e2998c53b30822a7001ea3e2dd2fb28c (deployed by pipeline run 46407949313).
- Bad release: commit 9187143 on throwaway branch `demo/broken-deploy` (deleted afterwards). Its
  docker-compose.yml points at the *existing* 224777d image (so the pull succeeds) and gives alert-manager a
  broken DATABASE_URL (host `postgres-does-not-exist`).
- Sent through the same path CI uses: `deploy/ci-ssm.sh deploy 9187143...` -> SSM document `rfam-deploy`
  -> `git checkout 9187143` on the VM -> `deploy/deploy.sh`.

## Expected vs observed
| Step | Observed |
|---|---|
| Image pull | succeeded |
| alert-manager recreated with broken config | yes — crashed: `failed to resolve host 'postgres-does-not-exist'`, `Application startup failed` |
| `docker compose up --wait` | `container rfam-alert-manager-1 is unhealthy` -> verification failed |
| Automatic rollback | `==> automatic rollback to 224777d...` -> git checkout 224777d (old compose/Caddyfile) -> redeploy -> `health + API checks passed` |
| Result reported to caller | `ROLLED BACK ... after 9187143... failed verification`, exit 3, SSM status **Failed** (a CI job would fail) |
| VM state after | repo HEAD = current_sha = 224777d; deploy.env IMAGE_TAG=224777d; alert-manager DATABASE_URL host back to `postgres`; all containers healthy; alert-manager container recreated (proves it was replaced twice) |
| Database | identical before/after (see below); postgres container and volume untouched |

## Data before / after (via public API)
```
### before
observations_total 1115
sensors 6 alerts 1 alert_ids ['alrt-06ec3501a965']
rules ['rule-gnss-l1-interference', 'rule-ism-high-power']
ingestion 224777d3e2998c53b30822a7001ea3e2dd2fb28c
alert-manager 224777d3e2998c53b30822a7001ea3e2dd2fb28c
### after
observations_total 1115
sensors 6 alerts 1 alert_ids ['alrt-06ec3501a965']
rules ['rule-gnss-l1-interference', 'rule-ism-high-power']
ingestion 224777d3e2998c53b30822a7001ea3e2dd2fb28c
alert-manager 224777d3e2998c53b30822a7001ea3e2dd2fb28c
(diff: identical)
```

## VM state after (via SSM; DB credentials masked)
```
repo HEAD: 224777d3e2998c53b30822a7001ea3e2dd2fb28c
current_sha: 224777d3e2998c53b30822a7001ea3e2dd2fb28c
previous_sha: baacba4224847a2ded75c691c9a146f4d66c7635
deploy.env: IMAGE_TAG=224777d3e2998c53b30822a7001ea3e2dd2fb28c
2026-11-30T10:56:54Z d7a8d8fe04de1fa88e9255d0c6c52427477cd0ca
2026-11-30T11:14:39Z baacba4224847a2ded75c691c9a146f4d66c7635
2026-11-30T11:19:31Z 224777d3e2998c53b30822a7001ea3e2dd2fb28c
DATABASE_URL=postgresql+psycopg://rfam:***@postgres:5432/rfam
NAMES                  IMAGE                                                                          STATUS
rfam-alert-manager-1   ghcr.io/amirweiser/rf-alert-manager:224777d3e2998c53b30822a7001ea3e2dd2fb28c   Up About a minute (healthy)
rfam-ingestion-1       ghcr.io/amirweiser/rf-alert-manager:224777d3e2998c53b30822a7001ea3e2dd2fb28c   Up 5 minutes (healthy)
rfam-caddy-1           caddy:2-alpine                                                                 Up 26 minutes
rfam-postgres-1        postgres:16-alpine                                                             Up 26 minutes (healthy)
rfam-redis-1           redis:7-alpine                                                                 Up 26 minutes (healthy)

```

## deploy output (SSM; compose progress lines and traceback frames removed)
```
SSM command 40a56941-0749-4b6f-970d-3a7667fb9172 (deploy 9187143ff5093d2d4f2902eb5772b4dc59953f96)
==> deploying 9187143ff5093d2d4f2902eb5772b4dc59953f96 (currently running: 224777d3e2998c53b30822a7001ea3e2dd2fb28c)
!! deployment of 9187143ff5093d2d4f2902eb5772b4dc59953f96 failed verification
alert-manager-1  | sqlalchemy.exc.OperationalError: (psycopg.OperationalError) failed to resolve host 'postgres-does-not-exist': [Errno -3] Temporary failure in name resolution
alert-manager-1  | ERROR:    Application startup failed. Exiting.
ingestion-1      | INFO:     Started server process [1]
ingestion-1      | INFO:     Waiting for application startup.
ingestion-1      | 2026-11-30 11:19:27,860 INFO rfam.ingestion ingestion started version=224777d3e2998c53b30822a7001ea3e2dd2fb28c seeded_rules=[]
ingestion-1      | INFO:     Application startup complete.
ingestion-1      | INFO:     Uvicorn running on http://0.0.0.0:8000 (Press CTRL+C to quit)
==> automatic rollback to 224777d3e2998c53b30822a7001ea3e2dd2fb28c
==> deploying 224777d3e2998c53b30822a7001ea3e2dd2fb28c (currently running: 224777d3e2998c53b30822a7001ea3e2dd2fb28c)
==> health + API checks passed for 224777d3e2998c53b30822a7001ea3e2dd2fb28c
==> ROLLED BACK to 224777d3e2998c53b30822a7001ea3e2dd2fb28c after 9187143ff5093d2d4f2902eb5772b4dc59953f96 failed verification
 Container rfam-alert-manager-1  Error
dependency failed to start: container rfam-alert-manager-1 is unhealthy
failed to run commands: exit status 3
SSM status: Failed
ci-ssm exit code: 1
```

## Notes
- Impact during the test: alert-manager was unavailable while the broken container crash-looped and until the
  rollback recreated it (bounded by the 180 s `--wait` timeout + redeploy). Ingestion kept its container (its
  configuration did not change). An external 2 s-timeout probe from a laptop was too noisy to measure the
  window precisely (VM-local health latency is 4-8 ms; the laptop -> us-east-1 path added 0.3-2.4 s).
- Not covered: a release whose *database schema* change is incompatible with the previous version; rollback
  restores code/config/images, not data.
