"""Подготовка данных: raw CSV -> train / val / test / current (симуляция продового потока).

Стадия `prepare` в dvc.yaml. Результат версионируется DVC и попадает в Docker-образ
через DVC-стадию сборки.

`current.csv` — «текущие» данные для мониторинга дрифта: отложенная выборка, к которой
опционально применяется искусственный сдвиг (--drift), чтобы продемонстрировать срабатывание
детектора и триггера переобучения.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.model_selection import train_test_split

from credit_scoring.schema import FEATURE_ORDER, ID_COLUMN, TARGET_COLUMN

RANDOM_STATE = 42


def load_raw(path: str | Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    if ID_COLUMN in df.columns:
        df = df.drop(columns=[ID_COLUMN])
    df = df[FEATURE_ORDER + [TARGET_COLUMN]].copy()
    # Чистка известных аномалий UCI: недокументированные коды образования/брака -> «прочее».
    df.loc[~df["EDUCATION"].isin([1, 2, 3, 4]), "EDUCATION"] = 4
    df.loc[~df["MARRIAGE"].isin([1, 2, 3]), "MARRIAGE"] = 3
    return df


def apply_synthetic_drift(df: pd.DataFrame, strength: float, seed: int = RANDOM_STATE) -> pd.DataFrame:
    """Имитирует экономический сдвиг: рост задолженности, просрочек и падение лимитов."""
    rng = np.random.default_rng(seed)
    out = df.copy()
    bill_cols = [f"BILL_AMT{i}" for i in range(1, 7)]
    pay_cols = ["PAY_0", "PAY_2", "PAY_3", "PAY_4", "PAY_5", "PAY_6"]
    out[bill_cols] = out[bill_cols] * (1 + strength)
    out["LIMIT_BAL"] = out["LIMIT_BAL"] * (1 - 0.5 * strength)
    mask = rng.random(len(out)) < strength * 0.5
    out.loc[mask, pay_cols] = np.clip(out.loc[mask, pay_cols] + 1, -2, 9)
    out["AGE"] = np.clip(out["AGE"] - rng.integers(0, int(10 * strength) + 1, len(out)), 18, 100)
    return out


def split(df: pd.DataFrame, current_frac: float = 0.15):
    """train 60% / val 12.75% / test 12.75% / current 15% (стратифицировано по таргету)."""
    rest, current = train_test_split(
        df, test_size=current_frac, stratify=df[TARGET_COLUMN], random_state=RANDOM_STATE
    )
    train, holdout = train_test_split(
        rest, test_size=0.3, stratify=rest[TARGET_COLUMN], random_state=RANDOM_STATE
    )
    val, test = train_test_split(
        holdout, test_size=0.5, stratify=holdout[TARGET_COLUMN], random_state=RANDOM_STATE
    )
    return train, val, test, current


def main() -> None:
    parser = argparse.ArgumentParser(description="Подготовка данных")
    parser.add_argument("--raw", default="data/raw/UCI_Credit_Card.csv")
    parser.add_argument("--out", default="data/processed")
    parser.add_argument("--drift", type=float, default=0.0,
                        help="сила синтетического дрифта для current.csv (0 = без дрифта)")
    args = parser.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    df = load_raw(args.raw)
    train, val, test, current = split(df)
    if args.drift > 0:
        current = apply_synthetic_drift(current, args.drift)

    for name, part in {"train": train, "val": val, "test": test, "current": current}.items():
        part.to_csv(out / f"{name}.csv", index=False)

    stats = {
        name: {"rows": len(part), "default_rate": round(float(part[TARGET_COLUMN].mean()), 4)}
        for name, part in {"train": train, "val": val, "test": test, "current": current}.items()
    }
    (out / "stats.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
