"""正式站冒煙測試（Playwright）：只讀不寫，確認部署後每個分頁、主要功能、資安標頭都正常。

只有設定環境變數 HIKING_PROD_URL 才會跑，例如：
  $env:HIKING_PROD_URL = "https://hiking-web.onrender.com"; .venv\\Scripts\\python.exe -m pytest tests\\test_production_smoke.py
截圖存到 HIKING_SHOT_DIR（預設 docs/測試報告/screens）。
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

PROD = os.environ.get("HIKING_PROD_URL", "").rstrip("/")
SHOTS = Path(os.environ.get("HIKING_SHOT_DIR", Path(__file__).resolve().parents[1] / "docs" / "測試報告" / "screens"))
pytestmark = pytest.mark.skipif(not PROD, reason="設定 HIKING_PROD_URL 才測正式站")
TIMINGS: dict[str, float] = {}


def _shot(page: Page, name: str) -> None:
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / f"{name}.png"), full_page=False)


@pytest.fixture
def errors(page: Page):
    """收集瀏覽器主控台錯誤與 CSP 違規。"""
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    return errs


def _open(page: Page, tab: str | None = None) -> None:
    t0 = time.perf_counter()
    page.goto(PROD, wait_until="domcontentloaded", timeout=120_000)   # 免費方案休眠時第一次要等喚醒
    expect(page.locator("#tabCabins")).to_be_visible(timeout=120_000)
    TIMINGS.setdefault("首頁載入（秒）", round(time.perf_counter() - t0, 1))
    if tab:
        page.get_by_role("tab", name=tab).click()


def test_security_headers():
    r = httpx.get(PROD + "/", timeout=120, follow_redirects=True)
    h = r.headers
    assert r.status_code == 200
    assert "script-src" in h["content-security-policy"] and "'unsafe-eval'" not in h["content-security-policy"]
    assert "frame-src 'none'" in h["content-security-policy"]
    assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
    assert h["strict-transport-security"].startswith("max-age=")
    hz = httpx.get(PROD + "/healthz", timeout=60)
    assert hz.status_code == 200
    # 公開版沒有共用的缺額通知 API
    assert httpx.get(PROD + "/api/watches", timeout=60).status_code == 404
    # GPX 路徑穿越被擋
    assert httpx.get(PROD + "/tracks/..%2Fpoi.json", timeout=60).status_code == 404


def test_static_api_sizes_and_gzip():
    for path in ("/api/extras", "/api/poi", "/api/planner", "/api/names"):
        t0 = time.perf_counter()
        r = httpx.get(PROD + path + "?v=smoke", headers={"Accept-Encoding": "gzip"}, timeout=120)
        TIMINGS[f"{path}（秒）"] = round(time.perf_counter() - t0, 2)
        assert r.status_code == 200 and r.headers.get("content-encoding") == "gzip", path
        assert r.headers["cache-control"] == "public, max-age=86400"
        json.loads(r.content)


def test_cabins_month_week_day(page: Page, errors):
    _open(page)
    expect(page.locator("#status")).to_contain_text(re.compile("資料時間|讀取|更新"), timeout=120_000)
    page.locator("#modeSeg button[data-mode=month]").click()
    expect(page.locator("#grid tbody tr").first).to_be_visible(timeout=120_000)
    _shot(page, "01_山屋名額_整月")
    page.locator("#modeSeg button[data-mode=week]").click()
    expect(page.locator("#grid thead th")).to_have_count(8)
    _shot(page, "02_山屋名額_一週")
    assert not [e for e in errors if "Content Security Policy" in e]


def test_baiyue_sheet(page: Page, errors):
    _open(page, "百岳路線")
    expect(page.locator("button.peak").first).to_be_visible(timeout=120_000)
    page.locator("button.peak[data-peak='雪山']").click()
    sheet = page.locator("#peakSheet")
    expect(sheet).to_contain_text("從登山口")
    expect(sheet.get_by_role("link", name=re.compile("單攻 GPX"))).to_be_visible()
    _shot(page, "03_百岳_雪山面板")
    assert not errors, errors


def test_trails_tabs(page: Page, errors):
    _open(page, "郊山步道")
    for kind, shot in (("small", "04_小百岳"), ("forest", "05_林業署步道"), ("osm", "06_更多步道"), ("hot", "07_野溪溫泉")):
        page.locator(f"#trKindSeg button[data-kind={kind}]").click()
        expect(page.locator("#trList tbody tr, #trList button.peak").first).to_be_visible(timeout=60_000)
        _shot(page, shot)
    assert not errors, errors


def test_food_map_loads(page: Page, errors):
    _open(page, "郊山步道")
    page.locator("#trKindSeg button[data-kind=small]").click()
    page.locator("#trSearch").fill("七星山")
    page.locator("#trList button.nm, #trList button.peak").first.click()
    page.locator("#peakSheet button[data-food]").first.click()
    expect(page.locator("#foodMap canvas")).to_be_visible(timeout=60_000)   # MapLibre（SRI）＋ OpenFreeMap 圖磚
    page.wait_for_timeout(6000)   # 圖磚由背景 worker 載入，等底圖畫完再截圖
    _shot(page, "08_下山順路美食地圖")
    assert not [e for e in errors if "Content Security Policy" in e or "integrity" in e.lower()], errors


def test_planner(page: Page, errors):
    _open(page, "行程規劃")
    grp = page.locator("#plGroup option", has_text="玉山群峰").first.get_attribute("value")
    page.locator("#plGroup").select_option(grp)
    page.locator("#plTpl").select_option("玉山北峰")
    expect(page.locator("#plStats")).to_contain_text("天")
    expect(page.locator("#plMap canvas")).to_be_visible(timeout=60_000)
    page.wait_for_timeout(6000)
    page.locator("#plMap").scroll_into_view_if_needed()
    _shot(page, "09_行程規劃")
    assert not errors, errors


def test_gpx_timing_and_mine(page: Page, errors):
    _open(page, "GPX 估時")
    expect(page.locator("#gpxDrop")).to_be_visible()
    _shot(page, "10_GPX估時")
    page.get_by_role("tab", name="我的百岳").click()
    expect(page.locator("#mineList .mrow").first).to_be_visible(timeout=60_000)
    page.locator("#mineTabs button[data-mtab=small]").click()
    expect(page.locator("#mineList .mrow")).to_have_count(100)
    _shot(page, "11_我的小百岳")
    assert not errors, errors


def test_english_and_sources(page: Page, errors):
    _open(page, "百岳路線")
    page.locator("#langBtn").click()
    expect(page.locator("#byList")).to_contain_text("Yushan", timeout=60_000)
    page.locator("#sources summary").click()
    expect(page.locator("#sources")).to_contain_text("OpenStreetMap")
    _shot(page, "12_英文介面")
    assert not errors, errors


def test_phone_layout(browser):
    ctx = browser.new_context(viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True)
    page = ctx.new_page()
    page.goto(PROD, wait_until="domcontentloaded", timeout=120_000)
    expect(page.locator("html")).to_have_attribute("data-device", "phone")
    for tab, shot in (("山屋名額", "13_手機_山屋名額"), ("郊山步道", "14_手機_郊山步道"), ("行程規劃", "15_手機_行程規劃")):
        page.get_by_role("tab", name=tab).click()
        page.wait_for_timeout(2500)
        assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0, tab
        _shot(page, shot)
    ctx.close()


def test_write_timings():
    """把量到的時間存檔，給測試報告用。"""
    SHOTS.mkdir(parents=True, exist_ok=True)
    (SHOTS.parent / "timings.json").write_text(json.dumps(TIMINGS, ensure_ascii=False, indent=1), encoding="utf-8")
