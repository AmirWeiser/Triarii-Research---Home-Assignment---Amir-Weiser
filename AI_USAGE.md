# AI usage

## Tools and division of work

- **Claude Code** (Anthropic, model Claude Opus 5.5), used in the terminal with access to the repository, Docker,
  Terraform and the AWS CLI on my machine.
- **What I did:** wrote the working brief (stack, priorities, constraints), approved the architecture plan,
  sent design corrections during implementation (items 1–4 and 13 below, plus requirements for scoped OIDC/SSM
  permissions, deploying config together with the image, and verifying both services' SHA), authorized the AWS
  resources and the rollback test, and configured the GitHub `production` environment and the `main` ruleset.
- **What the AI did:** read the assignment, proposed the architecture, wrote the code, tests, simulator,
  container/compose/proxy config, Terraform/cloud-init, workflows, deploy scripts and documentation, and ran the
  verification (tests, local stack, simulator, `terraform apply`, SSM commands on the VM, pipeline monitoring).
  With my authorization it also used my logged-in browser to open and close the merge-blocking demo PR, removed
  the admin bypass from the ruleset, and captured the screenshots in `evidence/` (browser pages and real console
  windows running the shown commands).

## Where the AI was wrong or incomplete, and what changed

Only issues that actually occurred in this project are listed.

**Design gaps I caught in review**

1. **Interrupted signals looked continuous.** The first plan published only *matching* observations, so a
   signal dipping below threshold between two matches would count as persistent. Fix: ingestion also publishes
   `reset` events for in-band, below-threshold observations; persistence is tracked per (rule, sensor, signal);
   a reset removes earlier matches even if it arrives late. Tests: `test_interrupted_condition_is_not_continuous`,
   `test_late_reset_still_breaks_persistence`.
2. **Weak late-event policy.** The plan only ignored events older than a resolved alert's `last_seen`; a delayed
   event from just after it could still open an obsolete alert. Fix: bounded lateness (`MAX_EVENT_LATENESS_S`)
   and a "falls inside a resolved episode" check. Test: `test_stale_event_after_resolution_does_not_reopen`.
3. **No event-time expiry on arrival.** A lagging resolver could let a new episode merge into an alert that
   should already have expired. Fix: such a match resolves the old alert (`expired`) and starts a new episode.
   Test: `test_match_after_event_time_expiry_starts_new_episode`.
4. **VM size.** The AI proposed `t3.micro` and assumed free-tier eligibility; changed to a `t3.small` variable.

**Deployment problems found when running against real infrastructure**

5. **SSM document used `set -o pipefail`.** `aws:runShellScript` runs `/bin/sh` (dash) on Ubuntu, so the first
   deploy failed with `set: Illegal option -o pipefail`. Fix: POSIX `set -eu` in the document (`deploy.sh` is
   bash and keeps `pipefail`).
6. **OIDC trust policy used an outdated `sub` format.** The AI wrote `repo:<owner>/<repo>:environment:production`;
   the first CI deploy failed with `Not authorized to perform sts:AssumeRoleWithWebIdentity`. The AI looked up
   the rejected request in CloudTrail, which showed GitHub now sends
   `repo:AmirWeiser@<owner_id>/<repo>@<repo_id>:environment:production`. Fix: the trust policy matches that exact,
   ID-pinned subject (`github_oidc_subject` variable).
7. **Deploy scripts committed without the executable bit** (Windows working copy), which would have broken
   `exec ./deploy/deploy.sh` on the VM. Found via `git ls-files -s`; fixed with `git update-index --chmod=+x`.
8. **CI rollback step could roll back twice.** It originally ran on any failure, including after the VM had
   already rolled itself back. Fix: it runs only if the SSM deploy succeeded and the external smoke test failed.

**Bugs found by running the system**

9. **Other sensors' pending matches were not folded into a newly opened alert** (simulator reported 60
   occurrences for ~80 matching observations from two sensors). Fix: a new alert absorbs other sensors' pending
   runs for the same signal. Test: `test_other_sensors_pending_matches_are_folded_into_new_alert`.
10. **Simulator noise could legitimately reset the demo emitter** (random weak in-band noise within ±0.5 MHz on
    the same sensor). Fix: background noise avoids the scenario frequencies.
11. **Test suite appeared to hang.** Defaults used `localhost`, which on this Windows machine tried IPv6 first
    (~2 s per connection). Fix: defaults use `127.0.0.1`.
12. Minor: Ruff `B008` flags FastAPI's idiomatic `Depends()`/`Query()` defaults (ignored in config). The first
    draft of the resolver SQL multiplied a float column by a `text()` interval; rewritten to
    `make_interval(secs => ...)` before it was run.

**Verification design**

13. **The first automatic-rollback test was too weak.** The AI proposed deploying a commit with no image. I
    pointed out that a failed pull happens before running containers are touched, so it would not prove recovery.
    The test actually run uses an existing image with a broken alert-manager configuration, so a running service is
    replaced, fails its health check and must be restored (`evidence/auto-rollback-test.md`).

## How the output was verified

Claims in README/DECISIONS are backed by automated tests (CI) or by observed runs recorded in `evidence/`:
simulator runs (local and against the VM), SSM output from the VM, the rollback/reboot tests and GitHub Actions
runs. Screenshots are listed in `evidence/README.md`.
