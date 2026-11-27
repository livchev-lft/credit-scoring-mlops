"""Единый источник правды о признаках (используется обучением, API и мониторингом)."""

from typing import Dict, List

FEATURE_ORDER: List[str] = [
    "LIMIT_BAL", "SEX", "EDUCATION", "MARRIAGE", "AGE",
    "PAY_0", "PAY_2", "PAY_3", "PAY_4", "PAY_5", "PAY_6",
    "BILL_AMT1", "BILL_AMT2", "BILL_AMT3", "BILL_AMT4", "BILL_AMT5", "BILL_AMT6",
    "PAY_AMT1", "PAY_AMT2", "PAY_AMT3", "PAY_AMT4", "PAY_AMT5", "PAY_AMT6",
]
N_FEATURES = len(FEATURE_ORDER)

# Денежные признаки с тяжёлыми хвостами: к ним в модели применяется signed log1p.
MONEY_FEATURES: List[str] = (
    ["LIMIT_BAL"]
    + [f"BILL_AMT{i}" for i in range(1, 7)]
    + [f"PAY_AMT{i}" for i in range(1, 7)]
)
MONEY_MASK: List[bool] = [f in MONEY_FEATURES for f in FEATURE_ORDER]

CATEGORICAL_FEATURES: List[str] = ["SEX", "EDUCATION", "MARRIAGE"] + [
    "PAY_0", "PAY_2", "PAY_3", "PAY_4", "PAY_5", "PAY_6"
]
NUMERIC_FEATURES: List[str] = [f for f in FEATURE_ORDER if f not in CATEGORICAL_FEATURES]

TARGET_COLUMN = "default.payment.next.month"
ID_COLUMN = "ID"

# Допустимые диапазоны — для валидации входа API (защита от мусора, а не бизнес-правила).
FEATURE_RANGES: Dict[str, tuple] = {
    "LIMIT_BAL": (0, 10_000_000),
    "SEX": (1, 2),
    "EDUCATION": (0, 6),
    "MARRIAGE": (0, 3),
    "AGE": (18, 100),
    **{p: (-2, 9) for p in ["PAY_0", "PAY_2", "PAY_3", "PAY_4", "PAY_5", "PAY_6"]},
    **{f"BILL_AMT{i}": (-1_000_000, 10_000_000) for i in range(1, 7)},
    **{f"PAY_AMT{i}": (0, 10_000_000) for i in range(1, 7)},
}


def validate_features(data: Dict) -> List[float]:
    """Проверяет словарь признаков и возвращает вектор в порядке FEATURE_ORDER."""
    missing = [f for f in FEATURE_ORDER if f not in data]
    if missing:
        raise ValueError(f"Отсутствуют признаки: {missing}")
    vector: List[float] = []
    for name in FEATURE_ORDER:
        try:
            value = float(data[name])
        except (TypeError, ValueError):
            raise ValueError(f"Признак '{name}' должен быть числом, получено: {data[name]!r}") from None
        lo, hi = FEATURE_RANGES[name]
        if not lo <= value <= hi:
            raise ValueError(f"Признак '{name}'={value} вне допустимого диапазона [{lo}, {hi}]")
        vector.append(value)
    return vector
