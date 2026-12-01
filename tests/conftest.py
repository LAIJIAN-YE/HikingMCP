import os as _os

# 正式站冒煙測試只在指定 HIKING_PROD_URL 時才收集：它用 Playwright 的同步 API，
# 混在一般測試裡會讓之後的 asyncio 測試出現「event loop 已在執行」的錯誤。
collect_ignore = [] if _os.environ.get("HIKING_PROD_URL") else ["test_production_smoke.py"]

import pytest as _pytest


@_pytest.fixture(autouse=True)
def _no_local_google_keys(monkeypatch):
    """本機 .env 裡的 Google 金鑰不影響測試（也不會真的連 Google）；需要金鑰的測試自己再設定。"""
    from hiking_mcp import google_food
    monkeypatch.setattr(google_food, "api_key", lambda: "")
    monkeypatch.setattr(google_food, "browser_key", lambda: "")
