import os as _os

# 正式站冒煙測試只在指定 HIKING_PROD_URL 時才收集：它用 Playwright 的同步 API，
# 混在一般測試裡會讓之後的 asyncio 測試出現「event loop 已在執行」的錯誤。
collect_ignore = [] if _os.environ.get("HIKING_PROD_URL") else ["test_production_smoke.py"]
