import numpy as np
import pytest

from credit_scoring.schema import FEATURE_ORDER, validate_features

torch = pytest.importorskip("torch")


def test_fused_equals_original():
    from credit_scoring.model import CreditScoringNet, fuse_for_inference

    torch.manual_seed(0)
    model = CreditScoringNet(hidden=[16, 8])
    x = np.abs(np.random.default_rng(0).normal(size=(64, len(FEATURE_ORDER)))).astype(np.float32) * 100
    model.preprocess.fit(x)
    # «обучаем» BN-статистики, чтобы фьюзинг проверялся на нетривиальных значениях
    model.train()
    with torch.no_grad():
        for _ in range(5):
            model(torch.from_numpy(x))
    model.eval()
    fused = fuse_for_inference(model)
    with torch.no_grad():
        a = model(torch.from_numpy(x)).numpy()
        b = fused(torch.from_numpy(x)).numpy()
    assert np.abs(a - b).max() < 1e-5


def test_structured_prune_shapes():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "model"))
    from prune import structured_prune

    from credit_scoring.model import CreditScoringNet

    model = CreditScoringNet(hidden=[32, 16, 8]).eval()
    pruned = structured_prune(model, 0.5)
    assert pruned.hidden == [16, 8, 4]
    out = pruned(torch.zeros(3, len(FEATURE_ORDER)))
    assert out.shape == (3,)


def test_validate_features_errors():
    with pytest.raises(ValueError):
        validate_features({})
    good = {f: 1 for f in FEATURE_ORDER}
    good["AGE"] = 30
    assert len(validate_features(good)) == len(FEATURE_ORDER)
