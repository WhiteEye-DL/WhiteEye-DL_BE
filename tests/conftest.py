from pathlib import Path

import pytest

from whiteeye_be.build import build
from whiteeye_be.config import Settings
from whiteeye_be.contracts import load_serving
from whiteeye_be.fake_data import make_fake

DAYS = ["2022-09-08", "2022-09-09", "2022-09-10"]
RULES_PER_DAY = {"2022-09-09": 12, "2022-09-10": 25}
K = 20


@pytest.fixture(scope="session")
def fake_inputs():
    return make_fake(seed=7, days=DAYS, n_background=3000, rule_alerts_per_day=RULES_PER_DAY)


@pytest.fixture(scope="session")
def settings_k20(tmp_path_factory) -> Settings:
    out = tmp_path_factory.mktemp("serve")
    return Settings(k=K, data_dir=out, db_path=out / "reviews.sqlite")


@pytest.fixture(scope="session")
def serve_dir(fake_inputs, settings_k20) -> Path:
    out = settings_k20.data_dir
    build(fake_inputs.raw, fake_inputs.scores, fake_inputs.rule_hits, settings_k20, out,
          model_cards=[fake_inputs.model_card])
    return out


@pytest.fixture(scope="session")
def served(serve_dir):
    return load_serving(serve_dir)
