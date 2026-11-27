#!/usr/bin/env bash
# Откат релиза API.
#   scripts/deploy/rollback.sh <namespace> [revision]
# Определяет стратегию по наличию ресурсов: Argo Rollout -> abort/undo; иначе Deployment -> rollout undo.
set -euo pipefail
NS="${1:?namespace}"
REV="${2:-}"

if kubectl -n "$NS" get rollout credit-scoring-api >/dev/null 2>&1; then
  echo ">> Argo Rollout: abort текущего canary и откат на предыдущую стабильную ревизию"
  kubectl argo rollouts abort credit-scoring-api -n "$NS" || true
  kubectl argo rollouts undo credit-scoring-api -n "$NS" ${REV:+--to-revision=$REV}
  kubectl argo rollouts status credit-scoring-api -n "$NS" --timeout 300s
else
  echo ">> Deployment: kubectl rollout undo"
  kubectl -n "$NS" rollout history deployment/credit-scoring-api
  kubectl -n "$NS" rollout undo deployment/credit-scoring-api ${REV:+--to-revision=$REV}
  kubectl -n "$NS" rollout status deployment/credit-scoring-api --timeout=300s
fi

kubectl -n "$NS" get pods -l app.kubernetes.io/name=credit-scoring-api \
  -o custom-columns=POD:.metadata.name,IMAGE:.spec.containers[0].image,READY:.status.containerStatuses[0].ready
