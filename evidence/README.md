# Evidence

All screenshots are genuine captures of real interfaces taken on 2026-11-30: GitHub pages in a logged-in
browser, and real console windows running the shown commands against the AWS VM that was live at the time
(`http://100.56.0.52`). The environment was later removed with `terraform destroy` to avoid cost; it can be
recreated from the README, and that IP address is no longer assigned to it.

> **Note on SHAs.** Committing this evidence triggers another pipeline run and deployment, so screenshots show
> the release that was live when they were taken (`fb5162c`), not necessarily the final deployed SHA. The final
> deployed SHA (`d7ed0cb`) was verified via `/health` and `/health/alert-manager` before the environment was removed.

## Screenshots

| Screenshot | What it shows |
|---|---|
| [01-vm.png](01-vm.png) | AWS EC2 console, instance `rfam-vm`: Running, t3.small, Elastic/public IP 100.56.0.52, IMDSv2 required, IAM role for SSM, AMI `ubuntu-noble-24.04`. Two crops of the same console page (summary + AMI rows) joined by a grey line; the header and rows showing the AWS account ID were cropped out |
| [02-containers.png](02-containers.png) | `docker ps` on the VM, executed through **AWS SSM** (no SSH): Ubuntu 24.04.5 LTS, deployed release SHA, 5 containers; both app containers run `ghcr.io/amirweiser/rf-alert-manager:<sha>` and are healthy |
| [03-simulator-alert-opened.png](03-simulator-alert-opened.png) | Simulator against the AWS VM: background traffic and a 3 s burst open no alert; a 20 s emitter seen by two sensors opens exactly **one** OPEN alert containing both sensors |
| [04-simulator-auto-resolved.png](04-simulator-auto-resolved.png) | Same run: emitter stops, alert auto-resolves (`resolution=auto`, 60 s after its last observation), `SUMMARY: 4/4 expectations met`, and the RESOLVED alert from the API |
| [05-pipeline.png](05-pipeline.png) | GitHub Actions run [46409768706](https://github.com/AmirWeiser/Triarii-Research---Home-Assignment---Amir-Weiser/actions/runs/46409768706) on `main`: lint-and-test → build-and-publish → deploy-and-verify, all green |
| [06-deployed-sha.png](06-deployed-sha.png) | Both live health endpoints through the reverse proxy report the same `version` as `origin/main` at that time, with DB/Redis/consumer/resolver `ok` |
| [07-merge-blocked.png](07-merge-blocked.png) | [PR #1](https://github.com/AmirWeiser/Triarii-Research---Home-Assignment---Amir-Weiser/pull/1) with a deliberately failing test: required `lint-and-test` checks fail, build/deploy skipped, **Merge pull request** disabled (no bypass). The PR was closed unmerged and the branch deleted. |

## Captured output and test records

| File | Shows |
|---|---|
| [auto-rollback-test.md](auto-rollback-test.md) | Automatic rollback: a release with an existing image but broken alert-manager config really replaced a running container, failed its health check, and `deploy.sh` restored the previous image **and** configuration; data identical before/after |
| [vm-rollback-and-reboot.txt](vm-rollback-and-reboot.txt) | Manual rollback through the SSM deploy document; services healthy again after `reboot` with no manual action |
| [simulator-vm-run.txt](simulator-vm-run.txt) | An earlier simulator run against the VM (text output, 4/4) |
| [simulator-local-run.txt](simulator-local-run.txt) | Simulator against the local Docker Compose stack (4/4) |

## Relevant GitHub Actions runs

- All runs: https://github.com/AmirWeiser/Triarii-Research---Home-Assignment---Amir-Weiser/actions
- First fully green deploy after fixing the OIDC trust policy:
  [46407146904](https://github.com/AmirWeiser/Triarii-Research---Home-Assignment---Amir-Weiser/actions/runs/46407146904)
- Manual rollback from the GitHub UI (`rollback` workflow, empty input = previous SHA): run
  [46415066079](https://github.com/AmirWeiser/Triarii-Research---Home-Assignment---Amir-Weiser/actions/runs/46415066079)
  succeeded; both health endpoints then reported the previous release `224777d` instead of `fb5162c`.
- Pipeline in `05-pipeline.png`:
  [46409768706](https://github.com/AmirWeiser/Triarii-Research---Home-Assignment---Amir-Weiser/actions/runs/46409768706)
