"""A/B-роутинг champion/challenger.

Назначение группы детерминированное: hash(client_id) — один клиент всегда видит одну и ту же
модель (sticky), что важно для корректной оценки A/B и для объяснимости решений банка.
Без client_id назначение случайное.
"""

import hashlib
import random


def assign_variant(client_id: str | None, weight: float) -> str:
    if weight <= 0:
        return "champion"
    if weight >= 1:
        return "challenger"
    if client_id:
        bucket = int(hashlib.md5(client_id.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    else:
        bucket = random.random()
    return "challenger" if bucket < weight else "champion"
