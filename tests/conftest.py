# -*- coding: utf-8 -*-
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"


@pytest.fixture()
def app_env(tmp_path, monkeypatch):
    monkeypatch.setenv("MALFRAME_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LAB_FRONTEND", str(ROOT / "frontend"))
    monkeypatch.syspath_prepend(str(BACKEND))
    # 每个用例独立数据库 + 全新模块图，避免类身份/连接串串台
    for m in list(sys.modules):
        if m in ("db", "auth", "seed", "http_core", "session_util", "policy") or m.startswith("services"):
            monkeypatch.delitem(sys.modules, m, raising=False)
    import seed  # noqa: E402
    import db  # noqa: E402
    seed.seed_data()
    yield {"db": db, "seed": seed}
