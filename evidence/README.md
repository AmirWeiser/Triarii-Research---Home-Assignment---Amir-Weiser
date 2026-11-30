# Evidence

Screenshots / captured output demonstrating the running system:

| File | Shows |
|---|---|
| simulator-local-run.txt | simulator against the local compose stack: burst ignored, alert opened, auto-resolved |
| vm-rollback-and-reboot.txt | SSM deploy + rollback on the VM, services restored after VM reboot |
| simulator-vm-run.txt | simulator against the deployed VM (commit baacba4, deployed by the pipeline): 4/4 expectations met |
| CI run 46407146904 | https://github.com/AmirWeiser/Triarii-Research---Home-Assignment---Amir-Weiser/actions/runs/46407146904 — test → build → deploy-and-verify green |
| CI run 46407610277 | branch `demo/failing-test`: lint-and-test fails, build/deploy skipped |

## Screenshots to capture (PNG, add to this folder)

| File | How |
|---|---|
| `01-vm-ec2-console.png` | AWS console → EC2 → instance `rfam-vm` (Ubuntu 24.04, t3.small, running) |
| `02-containers.png` | `aws ssm start-session --target <instance_id>` then `sudo docker ps` (5 healthy containers) |
| `03-simulator-alerts.png` | `python simulator/simulate.py --url http://<VM_IP> --rate 2` — phases 1-3 PASS |
| `04-auto-resolve.png` | same run, phase 4 PASS + `curl http://<VM_IP>/api/v1/alerts?state=RESOLVED` |
| `05-pipeline.png` | GitHub Actions run: lint-and-test → build-and-publish → deploy-and-verify all green |
| `06-deployed-version.png` | `curl http://<VM_IP>/health` and `/health/alert-manager` showing `version` = commit SHA |
| `07-merge-blocked.png` | PR from `demo/failing-test`: failing `lint-and-test`, merge blocked |
