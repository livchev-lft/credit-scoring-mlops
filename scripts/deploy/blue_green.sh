#!/usr/bin/env bash
# Blue-Green деплой через Istio.
#   scripts/deploy/blue_green.sh <namespace> <image> [host]
# Требует: kubectl с доступом к кластеру, Istio, манифест strategies/blue-green-istio.yaml.
set -euo pipefail

NS="${1:?namespace}"
IMAGE="${2:?image}"
HOST="${3:-credit-scoring.example.ru}"
VS=credit-scoring-api-bg

active=$(kubectl -n "$NS" get virtualservice "$VS" \
  -o jsonpath='{.spec.http[?(@.name=="live")].route[?(@.weight==100)].destination.subset}')
active="${active:-blue}"
target=$([[ "$active" == "blue" ]] && echo green || echo blue)
echo ">> активный цвет: $active, деплоим: $target ($IMAGE)"

clone_color() {  # $1=color $2=image: копия базового Deployment с лейблом color
  kubectl -n "$NS" get deployment credit-scoring-api -o json \
  | jq --arg c "$1" --arg img "$2" '
      .metadata.name = "credit-scoring-api-\($c)"
      | del(.metadata.resourceVersion, .metadata.uid, .metadata.creationTimestamp, .status,
            .metadata.annotations["deployment.kubernetes.io/revision"])
      | .spec.selector.matchLabels.color = $c
      | .spec.template.metadata.labels.color = $c
      | .spec.template.spec.containers[0].image = $img' \
  | kubectl -n "$NS" apply -f -
  kubectl -n "$NS" rollout status "deployment/credit-scoring-api-$1" --timeout=300s
}

# 0. Первый запуск: blue создаётся из текущего базового Deployment (тот же образ), база уводится в 0
if ! kubectl -n "$NS" get deployment credit-scoring-api-blue >/dev/null 2>&1; then
  current_image=$(kubectl -n "$NS" get deployment credit-scoring-api -o jsonpath='{.spec.template.spec.containers[0].image}')
  echo ">> инициализация: credit-scoring-api-blue <- $current_image"
  clone_color blue "$current_image"
  kubectl -n "$NS" scale deployment credit-scoring-api --replicas=0
fi

# 1. Неактивный цвет с новым образом
clone_color "$target" "$IMAGE"

# 2. Smoke-тесты нового цвета до переключения трафика
echo ">> smoke-тесты $target"
python scripts/deploy/smoke_test.py --url "https://$HOST/api" --header "x-target-color: $target"

# 3. Переключение 100% трафика
idx_blue=$([[ "$target" == "blue" ]] && echo 100 || echo 0)
idx_green=$((100 - idx_blue))
kubectl -n "$NS" patch virtualservice "$VS" --type=json -p "[
  {\"op\":\"replace\",\"path\":\"/spec/http/2/route/0/weight\",\"value\":$idx_blue},
  {\"op\":\"replace\",\"path\":\"/spec/http/2/route/1/weight\",\"value\":$idx_green}]"
echo ">> трафик переключён на $target. Откат: $0 rollback — или повторный patch весов на $active"

# 4. Пост-проверка: 5 минут следим за ошибками, при превышении — мгновенный откат
if ! python scripts/deploy/check_slo.py --namespace "$NS" --minutes 5 --color "$target"; then
  echo "!! SLO нарушен — откатываем трафик на $active"
  kubectl -n "$NS" patch virtualservice "$VS" --type=json -p "[
    {\"op\":\"replace\",\"path\":\"/spec/http/2/route/0/weight\",\"value\":$((100 - idx_blue))},
    {\"op\":\"replace\",\"path\":\"/spec/http/2/route/1/weight\",\"value\":$((100 - idx_green))}]"
  exit 1
fi
echo ">> релиз $target стабилен; $active оставлен для быстрого отката до следующего релиза"
