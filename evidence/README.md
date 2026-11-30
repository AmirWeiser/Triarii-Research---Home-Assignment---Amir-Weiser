# Evidence

## Captured output (text)

| File | Shows |
|---|---|
| `simulator-local-run.txt` | Simulator against the local compose stack: background and burst ignored, alert opened, auto-resolved (4/4) |
| `simulator-vm-run.txt` | Simulator against the AWS VM (release deployed by the pipeline): 4/4 expectations met |
| `auto-rollback-test.md` | Broken release (existing image, broken alert-manager config) deployed via SSM → unhealthy → automatic restore of the previous image **and** configuration; data identical before/after |
| `vm-rollback-and-reboot.txt` | Manual rollback via the SSM document; services back automatically after `reboot` |

GitHub Actions history (all runs): https://github.com/AmirWeiser/Triarii-Research---Home-Assignment---Amir-Weiser/actions

## Screenshots (PNG)

| File | Content |
|---|---|
| `01-vm.png` | EC2 instance `rfam-vm`: running, Ubuntu 24.04, t3.small |
| `02-containers.png` | `docker ps` on the VM: 5 containers, app images tagged with the deployed SHA, healthy |
| `03-simulator-alert-opened.png` | Simulator against the VM: phases 1–3 PASS (no alert for burst, one alert from two sensors) |
| `04-simulator-auto-resolved.png` | Phase 4 PASS + `RESOLVED`/`auto` alert from the API |
| `05-pipeline.png` | One `main` run: lint-and-test → build-and-publish → deploy-and-verify green |
| `06-deployed-sha.png` | `/health` and `/health/alert-manager` through the proxy reporting the same SHA as the pipeline run |
| `07-merge-blocked.png` | PR with a failing test: `lint-and-test` failed, merge blocked |
