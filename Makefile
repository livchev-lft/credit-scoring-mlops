PY ?= python
export PYTHONPATH := src:.

.PHONY: help install data train onnx validate optimize benchmark report pipeline test lint api up down drift dashboards rules tf-validate k8s-render

help:            ## список команд
	@grep -E '^[a-z-]+:.*##' Makefile | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

install:         ## зависимости для разработки
	$(PY) -m pip install torch==2.5.1 --index-url https://download.pytorch.org/whl/cpu
	$(PY) -m pip install -r requirements-dev.txt

data:            ## raw -> train/val/test/current
	$(PY) -m credit_scoring.data
train:           ## обучение NN
	$(PY) -m credit_scoring.train
onnx:            ## экспорт в ONNX + сравнение скорости
	$(PY) scripts/model/onnx_conversion.py --export-unfused models/credit_nn_unfused.onnx
validate:        ## валидация конвертации (quality gate)
	$(PY) scripts/model/validate_onnx.py --onnx models/credit_nn.onnx --ckpt models/credit_nn.pt
optimize:        ## pruning + INT8-квантизация
	$(PY) scripts/model/prune.py
	$(PY) scripts/model/quantize_onnx.py
benchmark:       ## нагрузочное тестирование CPU/GPU
	$(PY) scripts/model/benchmark.py
report:          ## docs/BENCHMARK.md из JSON-отчётов
	$(PY) scripts/model/make_benchmark_report.py
pipeline:        ## весь этап 1 через DVC
	dvc repro

test:            ## pytest
	$(PY) -m pytest -q
lint:
	ruff check src api scripts tests airflow

api:             ## API локально
	uvicorn api.app:app --reload --port 8000
up:              ## весь стенд в docker compose
	docker compose up -d --build
down:
	docker compose down -v

drift:           ## дрифт-монитор на current.csv
	$(PY) scripts/monitoring/drift_monitor.py --current data/processed/current.csv
dashboards:      ## пересобрать дашборды Grafana
	$(PY) monitoring/grafana/build_dashboards.py
rules:           ## PrometheusRule из alerts.yml
	$(PY) scripts/monitoring/gen_prometheus_rule.py

tf-validate:     ## terraform fmt + validate всех модулей
	terraform fmt -check -recursive infrastructure
	for d in infrastructure/modules/* infrastructure/stack infrastructure/environments/*; do \
	  terraform -chdir=$$d init -backend=false -input=false >/dev/null && terraform -chdir=$$d validate || exit 1; done
k8s-render:      ## отрендерить манифесты overlay'ев
	for e in staging production; do kubectl kustomize deployment/kubernetes/overlays/$$e > /tmp/$$e.yaml; done
