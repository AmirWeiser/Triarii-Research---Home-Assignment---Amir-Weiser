# AI usage

## Tools

- **Claude Code (Anthropic, model Claude Opus 5.5)** in the terminal, acting as a pair programmer with access
  to the repository, Docker, Terraform and the AWS CLI on my machine.
- I (Amir) wrote the working brief (stack, priorities, mandatory requirements), reviewed the architecture
  plan, made the infrastructure/provider decisions, sent design corrections mid-implementation, configured the
  GitHub settings (environment, ruleset), and reviewed the code and documents.

## What the AI did

- Read the assignment PDF and proposed the architecture plan (two services from one image, Redis Streams with a
  consumer group, table ownership, SSM + OIDC deployment, automatic rollback).
- Wrote the application code, tests, simulator, Dockerfile/compose/Caddyfile, Terraform/cloud-init, GitHub
  Actions workflows, deploy scripts and these documents.
- Ran everything it claims works: the local compose stack, the test suite (against real Postgres/Redis), the
  simulator, `terraform plan/apply`, SSM checks on the VM, and the GitHub Actions runs.

## Where the AI was wrong or incomplete, and what changed

These are the actual issues encountered in this session (not hypothetical):

1. **Persistence could be fooled by an interrupted signal (design gap, caught by me in review).** The first plan
   published only *matching* observations, so a signal that dipped below threshold between two matches would
   look continuous. Changed: ingestion publishes a `reset` event for in-band, below-threshold observations;
   persistence is tracked per (rule, sensor, signal); resets remove earlier matches even when they arrive late.
   Tests: `test_interrupted_condition_is_not_continuous`, `test_late_reset_still_breaks_persistence`.
2. **Late-event policy was too weak (caught by me).** The plan only dropped events older than a resolved alert's
   `last_seen`; a delayed event from just after `last_seen` could still start a tracker and open an obsolete
   alert. Changed: bounded lateness (`MAX_EVENT_LATENESS_S`) plus "inside a resolved episode" check
   (`last_seen + resolve_after_s`, or `resolved_at` for manual). Test: `test_stale_event_after_resolution_does_not_reopen`.
3. **Event-time expiry on arrival was missing (caught by me).** A lagging resolver could let a new episode merge
   into an alert that should have expired. Changed: a match more than `resolve_after_s` after `last_seen`
   resolves the old alert (`expired`) and starts a new one. Test: `test_match_after_event_time_expiry_starts_new_episode`.
4. **VM size**: the AI proposed `t3.micro` and assumed free-tier eligibility; I asked for `t3.small` as a variable.
5. **Tests "hung" locally.** Default URLs used `localhost`, which on this Windows machine tries IPv6 first and
   took ~2 s per connection; the suite ran for >5 minutes. The AI diagnosed it by timing Redis connections and
   switched defaults to `127.0.0.1` (suite now ~35 s).
6. **Deploy scripts were committed without the executable bit** (Windows checkout), which would have broken the
   SSM `exec ./deploy/deploy.sh`. Found when inspecting `git ls-files -s`; fixed with `git update-index --chmod=+x`.
7. **CI rollback step could roll back twice.** The first workflow ran a rollback on *any* failure; when the VM
   had already auto-rolled back, that would have gone back one more release. Changed to run only when the SSM
   deploy succeeded but the external smoke test failed.
8. **Simulator noise could legitimately reset the demo emitter.** Random weak in-band noise could land within the
   ±0.5 MHz tolerance of the persistent emitter on the same sensor. Background noise now avoids the scenario
   frequencies.
9. **Other sensors' pending matches were not folded into a newly opened alert.** Found when the simulator
   reported `occurrences=60` for ~80 matching observations from two sensors. Changed: on opening, the alert
   absorbs pending runs of other sensors for the same signal.
10. **SSM document used bash-only `set -o pipefail`.** `aws:runShellScript` executes with `/bin/sh` (dash) on
    Ubuntu, so the first real deploy failed with `set: Illegal option -o pipefail`. Changed to `set -eu`
    (`deploy.sh` itself is a bash script and keeps `pipefail`).
11. **OIDC trust policy used the old `sub` claim format.** The first CI deploy failed with
    `Not authorized to perform sts:AssumeRoleWithWebIdentity`. CloudTrail showed GitHub now sends
    `repo:AmirWeiser@<owner_id>/<repo>@<repo_id>:environment:production`; the trust policy now matches that exact
    (ID-pinned) subject.
12. Minor: Ruff's `B008` rule flagged FastAPI's idiomatic `Depends()`/`Query()` defaults; ignored in config.
    The first draft of the resolver SQL multiplied a float column by a `text()` interval, which the AI rewrote
    to `make_interval(secs => ...)` before running it.

## How I verified the AI's output

Every behaviour claimed in README/DECISIONS is covered by a test or was observed directly (simulator output,
`curl` through Caddy, SSM command output on the VM, GitHub Actions logs). See `evidence/`.
