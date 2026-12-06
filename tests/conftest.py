"""pytest 共享夹具：临时数据库 + 测试配置 + 种子数据。"""

from __future__ import annotations

import copy
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 防止导入 app.main 时的模块级 create_app() 污染项目 data/music_rec.db
os.environ.setdefault(
    "NCM_DB_PATH",
    str(Path(tempfile.gettempdir()) / "ncm_recommender_pytest_import.db"),
)

import pytest  # noqa: E402

from app.config import load_config  # noqa: E402
from app.db import Database, reset_db_cache  # noqa: E402
from app.mock_data import seed_mock_data  # noqa: E402


@pytest.fixture(scope="session")
def base_config():
    cfg = copy.deepcopy(load_config())
    cfg.setdefault("data_source", {})["mode"] = "mock"
    cfg.setdefault("recommend", {})["explore_rate"] = 0.2
    return cfg


@pytest.fixture()
def config(base_config):
    return copy.deepcopy(base_config)


@pytest.fixture()
def db(tmp_path):
    reset_db_cache()
    database = Database(tmp_path / "test.db")
    yield database
    reset_db_cache()


@pytest.fixture()
def seeded_db(db):
    seed_mock_data(db, reset=True)
    return db
