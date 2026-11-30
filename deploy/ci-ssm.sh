#!/usr/bin/env bash
# Runs on the GitHub-hosted runner. Invokes the restricted SSM document on the deployment
# instance and streams back the result. Requires INSTANCE_ID and SSM_DOCUMENT env vars and
# AWS credentials (from GitHub OIDC).
#   ci-ssm.sh deploy <sha>   |   ci-ssm.sh rollback ""
set -euo pipefail
action="$1"; sha="${2:-}"
: "${INSTANCE_ID:?}" "${SSM_DOCUMENT:?}"

cmd_id=$(aws ssm send-command \
  --instance-ids "$INSTANCE_ID" \
  --document-name "$SSM_DOCUMENT" \
  --parameters "{\"action\":[\"$action\"],\"sha\":[\"$sha\"]}" \
  --timeout-seconds 900 \
  --comment "github ${GITHUB_RUN_ID:-local} ${action} ${sha}" \
  --query Command.CommandId --output text)
echo "SSM command ${cmd_id} (${action} ${sha})"

status=Pending
for _ in $(seq 1 120); do
  sleep 5
  status=$(aws ssm get-command-invocation --command-id "$cmd_id" --instance-id "$INSTANCE_ID" \
    --query Status --output text 2>/dev/null || echo Pending)
  case "$status" in Pending|InProgress|Delayed) continue ;; *) break ;; esac
done

aws ssm get-command-invocation --command-id "$cmd_id" --instance-id "$INSTANCE_ID" \
  --query '[StandardOutputContent, StandardErrorContent]' --output text || true
echo "SSM status: ${status}"
[ "$status" = "Success" ]
