"""Генерирует PrometheusRule (CRD Prometheus Operator) из monitoring/prometheus/alerts.yml.

    python scripts/monitoring/gen_prometheus_rule.py          # записать
    python scripts/monitoring/gen_prometheus_rule.py --check  # CI: упасть, если файл устарел
"""

import argparse
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "monitoring/prometheus/alerts.yml"
DST = ROOT / "deployment/kubernetes/base/prometheus-rules.yaml"
HEADER = "# СГЕНЕРИРОВАНО scripts/monitoring/gen_prometheus_rule.py из monitoring/prometheus/alerts.yml — не редактировать\n"


def render() -> str:
    rules = yaml.safe_load(SRC.read_text(encoding="utf-8"))
    doc = {
        "apiVersion": "monitoring.coreos.com/v1",
        "kind": "PrometheusRule",
        "metadata": {"name": "credit-scoring-alerts", "labels": {"release": "kube-prometheus-stack"}},
        "spec": rules,
    }
    return HEADER + yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=140)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    content = render()
    if args.check:
        if not DST.exists() or DST.read_text(encoding="utf-8") != content:
            sys.exit(f"{DST} устарел: запустите python {Path(__file__).relative_to(ROOT)}")
        print("PrometheusRule в актуальном состоянии")
        return
    DST.write_text(content, encoding="utf-8", newline="\n")
    print(f"записан {DST.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
