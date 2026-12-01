"""山屋名額網頁的 Playwright 端對端測試。

- 一般測試：攔截 /api/*，回傳固定假資料，並把瀏覽器時間固定在 2026-11-27（預設顯示 2026 年 12 月）。
- 線上測試：設定環境變數 HIKING_LIVE=1 才會跑，會真的查詢一站式服務網。

執行：.venv\\Scripts\\python.exe -m pytest tests\\test_web_e2e.py
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import socket
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import uvicorn
from playwright.sync_api import Page, Route, expect

from dataclasses import asdict

from hiking_mcp.schedule import RULES
from hiking_mcp.web import app

FIXED_NOW = dt.datetime(2026, 11, 27, 10, 0, 0)

CABINS = {
    "玉山": [
        {"name": "排雲山莊", "weekday_capacity": ["136", "0"], "holiday_capacity": ["136", "0"], "note": ""},
        {"name": "圓峰山屋/營地", "weekday_capacity": ["15", "9"], "holiday_capacity": ["15", "9"], "note": ""},
        {"name": "荖濃溪營地", "weekday_capacity": ["0", "24"], "holiday_capacity": ["0", "24"], "note": ""},
        {"name": "<b>測試</b>山屋", "weekday_capacity": ["10", "0"], "holiday_capacity": ["10", "0"], "note": ""},
    ],
    "林業署": [
        {"name": "嘉明湖山屋/營地", "weekday_capacity": [], "holiday_capacity": []},
    ],
}


def day(date, beds, tents, status=None, **extra):
    return {
        "date": date,
        "status": status or ("有餘額" if (beds or 0) + (tents or 0) > 0 else "額滿"),
        "beds": beds,
        "tents": tents,
        "queued": extra.get("queued", 0),
        "reviewing": extra.get("reviewing", 0),
        "approved": extra.get("approved", 0),
        "foreign": "",
        "url": f"https://hike.taiwan.gov.tw/bed_6main.aspx?sdate={date}",
    }


CALENDARS = {
    "排雲山莊": [
        day("2026-12-02", 6, 0, queued=3, reviewing=35, approved=92),
        day("2026-12-03", 0, 0, queued=10, reviewing=22, approved=114),
        day("2026-12-27", 136, 0, queued=128),
    ],
    "圓峰山屋/營地": [day("2026-12-02", 0, 5), day("2026-12-03", 2, 0)],
    "荖濃溪營地": [day("2026-12-02", 0, 0)],  # 這個月全滿
    "嘉明湖山屋/營地": [
        {"date": "2026-12-02", "status": "有餘額", "beds": 39, "tents": 6, "queued": None, "reviewing": None,
         "approved": None, "applied_beds": 31, "applied_tents": 0, "url": "https://hike.taiwan.gov.tw/bed_0.aspx"},
    ],
}


def peak(rank, name, area, coverage="已對到路線", routes=(), cabins=(), permits=(), no_permit=False, note="", abc="A"):
    return {
        "rank": rank, "name": name, "height_m": "3000", "district": "南投縣", "range": "", "area": area,
        "national_park": "玉山", "grade": "3", "routes": list(routes), "required_permits": list(permits),
        "cabins": list(cabins), "note": note, "no_permit": no_permit, "coverage": coverage, "abc": abc, "abc_note": "",
    }


def rt(rid, name, agency="玉管處", can_apply="可申請", today="本日開放"):
    return {"route_id": rid, "agency": agency, "name": name, "can_apply": can_apply, "today_status": today,
            "required_permits": ["入園許可證（國家公園）"], "apply_url": f"https://hike.taiwan.gov.tw/apply_1.aspx?search={rid}"}


BAIYUE = [
    peak(1, "玉山", "玉山群峰", routes=[rt("4", "玉山線單日往返"), rt("2", "2~5天(塔塔加 - 玉山線 - 塔塔加)")],
         cabins=[{"park": "玉山", "name": "排雲山莊"}], permits=["入園許可證（國家公園）", "入山許可證（警政署）"]),
    peak(6, "秀姑巒山", "南二段", routes=[rt(str(i), f"路線{i}") for i in range(10, 18)],
         cabins=[{"park": "林業署", "name": "嘉明湖山屋/營地"}], permits=["入園許可證（國家公園）"], abc="B"),
    peak(37, "合歡山", "合歡群峰", coverage="不需申請", no_permit=True, note="通常不必申請入園證"),
    peak(44, "白姑大山", "白姑山群", coverage="未找到"),
]


# ------------------------------------------------------------------ fixtures


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def server_url():
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


PROGRESS = {"climbed": {}}
WATCHES: dict = {}


@pytest.fixture
def api_calls():
    PROGRESS["climbed"] = {}
    WATCHES.clear()
    WATCHES.update({"watches": [], "events": [], "interval_minutes": 15, "next_check": "10:15"})
    return []


def install_mocks(page: Page, api_calls: list) -> None:
    """攔截 API 與外部字型，並把瀏覽器時間固定在 FIXED_NOW。"""

    def handle_api(route: Route):
        url = urlparse(route.request.url)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        api_calls.append((url.path, q))
        if url.path == "/api/baiyue":
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"queried_at": "2026-11-27 10:00", "peaks": BAIYUE}, ensure_ascii=False))
            return
        if url.path.startswith("/api/watches"):
            m = route.request.method
            if m == "POST" and url.path == "/api/watches":
                body = json.loads(route.request.post_data)
                w = {"id": f"w{len(WATCHES['watches']) + 1}", "park": body["park"], "cabin": body["cabin"],
                     "dates": body["dates"], "active_dates": body["dates"], "need": body["need"], "kind": body["kind"],
                     "created_at": "2026-11-27 10:00", "last_check": "2026-11-27 10:00", "last_error": "",
                     "last_result": {d: {"remaining": 6, "queued": 3, "effective": 3, "ok": body["need"] <= 3} for d in body["dates"]},
                     "notified": {}}
                WATCHES["watches"].append(w)
                new = []
                if body["need"] <= 3:
                    new = [{"id": f"e{len(WATCHES['events']) + 1}", "at": "2026-11-27 10:00", "watch_id": w["id"],
                            "park": w["park"], "cabin": w["cabin"], "date": body["dates"][0], "remaining": 6, "queued": 3,
                            "effective": 3, "need": body["need"], "url": "https://hike.taiwan.gov.tw/bed_6main.aspx"}]
                    WATCHES["events"] = new + WATCHES["events"]
                payload = {**WATCHES, "new_events": new, "created": w["id"]}
            elif m == "DELETE":
                wid = url.path.rsplit("/", 1)[1]
                WATCHES["watches"] = [w for w in WATCHES["watches"] if w["id"] != wid]
                payload = {**WATCHES, "new_events": []}
            else:
                payload = {**WATCHES, "new_events": []}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(payload, ensure_ascii=False))
            return
        if url.path == "/api/users":
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"code": "K7QM-3XRP-9TWD"}))
            return
        if url.path == "/api/progress":
            code = route.request.headers.get("x-hike-code", "")
            api_calls.append(("code", code))
            if code not in ("K7QM-3XRP-9TWD", "ABCD-EFGH-JKMN"):
                route.fulfill(status=404, content_type="application/json",
                              body=json.dumps({"error": "找不到這組代碼，請確認有沒有打錯"}, ensure_ascii=False))
                return
            if code == "ABCD-EFGH-JKMN" and route.request.method == "GET":
                PROGRESS["climbed"] = {"玉山": {"date": "2024-05-01"}}
            if route.request.method == "PUT":
                sent = json.loads(route.request.post_data)
                if "climbed" in sent:
                    PROGRESS["climbed"] = sent["climbed"]
                if "small" in sent:
                    PROGRESS["small"] = sent["small"]
            n = len(PROGRESS["climbed"])
            body = {"climbed": PROGRESS["climbed"], "small": PROGRESS.get("small", {}), "summary": {
                "done": n, "total": 100, "percent": float(n), "highest": "玉山" if "玉山" in PROGRESS["climbed"] else "",
                "areas": [{"area": "玉山群峰", "done": int("玉山" in PROGRESS["climbed"]), "total": 9}],
                "suggestions": [{"name": "玉山北峰", "rank": 5, "area": "玉山群峰", "grade": "3", "height_m": "3854.9",
                                 "reasons": ["玉山群峰已完成 1/9 座，順路補齊"], "cabins": [{"park": "玉山", "name": "排雲山莊"}],
                                 "routes": [], "no_permit": False}],
            }}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))
            return
        if url.path == "/api/cabins":
            rule = RULES.get(q["park"])
            body = {"park": q["park"], "cabins": CABINS.get(q["park"], []),
                    "rule": asdict(rule) if rule else None, "cabin_rules": {}}
        elif url.path == "/api/calendar":
            if q["cabin"] == "<b>測試</b>山屋":
                route.fulfill(status=502, content_type="application/json",
                              body=json.dumps({"error": "連線一站式服務網失敗"}, ensure_ascii=False))
                return
            days = CALENDARS.get(q["cabin"], []) if q["month"] == "12" else []
            body = {"park": q["park"], "cabin": q["cabin"], "month": f"{q['year']}-{q['month']}",
                    "queried_at": "2026-11-27 10:00", "days": days}
        else:
            route.continue_()
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/**", handle_api)
    page.route(re.compile(r"https://fonts\.(googleapis|gstatic)\.com/.*"), lambda r: r.abort())
    page.clock.set_fixed_time(FIXED_NOW)  # 每個測試都是全新的 browser context，localStorage 本來就是空的


@pytest.fixture
def mocked(page: Page, server_url: str, api_calls: list):
    """桌機尺寸：安裝假資料後開啟頁面。"""
    install_mocks(page, api_calls)
    page.goto(server_url)
    expect(page.locator("#status")).to_contain_text("資料時間")
    return page


def cell(page: Page, cabin: str, date: str):
    return page.locator(f'button.cell[data-cabin="{cabin}"][data-date="{date}"]')


def row(page: Page, cabin_text: str):
    return page.locator("#grid tbody tr").filter(has=page.locator("th.cabin", has_text=cabin_text))


# ------------------------------------------------------------------ 測試


def test_default_park_and_month(mocked: Page):
    page = mocked
    expect(page).to_have_title("山屋名額｜台灣登山資訊")
    expect(page.locator('.park[data-park="玉山"]')).to_have_attribute("aria-pressed", "true")
    # 11/27 已過 20 日，預設顯示下個月
    expect(page.locator("#monthLabel")).to_have_text("2026 年 12 月")
    expect(page.locator("#grid thead th")).to_have_count(1 + 31)


def test_cells_show_remaining_and_levels(mocked: Page):
    page = mocked
    c = cell(page, "%E6%8E%92%E9%9B%B2%E5%B1%B1%E8%8E%8A", "2026-12-02")  # 排雲山莊
    expect(c).to_have_text("6")
    expect(c).to_have_class(re.compile(r"\bfew\b"))
    full = cell(page, "%E6%8E%92%E9%9B%B2%E5%B1%B1%E8%8E%8A", "2026-12-03")
    expect(full).to_have_text("滿")
    expect(full).to_have_class(re.compile(r"\bfull\b"))
    plenty = cell(page, "%E6%8E%92%E9%9B%B2%E5%B1%B1%E8%8E%8A", "2026-12-27")
    expect(plenty).to_have_class(re.compile(r"\bplenty\b"))
    # 沒資料的日期顯示「—」且不能點
    na = row(page, "排雲山莊").locator("button.cell.na").first
    expect(na).to_have_text("—")
    expect(na).to_be_disabled()


def test_metric_toggle(mocked: Page):
    page = mocked
    yuanfeng = row(page, "圓峰山屋/營地")
    expect(yuanfeng.locator("button.cell:not(.na)").first).to_have_text("5")  # 床 0 + 營 5
    page.get_by_role("button", name="床位", exact=True).click()
    expect(page.get_by_role("button", name="床位", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(yuanfeng.locator("button.cell:not(.na)").first).to_have_text("滿")  # 12/2 床位 0
    page.get_by_role("button", name="營位", exact=True).click()
    # 荖濃溪營地只有營位；改看營位後仍是「滿」
    expect(row(page, "荖濃溪營地").locator("button.cell:not(.na)").first).to_have_text("滿")


def test_only_open_filter_hides_full_rows(mocked: Page):
    page = mocked
    expect(row(page, "荖濃溪營地")).to_be_visible()
    page.get_by_label("只看這個月還有缺額的").check()
    expect(row(page, "荖濃溪營地")).to_be_hidden()
    expect(row(page, "排雲山莊")).to_be_visible()


def test_cell_detail_panel(mocked: Page):
    page = mocked
    cell(page, "%E6%8E%92%E9%9B%B2%E5%B1%B1%E8%8E%8A", "2026-12-02").click()
    detail = page.locator("#detail")
    expect(detail).to_be_visible()
    expect(detail.locator("h2")).to_contain_text("排雲山莊")
    expect(detail.locator("h2")).to_contain_text("12 月 2 日（三）")
    expect(detail).to_contain_text("排隊／候補")
    expect(detail.locator("dd")).to_contain_text(["6", "0", "3", "35", "92"])
    expect(detail.get_by_role("link", name="到官網看這天的明細")).to_have_attribute(
        "href", "https://hike.taiwan.gov.tw/bed_6main.aspx?sdate=2026-12-02"
    )
    page.keyboard.press("Escape")
    expect(detail).to_be_hidden()


def test_info_panel_links_follow_park(mocked: Page):
    page = mocked
    btn = page.get_by_role("button", name="申請須知與費用")
    info = page.locator("#info")
    expect(info).to_be_hidden()
    btn.click()
    expect(btn).to_have_attribute("aria-expanded", "true")
    expect(info).to_be_visible()
    expect(info.locator("h2")).to_have_text("玉山國家公園：申請須知與費用")
    expect(info).to_contain_text("480")
    expect(info.get_by_role("link", name="申辦規定與須知（含費用）")).to_have_attribute(
        "href", "https://hike.taiwan.gov.tw/notice_a2.aspx"
    )
    page.locator('.park[data-park="林業署"]').click()
    expect(info.locator("h2")).to_contain_text("林業及自然保育署")
    expect(info.get_by_role("link", name="嘉明湖／向陽收費基準")).to_have_attribute(
        "href", "https://hike.taiwan.gov.tw/notice_b6.aspx"
    )
    for link in info.get_by_role("link").all():
        expect(link).to_have_attribute("target", "_blank")


def test_switch_park_loads_forestry(mocked: Page, api_calls: list):
    page = mocked
    page.locator('.park[data-park="林業署"]').click()
    expect(page.locator('.park[data-park="林業署"]')).to_have_attribute("aria-pressed", "true")
    expect(row(page, "嘉明湖山屋/營地")).to_be_visible()
    expect(row(page, "嘉明湖山屋/營地").locator("button.cell:not(.na)").first).to_have_text("45")
    row(page, "嘉明湖山屋/營地").locator("button.cell:not(.na)").first.click()
    expect(page.locator("#detail")).to_contain_text("床位申請數")
    assert ("/api/cabins", {"park": "林業署"}) in api_calls


def test_month_navigation_and_empty_month(mocked: Page, api_calls: list):
    page = mocked
    page.get_by_role("button", name="下個月").click()
    expect(page.locator("#monthLabel")).to_have_text("2027 年 1 月")
    expect(page.locator("#grid")).to_contain_text("這個月沒有可申請的日期")
    assert any(p == "/api/calendar" and q["year"] == "2027" and q["month"] == "1" for p, q in api_calls)
    page.get_by_role("button", name="上個月").click()
    page.get_by_role("button", name="上個月").click()
    expect(page.locator("#monthLabel")).to_have_text("2026 年 11 月")


def test_api_error_shown_and_names_escaped(mocked: Page):
    page = mocked
    bad = row(page, "測試")
    expect(bad).to_contain_text("讀取失敗")
    expect(bad.locator("th.cabin span")).to_have_attribute("title", "連線一站式服務網失敗")
    # 山屋名稱裡的 HTML 要原樣顯示，不能被當成標籤
    expect(bad.locator("th.cabin")).to_contain_text("<b>測試</b>山屋")
    expect(bad.locator("th.cabin b")).to_have_count(0)


def test_reload_shows_cached_data_before_api_answers(mocked: Page):
    """重新整理時，先從 localStorage 顯示上次的資料，不必等 API。"""
    page = mocked
    paiyun = "%E6%8E%92%E9%9B%B2%E5%B1%B1%E8%8E%8A"
    expect(cell(page, paiyun, "2026-12-02")).to_have_text("6")
    expect(page.locator("#status")).to_contain_text("資料時間")

    # 讓 API 永遠不回應，模擬官網很慢
    page.unroute("**/api/**")
    page.route("**/api/**", lambda route: None)
    page.reload()
    expect(cell(page, paiyun, "2026-12-02")).to_have_text("6", timeout=2000)
    expect(page.locator("#status")).to_contain_text("的資料，更新中")


def test_baiyue_view_lists_peaks(mocked: Page):
    page = mocked
    open_view(page, "baiyue")
    expect(page.get_by_role("tab", name="找山")).to_have_attribute("aria-selected", "true")
    expect(page.locator("#viewCabins")).to_be_hidden()
    expect(page.locator("#bySummary")).to_have_text("100 座中 2 座對到官方路線，1 座不需申請，1 座找不到；目前列出 4 座")
    peaks = page.locator("button.peak")
    expect(peaks).to_have_count(4)
    # 列表只放精簡資訊：證件簡稱與提示，不放路線連結
    yushan = peaks.filter(has_text="玉山")
    expect(yushan.locator(".badge")).to_have_text(["入園證", "入山證"])
    # 電腦版畫面寬：提示直接列出山屋名稱（手機版只給數量，見 test_phone_defaults_to_day_list）
    expect(yushan.locator(".hint")).to_have_text("2 條路線・排雲山莊")
    expect(page.locator("#byList a")).to_have_count(0)
    expect(peaks.filter(has_text="合歡山")).to_contain_text("通常不需申請")
    expect(peaks.filter(has_text="白姑大山")).to_contain_text("一站式找不到對應路線")
    # 點進去才看到詳細內容
    yushan.click()
    sheet = page.locator("#peakSheet")
    expect(sheet).to_be_visible()
    expect(sheet.locator("h2")).to_contain_text("玉山")
    expect(sheet.locator(".badge")).to_have_text(["入園許可證（國家公園）", "入山許可證（警政署）"])
    expect(sheet.get_by_role("link", name="玉山線單日往返")).to_have_attribute(
        "href", "https://hike.taiwan.gov.tw/apply_1.aspx?search=4")
    page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    # 路線超過 6 條時先收起來
    peaks.filter(has_text="秀姑巒山").click()
    expect(sheet.locator(".routelist a")).to_have_count(6)
    sheet.get_by_role("button", name="另外 2 條路線").click()
    expect(sheet.locator(".routelist a")).to_have_count(8)
    sheet.get_by_role("button", name="關閉明細").click()
    expect(sheet).to_be_hidden()


def test_baiyue_filters(mocked: Page):
    page = mocked
    open_view(page, "baiyue")
    view = page.locator("#viewBaiyue")
    view.get_by_placeholder("搜尋山名").fill("秀姑")
    expect(page.locator("button.peak")).to_have_count(1)
    view.get_by_placeholder("搜尋山名").fill("")
    view.get_by_label("只看需要申請的").check()
    expect(page.locator("button.peak").filter(has_text="合歡山")).to_have_count(0)
    page.locator("#byArea").select_option("南二段")
    expect(page.locator("button.peak")).to_have_count(1)
    page.locator("#byArea").select_option("")
    view.get_by_label("只看需要申請的").uncheck()


def test_baiyue_abc_badges_and_filter(mocked: Page):
    page = mocked
    open_view(page, "baiyue")
    xiugu = page.locator("button.peak").filter(has_text="秀姑巒山")
    expect(xiugu.locator(".abc")).to_have_text("B")
    expect(xiugu.locator(".abc")).to_have_attribute("title", "舊制難度 B 級")
    page.locator("#byAbc").select_option("B")
    expect(page.locator("button.peak")).to_have_count(1)
    page.locator("#byAbc").select_option("A")
    expect(page.locator("button.peak")).to_have_count(3)
    expect(page.locator("#abcLegend")).to_contain_text("C+：高級縱走，有垂降及攀岩地形")
    expect(page.locator("#abcLegend")).to_contain_text("2021 年改用 0～6 級")


def test_baiyue_cabin_chip_opens_vacancies(mocked: Page, api_calls: list):
    page = mocked
    open_view(page, "baiyue")
    page.locator("button.peak").filter(has_text="秀姑巒山").click()
    page.locator("#peakSheet").get_by_role("button", name="嘉明湖山屋/營地").click()
    expect(page.locator("#peakSheet")).to_be_hidden()
    expect(page.locator("#viewCabins")).to_be_visible()
    expect(page.locator('.park[data-park="林業署"]')).to_have_attribute("aria-pressed", "true")
    expect(page.locator("tr.focus th.cabin")).to_contain_text("嘉明湖山屋/營地")
    assert ("/api/cabins", {"park": "林業署"}) in api_calls


def test_language_toggle(mocked: Page):
    page = mocked
    page.get_by_role("button", name="Switch to English").click()
    expect(page.locator("html")).to_have_attribute("lang", "en")
    expect(page.get_by_role("tab", name="Cabin vacancies")).to_be_visible()
    expect(page.locator("#monthLabel")).to_have_text("December 2026")
    expect(page.locator('.park[data-park="雪霸"]')).to_contain_text("Shei-Pa")
    expect(page.get_by_role("button", name="Beds", exact=True)).to_be_visible()
    expect(page.locator("#grid thead th").nth(1)).to_contain_text("Tu")
    expect(page.locator("#status")).to_contain_text("Data as of")
    # 明細與須知也換成英文
    cell(page, "%E6%8E%92%E9%9B%B2%E5%B1%B1%E8%8E%8A", "2026-12-02").click()
    expect(page.locator("#detail")).to_contain_text("Waitlist")
    page.get_by_role("button", name="Rules and fees").click()
    expect(page.locator("#info h2")).to_have_text("Yushan National Park: rules and fees")
    # 百岳也是英文
    open_view(page, "baiyue")
    expect(page.locator("button.peak").first).to_contain_text("Park permit")
    page.locator("button.peak").first.click()
    expect(page.locator("#peakSheet")).to_contain_text("National park entry permit")
    page.keyboard.press("Escape")
    # 重新整理後記得語言；再切回中文
    page.reload()
    expect(page.locator("html")).to_have_attribute("lang", "en")
    page.get_by_role("button", name="切換成中文").click()
    expect(page.locator("html")).to_have_attribute("lang", "zh-Hant-TW")
    expect(page.get_by_role("tab", name="找山")).to_be_visible()


def test_my_peaks_tick_and_save(mocked: Page):
    page = mocked
    open_view(page, "mine")
    expect(page.locator("#mineDone")).to_have_text("0")
    expect(page.locator("#mineLine")).to_contain_text("還沒有記錄")
    expect(page.locator(".mrow")).to_have_count(4)

    yushan = page.locator('input[type=checkbox][data-peak="玉山"]')
    yushan.check()
    expect(page.locator("#mineStatus")).to_have_text("已儲存")
    assert PROGRESS["climbed"] == {"玉山": {"date": ""}}
    expect(page.locator("#mineDone")).to_have_text("1")
    expect(page.locator("#mineTicks i.on")).to_have_count(1)
    expect(page.locator("#mineLine")).to_contain_text("最高登到玉山")

    # 填登頂日期
    page.get_by_label("玉山 登頂日期").fill("2025-10-01")
    expect(page.locator("#mineStatus")).to_have_text("已儲存")
    assert PROGRESS["climbed"] == {"玉山": {"date": "2025-10-01"}}

    # 建議卡片與分區進度
    expect(page.locator(".sg h3").first).to_contain_text("玉山北峰")
    expect(page.locator(".ar").first).to_contain_text("1/9")

    # 只看還沒爬的
    page.get_by_label("只看還沒爬的").check()
    expect(page.locator(".mrow")).to_have_count(3)

    # 取消勾選
    page.get_by_label("只看還沒爬的").uncheck()
    yushan.uncheck()
    expect(page.locator("#mineStatus")).to_have_text("已儲存")
    assert PROGRESS["climbed"] == {}


def test_personal_code_created_shown_and_sent_in_header(mocked: Page, api_calls: list):
    page = mocked
    open_view(page, "mine")
    expect(page.locator("#codeValue")).to_have_text("K7QM-3XRP-9TWD")
    expect(page.locator("#codeMsg")).to_have_text("已為你建立新代碼，請記下來")
    assert ("code", "K7QM-3XRP-9TWD") in api_calls
    assert page.evaluate("localStorage.getItem('hike-code')") == "K7QM-3XRP-9TWD"
    # 重新整理後沿用同一組，不會再建立
    page.reload()
    expect(page.locator("#codeValue")).to_have_text("K7QM-3XRP-9TWD")
    expect(page.locator("#codeMsg")).to_have_text("")


def test_switch_to_another_code(mocked: Page):
    page = mocked
    open_view(page, "mine")
    expect(page.locator("#codeValue")).to_have_text("K7QM-3XRP-9TWD")
    # 打錯的代碼：保留原本的
    page.get_by_label("在這台裝置改用另一組代碼").fill("zzzz zzzz zzzz")
    page.get_by_role("button", name="切換").click()
    expect(page.locator("#codeMsg")).to_contain_text("找不到")
    expect(page.locator("#codeValue")).to_have_text("K7QM-3XRP-9TWD")
    # 正確的代碼（小寫、沒破折號也行）：換成那組的進度
    page.get_by_label("在這台裝置改用另一組代碼").fill("abcdefghjkmn")
    page.get_by_role("button", name="切換").click()
    expect(page.locator("#codeValue")).to_have_text("ABCD-EFGH-JKMN")
    expect(page.locator("#mineDone")).to_have_text("1")
    assert page.evaluate("localStorage.getItem('hike-code')") == "ABCD-EFGH-JKMN"


def test_my_peaks_suggestion_cabin_jumps_to_vacancies(mocked: Page):
    page = mocked
    open_view(page, "mine")
    page.locator(".sg").get_by_role("button", name="排雲山莊").click()
    expect(page.locator("#viewCabins")).to_be_visible()
    expect(page.locator("tr.focus th.cabin")).to_contain_text("排雲山莊")


def test_booking_rule_bar_and_key_dates(mocked: Page):
    page = mocked
    bar = page.locator("#ruleBar")
    expect(bar).to_contain_text("入園前 2 個月～前 5 天申請")
    expect(bar.get_by_role("link", name="規定原文")).to_have_attribute("href", "https://hike.taiwan.gov.tw/news_7_1.aspx?ID=1147")
    # 12/2 入住：10/2 開放、11/2 15:00 抽籤、11/27 截止；今天（固定 11/27）在抽籤之後、截止當天
    cell(page, "%E6%8E%92%E9%9B%B2%E5%B1%B1%E8%8E%8A", "2026-12-02").click()
    dates = page.locator("#dDates")
    expect(dates).to_contain_text("開放申請 10/2")
    expect(dates).to_contain_text("抽籤 11/2 15:00")
    expect(dates).to_contain_text("截止申請 11/27")
    expect(dates).to_contain_text("已抽籤，現在是候補／遞補階段")
    page.keyboard.press("Escape")
    # 林業署：60 天開放、30 天抽籤
    page.locator('.park[data-park="林業署"]').click()
    expect(bar).to_contain_text("入住前 60 天～前 5 天申請")
    row(page, "嘉明湖山屋/營地").locator("button.cell:not(.na)").first.click()
    expect(dates).to_contain_text("開放申請 10/3")
    expect(dates).to_contain_text("抽籤 11/2 15:00")
    # 英文
    page.get_by_role("button", name="Switch to English").click()
    expect(bar).to_contain_text("Apply 60 to 5 days before")


def test_vacancy_alert_from_cell_detail(mocked: Page):
    page = mocked
    cell(page, "%E6%8E%92%E9%9B%B2%E5%B1%B1%E8%8E%8A", "2026-12-02").click()
    page.get_by_label("人數").fill("2")
    page.get_by_role("button", name="有空位時通知我").click()
    expect(page.locator("#dWatchMsg")).to_have_text("已設定，有空位會通知你")
    w = WATCHES["watches"][0]
    assert (w["park"], w["cabin"], w["dates"], w["need"], w["kind"]) == ("玉山", "排雲山莊", ["2026-12-02"], 2, "any")
    # 新增時就有空位：網頁跳出提示，分頁上的數字變 1
    expect(page.locator("#toast")).to_contain_text("排雲山莊 12/02 有空位")
    expect(page.locator("#watchCount")).to_have_text("1")


def test_vacancy_alert_uses_selected_metric(mocked: Page):
    page = mocked
    page.get_by_role("button", name="床位", exact=True).click()
    cell(page, "%E6%8E%92%E9%9B%B2%E5%B1%B1%E8%8E%8A", "2026-12-02").click()
    page.get_by_label("人數").fill("5")
    page.get_by_role("button", name="有空位時通知我").click()
    expect(page.locator("#dWatchMsg")).to_have_text("已設定，有空位會通知你")
    assert WATCHES["watches"][0]["kind"] == "beds"
    expect(page.locator("#toast")).to_be_hidden()  # 要 5 位但只有 3 位，不通知


def test_vacancy_alert_tab_lists_and_deletes(mocked: Page):
    page = mocked
    cell(page, "%E6%8E%92%E9%9B%B2%E5%B1%B1%E8%8E%8A", "2026-12-02").click()
    page.get_by_role("button", name="有空位時通知我").click()
    expect(page.locator("#watchCount")).to_have_text("1")
    open_view(page, "watch")
    card = page.locator(".wcard")
    expect(card).to_have_count(1)
    expect(card).to_contain_text("排雲山莊")
    expect(card).to_contain_text("需要 2 個床位或營位")
    expect(card.locator(".wday.ok")).to_have_text("12/02 可用 3")
    expect(page.locator("#watchLog li")).to_have_count(1)
    expect(page.locator("#watchLog a")).to_have_attribute("href", "https://hike.taiwan.gov.tw/bed_6main.aspx")
    card.get_by_role("button", name="刪除").click()
    expect(page.locator(".wcard")).to_have_count(0)
    expect(page.locator("#watchList")).to_contain_text("還沒有缺額通知")
    expect(page.locator("#watchCount")).to_be_hidden()


def test_park_choice_is_remembered(mocked: Page, server_url: str):
    page = mocked
    page.locator('.park[data-park="雪霸"]').click()
    page.reload()
    expect(page.locator('.park[data-park="雪霸"]')).to_have_attribute("aria-pressed", "true")


@pytest.fixture
def phone(browser, server_url: str, api_calls: list):
    """手機尺寸的新頁面（375×812，觸控）。"""
    ctx = browser.new_context(viewport={"width": 375, "height": 812}, has_touch=True, is_mobile=True)
    page = ctx.new_page()
    page.on("dialog", lambda d: d.dismiss())
    yield page
    ctx.close()


def test_phone_defaults_to_day_list(phone: Page, server_url: str, api_calls: list):
    page = phone
    install_mocks(page, api_calls)
    page.goto(server_url)
    expect(page.locator("#status")).to_contain_text("資料時間")
    # 手機預設單日清單，月曆表格藏起來
    expect(page.locator("#modeSeg button[data-mode=day]")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#dayView")).to_be_visible()
    expect(page.locator("#gridWrap")).to_be_hidden()
    # 預設選到第一個有資料的日子（12/2），有缺額的排前面
    expect(page.locator("#dayStrip button[aria-selected=true]")).to_contain_text("2")
    cards = page.locator("button.daycard")
    expect(cards.first).to_contain_text("排雲山莊")
    expect(cards.first.locator(".num")).to_have_text("6")
    cards.first.click()
    expect(page.locator("#detail")).to_be_visible()
    page.keyboard.press("Escape")
    # 換一天：12/3 排雲額滿
    page.locator("#dayStrip button[data-day='2026-12-03']").click()
    expect(page.locator("#dayTitle")).to_contain_text("12 月 3 日")
    expect(page.locator("button.daycard").filter(has_text="排雲山莊").locator(".num")).to_have_text("滿")
    # 頁首精簡：園區副標藏起來；頁面不溢出
    expect(page.locator(".park small").first).to_be_hidden()
    assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0
    # 百岳詳情在手機上是底部面板
    open_view(page, "baiyue")
    expect(page.locator("button.peak").filter(has_text="玉山").locator(".hint")).to_have_text("2 條路線・1 間山屋")
    page.locator("button.peak").first.click()
    box = page.locator("#peakSheet").bounding_box()
    assert box and abs(box["y"] + box["height"] - 812) <= 2 and box["width"] >= 370


def test_trails_desktop_table_and_sheet(mocked: Page):
    page = mocked
    expect(page.locator("#devBtn")).to_have_text("電腦版")
    open_view(page, "trails")
    expect(page.locator("#trSummary")).to_contain_text("列出 100 座")
    # 電腦版：表格，含登頂路線（距離、爬升）與 GPX；不再有健行筆記連結
    expect(page.locator("#trList table.ltable tbody tr")).to_have_count(100)
    first = page.locator("#trList tbody tr").first
    expect(first).to_contain_text("大屯山")
    expect(page.locator("#trList a[href*='biji']")).to_have_count(0)
    gpx = page.locator("#trList tbody a[download]")
    assert gpx.count() >= 80
    expect(gpx.first).to_have_attribute("href", re.compile(r"^/tracks/small-\d+\.gpx$"))
    expect(page.locator("#trList thead th")).to_have_text(["名稱", "位置", "長度", "海拔", "下切／爬升", "體力", "所需時間", "GPX"])
    expect(first).to_contain_text(re.compile(r"來回(\d+～\d+ 小時|\d+ 小時|1 小時內)"))   # 時間取到小時、三個公式的區間
    expect(first.locator(".lv")).to_have_count(1)                                  # 體力等級徽章
    page.locator("#trSearch").fill("鳶山")
    expect(page.locator("#trList tbody tr")).to_have_count(1)
    page.locator("#trSearch").fill("")
    page.locator("#trCounty").select_option("澎湖縣")
    expect(page.locator("#trList tbody tr")).to_have_count(page.locator("#trList tbody tr").count())
    assert all("澎湖" in r for r in page.locator("#trList tbody tr td:nth-child(2)").all_inner_texts())
    # 林業署步道：分級篩選，點名稱開詳情面板（登山口地圖連結）
    page.locator("#trKindSeg button[data-kind=forest]").click()
    page.locator("#trCounty").select_option("")
    page.locator("#trLevel").select_option("1")
    levels = page.locator("#trList tbody .lv").all_inner_texts()
    assert levels and all(x == "輕鬆" for x in levels)      # 體力等級（距離＋爬升）
    expect(page.locator("#trList tbody tr").filter(has_text="合歡尖山")).to_contain_text("高海拔")
    nav = page.locator("#trList tbody a", has_text="導航").first
    expect(nav).to_have_attribute("href", re.compile(r"^https://www\.google\.com/maps/dir/\?api=1&destination="))
    page.locator("#trList button.nm").first.click()
    sheet = page.locator("#peakSheet")
    expect(sheet).to_be_visible()
    expect(sheet.get_by_role("link", name="地圖").first).to_have_attribute("href", re.compile(r"^https://www\.google\.com/maps/"))
    sheet.locator("button.close").click()
    expect(sheet).to_be_hidden()
    # 小百岳面板：登頂路線、GPX、登山口地圖
    page.locator("#trKindSeg button[data-kind=small]").click()
    page.locator("#trCounty").select_option("")
    page.locator("#trSearch").fill("鳶山")
    page.locator("#trList button.nm").first.click()
    expect(sheet.locator("h3", has_text="登頂路線")).to_be_visible()
    expect(sheet.get_by_role("link", name="GPX").first).to_have_attribute("href", re.compile(r"^/tracks/small-\d+(-\d)?\.gpx$"))
    expect(sheet.get_by_role("link", name="登山口地圖").first).to_have_attribute("href", re.compile(r"^https://www\.google\.com/maps/"))
    expect(sheet.get_by_role("link", name=re.compile("登山口導航")).first).to_have_attribute("href", re.compile(r"^https://www\.google\.com/maps/dir/"))
    expect(sheet.locator(".routecards li").first).to_contain_text(re.compile(r"(單程|來回)"))
    page.keyboard.press("Escape")
    # 七星山有多條路線可選，每條各自的 GPX
    page.locator("#trSearch").fill("七星山")
    page.locator("#trList button.nm").first.click()
    cards = sheet.locator(".routecards li")
    assert cards.count() >= 2
    hrefs = {cards.nth(i).get_by_role("link", name="GPX").get_attribute("href") for i in range(cards.count())}
    assert len(hrefs) == cards.count()
    page.keyboard.press("Escape")
    # 資料來源列出參考網站
    page.locator("#sources summary").click()
    expect(page.locator("#sources a[href='https://hike.taiwan.gov.tw/']")).to_be_visible()
    expect(page.locator("#sources")).to_contain_text("OpenStreetMap")


GPX_SAMPLE = """<?xml version="1.0"?><gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>""" + "".join(
    f'<trkpt lat="{25.0 + i * 0.001:.6f}" lon="121.5"><ele>{100 + i * 20}</ele><time>2026-01-01T00:{i * 3:02d}:00Z</time></trkpt>'
    for i in range(20)) + "</trkseg></trk></gpx>"


def test_gpx_upload_estimates_time_and_pace(mocked: Page, tmp_path):
    page = mocked
    f = tmp_path / "me.gpx"
    f.write_text(GPX_SAMPLE, encoding="utf-8")
    open_view(page, "gpx")
    expect(page.locator("#gpxTitle")).to_be_visible()
    page.locator("#gpxFile").set_input_files(str(f))
    res = page.locator("#gpxResult")
    expect(res).to_contain_text("公式預估（DIN 33466）")
    expect(res).to_contain_text("實際移動時間")
    expect(res.locator("svg.profile")).to_be_visible()
    # 約 2.1 公里、上升 380 公尺：DIN ≈ 1 小時 34 分；實際 57 分 → 係數約 0.6
    factor = float(res.locator(".gstats div", has_text="速度係數").locator("dd").inner_text())
    assert 0.5 < factor < 0.75
    page.locator("#gpxUseFactor").click()
    expect(page.locator("#paceText")).to_contain_text("比標準快")
    assert abs(page.evaluate("Number(localStorage.getItem('hike-pace'))") - factor) < 0.01
    # 其他路線的時間改成依我的速度
    open_view(page, "trails")
    page.locator("#trSearch").fill("七星山")
    page.locator("#trList button.nm").first.click()
    expect(page.locator("#peakSheet .timeline").first).to_contain_text("依你的速度")
    page.keyboard.press("Escape")
    open_view(page, "gpx")
    page.locator("#paceReset").click()
    expect(page.locator("#paceText")).to_have_text("標準速度")


def test_hot_springs_tab(mocked: Page):
    page = mocked
    open_view(page, "trails")
    page.locator("#trKindSeg button[data-kind=hot]").click()
    expect(page.locator("#trSummary")).to_contain_text("野溪溫泉")
    expect(page.locator("#trList thead th")).to_have_text(["名稱", "位置", "長度", "下切／爬升", "體力", "所需時間", "GPX"])
    assert page.locator("#trList tbody tr").count() >= 50
    expect(page.locator("#trList")).not_to_contain_text("浴室")
    page.locator("#trSearch").fill("栗松")
    page.locator("#trList button.nm").first.click()
    sheet = page.locator("#peakSheet")
    expect(sheet.locator(".warnnote")).to_contain_text("溪水暴漲")
    expect(sheet.get_by_role("link", name="溫泉位置")).to_have_attribute("href", re.compile(r"^https://www\.google\.com/maps/dir/"))
    page.keyboard.press("Escape")
    expect(page.locator("#trNote")).to_contain_text("OpenStreetMap")


def test_week_view(mocked: Page):
    page = mocked
    page.locator("#modeSeg button[data-mode=week]").click()
    expect(page.locator("#modeSeg button[data-mode=week]")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#dayView")).to_be_visible()
    expect(page.locator("#gridWrap")).to_be_visible()
    expect(page.locator("#dayList")).to_be_hidden()
    expect(page.locator("#grid thead th")).to_have_count(8)          # 山屋欄＋7 天
    expect(page.locator("#dayTitle")).to_contain_text("～")
    page.locator("#dayStrip button[data-day='2026-12-10']").click()
    expect(page.locator("#grid thead th").nth(1)).to_contain_text("10")
    expect(page.locator("#dayStrip button.inweek")).to_have_count(6)
    page.reload()
    expect(page.locator("#modeSeg button[data-mode=week]")).to_have_attribute("aria-pressed", "true")


def test_store_waypoint_and_food_list(mocked: Page):
    page = mocked
    open_view(page, "trails")
    page.locator("#trSearch").fill("七星山")
    page.locator("#trList button.nm").first.click()
    sheet = page.locator("#peakSheet")
    nav = sheet.get_by_role("link", name=re.compile("先經")).first
    expect(nav).to_have_attribute("href", re.compile(r"^https://www\.google\.com/maps/dir/\?api=1&destination=[\d.]+,[\d.]+&waypoints=[\d.]+,[\d.]+$"))
    expect(sheet.locator(".storeline").first).to_contain_text(re.compile(r"進山前最後補給.*(有廁所|廁所未確認)"))
    sheet.locator("button[data-food]").first.click()
    expect(sheet.locator("h2")).to_contain_text("下山順路美食")
    assert sheet.locator(".routecards li").count() >= 3
    expect(sheet.get_by_role("link", name="Google 評價").first).to_have_attribute("href", re.compile(r"^https://www\.google\.com/maps/search/"))
    sheet.locator("button.back").click()
    expect(sheet.locator(".routecards li").first).to_contain_text("路線 1")


def test_my_small100_tab(mocked: Page, api_calls: list):
    page = mocked
    open_view(page, "mine")
    expect(page.locator("#mineTabs button[data-mtab=baiyue]")).to_have_attribute("aria-selected", "true")
    page.locator("#mineTabs button[data-mtab=small]").click()
    expect(page.locator("#mineNextTitle")).to_have_text("下一座小百岳建議")
    expect(page.locator("#mineAreaTitle")).to_have_text("各縣市進度")
    expect(page.locator("#mineList .mrow")).to_have_count(100)
    page.locator("#mineList input[data-sno='1']").check()
    expect(page.locator("#mineDone")).to_have_text("1")
    expect(page.locator("#mineStatus")).to_have_text("已儲存")
    assert PROGRESS["small"] == {"1": {"date": ""}}
    # 建議卡可以打開路線面板
    page.locator("#mineSuggest button[data-sopen]").first.click()
    expect(page.locator("#peakSheet")).to_be_visible()
    expect(page.locator("#peakSheet").get_by_role("link", name=re.compile("YouTube"))).to_have_attribute(
        "href", re.compile(r"^https://www\.youtube\.com/results\?search_query=.+&sp=CAM%253D$"))
    page.keyboard.press("Escape")
    # 切回百岳，百岳清單還在；分頁記住
    page.locator("#mineTabs button[data-mtab=baiyue]").click()
    expect(page.locator("#mineNextTitle")).to_have_text("下一座建議")
    page.reload()
    open_view(page, "mine")
    expect(page.locator("#mineTabs button[data-mtab=baiyue]")).to_have_attribute("aria-selected", "true")


def test_trails_tab_merges_forest_and_osm(mocked: Page):
    """「步道」一個分頁：林業署步道在前、OpenStreetMap 步道接在後面，共用篩選。"""
    page = mocked
    open_view(page, "trails")
    expect(page.locator("#trKindSeg button[data-kind=osm]")).to_have_count(0)
    page.locator("#trKindSeg button[data-kind=forest]").click()
    expect(page.locator("#trSummary")).to_contain_text("林業署＋OpenStreetMap")
    expect(page.locator("#trList thead th", has_text="下切／爬升")).to_have_count(1)
    expect(page.locator("#trList tbody button[data-osm]").first).to_be_visible(timeout=30_000)   # OSM 步道切過來才下載
    forest = page.locator("#trList tbody button[data-trail]").count()
    osm = page.locator("#trList tbody button[data-osm]").count()
    assert forest >= 70 and osm >= 500
    # 林業署排前面
    expect(page.locator("#trList tbody tr").first.locator("button[data-trail]")).to_have_count(1)
    assert page.locator("#trList tbody a[download]").count() >= 575
    # 點 OSM 步道開面板
    page.locator("#trList tbody button[data-osm]").first.click()
    sheet = page.locator("#peakSheet")
    expect(sheet.get_by_role("link", name="在 OpenStreetMap 查看")).to_have_attribute("href", re.compile(r"^https://www\.openstreetmap\.org/(way|relation)/\d+$"))
    expect(sheet.get_by_role("link", name="GPX").first).to_have_attribute("href", re.compile(r"^/tracks/ot-\d+\.gpx$"))
    expect(sheet.get_by_role("link", name=re.compile("YouTube"))).to_be_visible()
    page.keyboard.press("Escape")
    # 跟小百岳、中級山重複的步道平常不列；搜尋時列出並標示是哪座山的路線
    page.locator("#trSearch").fill("加里山")
    expect(page.locator("#trList")).to_contain_text("加里山登山步道也是小百岳「加里山」的路線")
    page.locator("#trSearch").fill("")
    expect(page.locator("#trList")).not_to_contain_text("加里山登山步道")
    expect(page.locator("#trNote")).to_contain_text("不重複列在這裡")
    # 縣市篩選同時作用在兩種步道
    page.locator("#trCounty").select_option("南投縣")
    expect(page.locator("#trSummary")).to_contain_text("列出")
    assert 0 < page.locator("#trList tbody tr").count() < forest + osm


def _trk(name, km, file):
    return {"name": name, "file": file, "osm_id": 1, "distance_km": km, "ascent_m": 300, "descent_m": 100, "max_ele_m": 3800,
            "effort_level": 3, "effort_km": km + 3, "high_altitude": True, "time_h": 2, "time_range_h": [1.5, 2.5], "trailheads": []}


def test_baiyue_summit_only_gpx_first(page: Page, server_url: str, api_calls: list):
    install_mocks(page, api_calls)
    ap = {"file": "ap-5.gpx", "distance_km": 10.7, "ascent_m": 1553, "descent_m": 316,
          "trailhead": {"lat": 23.47, "lon": 120.88, "ele": 2609}, "summit_ele_m": 3858, "time_h": 5.6, "time_up_h": 5.6,
          "time_range_h": [4.9, 7.1], "round_trip_h": 9, "round_trip_range_h": [8.5, 13], "via": ["玉山步道"],
          "effort_level": 5, "effort_km": 26}
    peaks = [peak(5, "玉山北峰", "玉山群峰") | {"approach": ap, "tracks": [_trk("玉山北峰步道", 2.5, "osm-1.gpx"), _trk("八通關上玉山", 20, "osm-2.gpx")]},
             peak(9, "東小南山", "玉山群峰") | {"approach": None, "tracks": [_trk("東小南山步道", 6, "osm-3.gpx"), _trk("南二段", 60, "osm-4.gpx")]}]
    page.route("**/api/baiyue", lambda r: r.fulfill(status=200, content_type="application/json",
                                                     body=json.dumps({"queried_at": "2026-11-27 10:00", "peaks": peaks}, ensure_ascii=False)))
    page.goto(server_url)
    open_view(page, "baiyue")
    sheet = page.locator("#peakSheet")
    # 有登山口完整路線：只顯示單攻 GPX，縱走路段收起來
    page.locator("button.peak[data-peak='玉山北峰']").click()
    expect(sheet.get_by_role("link", name=re.compile("單攻 GPX"))).to_have_attribute("href", "/tracks/ap-5.gpx")
    expect(sheet.locator("details.traverse")).not_to_have_attribute("open", "")
    expect(sheet.locator("details.traverse summary")).to_contain_text("縱走")
    expect(sheet.locator("details.traverse .routecards li")).to_have_count(2)
    expect(sheet.locator("details.traverse .routecards li").first).to_be_hidden()
    page.keyboard.press("Escape")
    # 沒有完整路線：15 公里以內的單攻路線先顯示，60 公里的南二段收進縱走
    page.locator("button.peak[data-peak='東小南山']").click()
    expect(sheet.locator(".sheet-body > section .routecards").first.locator("li")).to_have_count(1)
    expect(sheet.locator(".sheet-body > section .routecards").first).to_contain_text("東小南山步道")
    expect(sheet.locator("details.traverse")).to_contain_text("南二段")


def test_trip_planner_shows_result_on_open(mocked: Page):
    """打開分頁就自動套用第一個模板算出結果；起終點相同又沒途經點時按計算要有明確提示。"""
    page = mocked
    open_view(page, "plan")
    expect(page.locator("#plStats")).to_contain_text("天", timeout=15_000)
    expect(page.locator("#plTable")).not_to_contain_text("讀取路網中")
    # 換主路線也自動有結果
    opts = page.locator("#plGroup option")
    if opts.count() > 1:
        page.locator("#plGroup").select_option(opts.nth(1).get_attribute("value"))
        expect(page.locator("#plStats")).to_contain_text("天")
    # 連續重算（開分頁自動算＋換路線）後地圖仍要顯示
    expect(page.locator("#plMap")).to_be_visible(timeout=15_000)
    # 清掉途經點、起終點設成同一點 → 按計算會提示
    while page.locator("#plVia [data-pldel]").count():
        page.locator("#plVia [data-pldel]").first.click()
    page.locator("#plEnd").select_option(page.locator("#plStart").input_value())
    page.get_by_role("button", name="計算行程").click()
    expect(page.locator("#plTable")).to_contain_text("請用「加入」選要去的山頭")


TAB_OF = {"cabins": "tabCabins", "baiyue": "tabBaiyue", "trails": "tabBaiyue", "sweets": "tabSweets", "plan": "tabPlan",
          "gpx": "tabPlan", "weather": "tabWeather", "wxmap": "tabWeather", "mine": "tabMine", "watch": "tabMine"}


def open_view(page: Page, view: str):
    """上方 6 個分頁，找山、行程工具、登山天氣、我的底下再用子頁切換列選。"""
    page.locator("#" + TAB_OF[view]).click()
    sub = page.locator(f'#subSeg button[data-sub="{view}"]')
    if sub.count() and sub.is_visible():
        sub.click()


def open_wxmap(page: Page):
    """天氣地圖併進「登山天氣」分頁：點分頁再切到「天氣地圖」。"""
    open_view(page, "wxmap")


def test_weather_tab_table_and_map_toggle(mocked: Page):
    """登山天氣只有一個分頁，用「表格／地圖」切換；再點分頁回到上次用的看法。"""
    page = mocked
    expect(page.get_by_role("tab", name="天氣地圖")).to_have_count(0)
    page.get_by_role("tab", name="登山天氣").click()
    expect(page.locator("#viewWeather")).to_be_visible()
    expect(page.locator("#subSeg button[data-sub=weather]")).to_have_attribute("aria-pressed", "true")
    page.locator("#subSeg button[data-sub=wxmap]").click()
    expect(page.locator("#viewWxmap")).to_be_visible()
    expect(page.locator("#viewWeather")).to_be_hidden()
    expect(page.get_by_role("tab", name="登山天氣")).to_have_attribute("aria-selected", "true")
    open_view(page, "cabins")
    expect(page.locator("#subBar")).to_be_hidden()
    page.get_by_role("tab", name="登山天氣").click()
    expect(page.locator("#viewWxmap")).to_be_visible()                       # 記得上次看地圖
    page.locator("#subSeg button[data-sub=weather]").click()
    expect(page.locator("#viewWeather")).to_be_visible()


def _hm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def test_trip_planner_turnaround_times(mocked: Page):
    """每一站的撤退時間＝當天最晚抵達時間－從那裡走到當天終點的行走時間；趕不上時要警告。"""
    page = mocked
    open_view(page, "plan")
    turn = page.locator(".plturn")
    expect(turn).to_contain_text("還沒到", timeout=15_000)                    # 模板有山頂：列出幾點沒到就撤退
    expect(page.locator("#plTable thead")).to_contain_text("撤退時間")
    expect(page.locator("#plTable .dayrow").first).to_contain_text("最晚 17:00 到")
    rows = page.locator("#plTable tbody tr:not(.dayrow)")
    walks = [int(rows.nth(i).locator("td").nth(2).inner_text()) for i in range(rows.count())]
    cuts = [_hm(rows.nth(i).locator("td.turn").inner_text()) for i in range(rows.count())]
    assert cuts[-1] == _hm("17:00")                                          # 終點：就是最晚抵達時間
    for i in range(len(cuts) - 1):                                           # 單日行程：每站差的就是下一段的行走時間
        assert cuts[i + 1] - cuts[i] == walks[i + 1]
    expect(turn.locator("p.late")).to_have_count(0)
    page.locator("#plCut").fill("09:00")
    page.locator("#plCut").dispatch_event("change")
    expect(turn.locator("p.late")).to_contain_text("晚於最晚抵達時間 09:00")
    expect(page.locator("#plTable td.late").first).to_be_visible()


def test_trip_planner(mocked: Page):
    page = mocked
    open_view(page, "plan")
    expect(page.locator("#planTitle")).to_be_visible()
    grp = page.locator("#plGroup option", has_text="玉山群峰").first.get_attribute("value")
    page.locator("#plGroup").select_option(grp)
    page.locator("#plTpl").select_option("玉山北峰")
    stats = page.locator("#plStats")
    expect(stats).to_contain_text("1 天")
    # 起終點相同（單攻來回）：總上升＝總下降
    m = re.search(r"↑(\d+)／↓(\d+)", stats.inner_text())
    assert m and m.group(1) == m.group(2)
    # 經過排雲山莊會自動列成一站；勾過夜就切成兩天
    row = page.locator("#plTable tbody tr", has_text="→ 排雲山莊").first
    row.locator("input[type=checkbox]").check()
    expect(stats).to_contain_text("2 天")
    expect(page.locator("#plTable .dayrow")).to_have_count(2)
    # 休息時間會讓抵達時間延後
    before = page.locator("#plTable tbody tr").nth(1).locator("td").nth(3).inner_text()
    page.locator("#plTable input.plrest").first.fill("30")
    page.locator("#plTable input.plrest").first.dispatch_event("change")
    expect(stats).to_contain_text("30 分鐘")
    page.locator("#plTxt").click()
    expect(page.locator("#plTxtOut")).to_have_value(re.compile(r"^D1：.+排雲山莊\(\d\d:\d\d\)\(宿\)\nD2："))
    with page.expect_download() as dl:
        page.locator("#plGpx").click()
    path = dl.value.path()
    gpx = open(path, encoding="utf-8").read()
    assert "<trkpt" in gpx and "排雲山莊" in gpx and "OpenStreetMap" in gpx


def test_sweets_tab(mocked: Page):
    page = mocked
    page.get_by_role("tab", name="美食地圖").click()
    expect(page.locator("#sweetsTitle")).to_be_visible()
    expect(page.locator("#swSummary")).to_contain_text("全台")
    expect(page.locator("#swList li")).to_have_count(0)                     # 店家只畫在地圖上，不另外列清單
    total = int(re.search(r"符合 (\d+) 家", page.locator("#swSummary").text_content()).group(1))
    assert total >= 100
    page.locator("#swCounty").select_option("臺南市")
    page.locator("#swKind button[data-swkind=douhua]").click()
    n = int(re.search(r"符合 (\d+) 家", page.locator("#swSummary").text_content()).group(1))
    assert 0 < n < total
    expect(page.locator("#swKind button[data-swkind=restaurant]")).to_be_hidden()   # 沒有 Google 地圖就沒有餐廳、小吃
    page.locator("#swSearch").fill("沒有這家店zzz")
    expect(page.locator("#swList")).to_contain_text("沒有符合的店家")


def test_gpx_upload_rejects_non_gpx(mocked: Page, tmp_path):
    page = mocked
    f = tmp_path / "x.gpx"
    f.write_text("<html><body>not a track</body></html>", encoding="utf-8")
    open_view(page, "gpx")
    page.locator("#gpxFile").set_input_files(str(f))
    expect(page.locator("#gpxStatus")).to_contain_text("讀不到軌跡點")


def test_english_names(mocked: Page):
    page = mocked
    page.locator("#langBtn").click()
    open_view(page, "baiyue")
    peaks = page.locator("button.peak")
    expect(peaks.filter(has_text="Yushan").first).to_be_visible()
    expect(page.locator("#byList")).not_to_contain_text("玉山群峰")
    page.locator("#bySearch").fill("hehuan")              # 英文也能搜
    expect(peaks).to_have_count(1)
    peaks.first.click()
    expect(page.locator("#peakSheet p").first).to_contain_text("合歡山")   # 副標保留中文原名
    page.keyboard.press("Escape")
    open_view(page, "trails")
    first = page.locator("#trList tbody tr").first
    expect(first).to_contain_text("Datunshan")
    expect(first).to_contain_text("Taipei City")
    page.locator("#trKindSeg button[data-kind=forest]").click()
    expect(page.locator("#trList tbody tr").first).to_contain_text("Nan'ao Historic Trail")
    expect(page.locator("#trCounty option").nth(1)).to_have_text(re.compile(r"(City|County)"))


def test_device_detection_and_toggle(phone: Page, server_url: str, api_calls: list):
    page = phone
    install_mocks(page, api_calls)
    page.goto(server_url)
    # 手機自動偵測：頁首顯示「手機版」，郊山步道是精簡清單（不是表格）
    expect(page.locator("html")).to_have_attribute("data-device", "phone")
    expect(page.locator("#devBtn")).to_have_text("手機版")
    open_view(page, "trails")
    expect(page.locator("#trList button.peak")).to_have_count(100)
    expect(page.locator("#trList table")).to_have_count(0)
    page.locator("#trList button.peak").first.click()
    box = page.locator("#peakSheet").bounding_box()
    assert box and abs(box["y"] + box["height"] - 812) <= 2   # 底部面板
    page.keyboard.press("Escape")
    # 按鈕強制改成電腦版：變表格，重新整理後仍記得
    page.locator("#devBtn").click()
    expect(page.locator("html")).to_have_attribute("data-device", "desktop")
    expect(page.locator("#trList table.ltable")).to_be_visible()
    page.reload()
    expect(page.locator("#devBtn")).to_have_text("電腦版")
    # 再按一次回到自動偵測
    page.locator("#devBtn").click()
    expect(page.locator("#devBtn")).to_have_text("手機版")
    assert page.evaluate("JSON.parse(localStorage.getItem('hike-cabins')).device") is None
    assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0


def test_mobile_layout_has_no_page_overflow(mocked: Page):
    page = mocked
    page.set_viewport_size({"width": 375, "height": 812})
    overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert overflow <= 0, f"頁面水平溢出 {overflow}px"
    # 表格本身在容器內水平捲動
    expect(page.locator("#viewCabins .grid-wrap")).to_be_visible()


# ------------------------------------------------------------------ 線上測試

live = pytest.mark.skipif(os.environ.get("HIKING_LIVE") != "1", reason="設定 HIKING_LIVE=1 才查詢真實官網")


@live
def test_live_forestry_calendar(page: Page, server_url: str):
    page.goto(server_url)
    page.locator('.park[data-park="林業署"]').click()
    # 官網慢時會先顯示快取資料並在背景更新（「暫時顯示…的資料」），這也是正常狀態
    expect(page.locator("#status")).to_contain_text(re.compile("資料時間|暫時顯示"), timeout=120_000)
    assert page.locator("#grid button.cell:not(.na)").count() > 0, "林業署山屋應該至少有一天有資料"


@live
def test_live_yushan_api(page: Page, server_url: str):
    nxt = (dt.date.today().replace(day=1) + dt.timedelta(days=32))
    r = page.request.get(f"{server_url}/api/calendar", params={
        "park": "玉山", "cabin": "排雲山莊", "year": nxt.year, "month": nxt.month}, timeout=120_000)
    assert r.ok
    assert r.json()["cabin"] == "排雲山莊"


def test_mid_peaks_tab(mocked: Page):
    page = mocked
    open_view(page, "trails")
    page.locator("#trKindSeg button[data-kind=mid]").click()
    expect(page.locator("#trSummary")).to_contain_text("中級山", timeout=15_000)
    rows = page.locator("#trList tbody tr")
    total = rows.count()
    assert total >= 200
    # 標高篩選
    page.locator("#trBand").select_option("2500")
    expect(page.locator("#trList tbody tr").first.locator("td").nth(2)).to_contain_text(re.compile(r"2,[5-9]\d\d m"))
    assert page.locator("#trList tbody tr").count() < total
    # 取消「只看有登頂路線的」會列出更多
    page.locator("#trBand").select_option("0")
    page.locator("#trRouted").uncheck()
    expect(page.locator("#trSummary")).to_contain_text("列出")
    assert page.locator("#trList tbody tr").count() > total
    page.locator("#trRouted").check()
    # 點山名開面板：路線卡、登山口導航、GPX
    page.locator("#trList button[data-mid]").first.click()
    sheet = page.locator("#peakSheet")
    expect(sheet.locator(".routecards li").first).to_be_visible()
    expect(sheet.get_by_role("link", name="GPX").first).to_have_attribute("href", re.compile(r"^/tracks/mid-\d+(-\d)?\.gpx$"))
    expect(sheet).to_contain_text("入山申請")


@pytest.mark.parametrize("ua,kind", [
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Safari Line/14.0.0", "line"),
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 [FBAN/FBIOS;FBAV/450.0]", "fb"),
])
def test_gpx_download_in_app_browser(browser, server_url, api_calls, ua, kind):
    """LINE／FB 內建瀏覽器擋下載：LINE 改用 openExternalBrowser=1 開外部瀏覽器，FB 顯示說明。"""
    ctx = browser.new_context(user_agent=ua)
    page = ctx.new_page()
    try:
        install_mocks(page, api_calls)
        page.goto(server_url)
        open_view(page, "trails")
        page.locator("#trKindSeg button[data-kind=mid]").click()
        expect(page.locator("#trSummary")).to_contain_text("中級山", timeout=15_000)
        page.locator("#trList button[data-mid]").first.click()
        link = page.locator("#peakSheet").get_by_role("link", name="GPX").first
        if kind == "line":
            with page.expect_request(re.compile(r"/tracks/mid-\d+(-\d)?\.gpx\?openExternalBrowser=1$")):
                link.click()
        else:
            link.click()
            expect(page.locator("#toast")).to_contain_text("在瀏覽器中開啟")
    finally:
        ctx.close()


def test_trip_planner_days(mocked: Page):
    """選天數：自動在山屋營地切過夜；自己勾過夜就變回「自訂」。"""
    page = mocked
    open_view(page, "plan")
    expect(page.locator("#plStats")).to_contain_text("天", timeout=15_000)
    grp = page.locator("#plGroup option", has_text="雪山東峰").first.get_attribute("value")
    page.locator("#plGroup").select_option(grp)
    page.locator("#plTpl").select_option("雪山")
    expect(page.locator("#plStats")).to_contain_text("1 天")
    for n in (2, 3):
        page.locator("#plDaysSel").select_option(str(n))
        expect(page.locator("#plStats")).to_contain_text(f"{n} 天")
        expect(page.locator("#plTable tr.dayrow")).to_have_count(n)
        assert page.locator("[data-plnight]:checked").count() == n - 1
    # 過夜點不在山頂
    for c in page.locator("[data-plnight]:checked").all():
        seg = c.locator("xpath=ancestor::tr").locator("td").nth(1).inner_text()
        assert "雪山 " not in seg.split("→")[1][:4]
    page.locator("#plDaysSel").select_option("1")
    expect(page.locator("#plStats")).to_contain_text("1 天")
    # 自己勾過夜：天數選單變回自訂
    page.locator("[data-plnight]").first.check()
    expect(page.locator("#plDaysSel")).to_have_value("0")
    expect(page.locator("#plStats")).to_contain_text("2 天")


def test_trip_planner_each_day_own_peaks(mocked: Page):
    """選 3 天後可以點第 2、3 天分別安排別的山（可以換主路線），每天最後一段固定過夜。"""
    page = mocked
    open_view(page, "plan")
    expect(page.locator("#plStats")).to_contain_text("天", timeout=15_000)
    pick = lambda name: page.locator("#plGroup option", has_text=name).first.get_attribute("value")  # noqa: E731
    page.locator("#plGroup").select_option(pick("北合歡山"))
    page.locator("#plTpl").select_option("北合歡山")
    page.locator("#plDaysSel").select_option("3")
    tabs = page.locator("#plDayTabs button[data-plday]")
    expect(tabs).to_have_count(3)
    expect(page.locator("#plDayTabs")).to_contain_text("自動切成 3 天")
    tabs.nth(1).click()
    expect(page.locator("#plDayTabs")).to_contain_text("第 2 天還沒安排")
    page.locator("#plGroup").select_option(pick("合歡山東峰"))
    tabs.nth(2).click()
    page.locator("#plGroup").select_option(pick("石門山"))
    expect(page.locator("#plStats")).to_contain_text("3 天")
    table = page.locator("#plTable")
    expect(table.locator("tr.dayrow")).to_have_count(3)
    for peak in ("北合歡山", "合歡山東峰", "石門山"):
        expect(table).to_contain_text(peak)
    expect(page.locator("[data-plnight]:checked:disabled")).to_have_count(2)
    # 回到第 1 天：設定還在；清空第 3 天後剩 2 天
    tabs.nth(0).click()
    expect(page.locator("#plTpl option:checked")).to_have_count(1)
    expect(page.locator("#plVia")).to_contain_text("北合歡山")
    tabs.nth(2).click()
    page.locator("#plDayClear").click()
    expect(page.locator("#plStats")).to_contain_text("2 天")
    # GPX 每天一段
    with page.expect_download() as dl:
        page.locator("#plGpx").click()
    gpx = Path(dl.value.path()).read_text(encoding="utf-8")
    assert gpx.count("<trkseg>") == 2 and "合歡山東峰" in gpx


def test_gpx_pick_route_from_list(mocked: Page):
    """GPX 估時：從清單選小百岳／步道路線估時，軌跡轉成上山方向並給來回時間。"""
    page = mocked
    open_view(page, "gpx")
    sel = page.locator("#gpRoute")
    expect(sel.locator("option").first).to_contain_text("選擇路線")
    page.locator("#gpSearch").fill("加里")
    expect(sel.locator("option")).to_have_count(3)
    sel.select_option(index=1)
    res = page.locator("#gpxResult")
    expect(res).to_contain_text("來回預估")
    up = int(re.search(r"累積上升(\d+)", res.inner_text().replace("\n", "")).group(1))
    down = int(re.search(r"累積下降(\d+)", res.inner_text().replace("\n", "")).group(1))
    assert up > 500 and down < up            # 官方軌跡是從山頂畫下來的，也要轉成上山方向
    expect(page.locator("#gpxStatus")).to_contain_text("加里山")
    # 換分類：中級山、步道都有路線可選
    for kind in ("mid", "trail"):
        page.locator(f"#gpKind button[data-gpkind={kind}]").click()
        page.locator("#gpSearch").fill("")
        expect(sel.locator("option").first).to_contain_text(re.compile(r"選擇路線（[\d,]+ 條）"))
        assert sel.locator("option").count() > 100


def _wx_payload() -> dict:
    """假的 /api/weather：每種山兩個地點、7 天。"""
    def day(i: int, score: int, level: str, veto: bool = False, codes=()):
        return {"date": f"2026-11-{27 + i:02d}" if i < 4 else f"2026-12-{i - 3:02d}", "score": score, "level": level,
                "veto": veto, "codes": list(codes),
                "summary": {"pop": 70, "rain": 25.0, "gust": 20, "feel_min": -3, "feel_max": 6, "cloud": 80, "rain72": 10}}
    good = [day(i, 92, "good") for i in range(7)]
    rainy = [day(0, 0, "poor", True, ["v_rain"])] + [day(i, 70, "fair", codes=["pop", "cloud"]) for i in range(1, 7)]
    return {"updated": "2026-11-27 09:00", "regions": [
        {"kind": "baiyue", "name": "玉山群峰", "county": "", "ele": 3926, "lat": 23.47, "lon": 120.96, "peaks": ["玉山"], "days": rainy},
        {"kind": "baiyue", "name": "合歡群峰", "county": "", "ele": 3412, "lat": 24.14, "lon": 121.27, "peaks": ["合歡山主峰"], "days": good},
        {"kind": "small", "name": "大屯山", "county": "臺北市", "ele": 1092, "lat": 25.18, "lon": 121.52, "peaks": ["大屯山"], "days": good},
        {"kind": "small", "name": "觀音山", "county": "新北市", "ele": 616, "lat": 25.13, "lon": 121.42, "peaks": ["觀音山"], "days": rainy},
        {"kind": "mid", "name": "花蓮縣 2,000–2,499 m", "county": "花蓮縣", "band": 2000, "count": 30, "ele": 2210,
         "lat": 23.9, "lon": 121.4, "peaks": ["甲山", "乙山"], "days": good},
        {"kind": "mid", "name": "新北市 1,000–1,499 m", "county": "新北市", "band": 1000, "count": 12, "ele": 1100,
         "lat": 24.9, "lon": 121.6, "peaks": ["丙山"], "days": rainy},
    ]}


def test_hiking_weather_table_and_map_page(page: Page, server_url: str, api_calls: list):
    install_mocks(page, api_calls)
    page.route("**/api/weather", lambda r: r.fulfill(status=200, content_type="application/json",
                                                     body=json.dumps(_wx_payload(), ensure_ascii=False)))
    page.goto(server_url)
    page.get_by_role("tab", name="登山天氣").click()
    grid = page.locator("#wxGrid")
    expect(grid.locator("tbody tr")).to_have_count(2)                  # 預設只看百岳山區
    expect(grid.locator("tbody th").first).to_contain_text("玉山群峰")
    expect(grid.locator("button.cell.veto")).to_have_count(1)
    expect(page.locator("#wxCounty")).to_be_hidden()
    # 點第一天的日期排序：被排除的玉山群峰掉到最後
    grid.locator("thead [data-wxsort='0']").click()
    expect(grid.locator("tbody th").first).to_contain_text("合歡群峰")
    # 點格子看原因
    grid.locator("button.cell.veto").click()
    expect(page.locator("#wxDetail")).to_contain_text("直接排除")
    expect(page.locator("#wxDetail")).to_contain_text("行走時段雨量約 25 mm")
    # 小百岳與縣市篩選
    page.locator("#wxKind [data-wxkind='small']").click()
    expect(page.locator("#wxDetail")).to_be_hidden()
    expect(grid.locator("tbody tr")).to_have_count(2)
    page.locator("#wxCounty").select_option("新北市")
    expect(grid.locator("tbody tr")).to_have_count(1)
    expect(grid.locator("tbody th")).to_contain_text("觀音山")
    # 中級山的列名稱與座數
    page.locator("#wxKind [data-wxkind='mid']").click()
    expect(grid.locator("tbody th").first).to_contain_text("新北市 1,000–1,499 m")  # 由北到南
    expect(grid.locator("tbody th").first).to_contain_text("12 座")
    # 天氣地圖頁：統計與縣市平均
    open_wxmap(page)
    stats = page.locator("#wmStats")
    expect(stats.locator(".wmcounts")).to_have_text("適合 3 處、普通 0 處、不建議 3 處")
    expect(stats.locator(".wmtop li").first).to_contain_text("92 分")
    expect(stats.locator(".wmbars li")).to_have_count(3)                # 臺北市、新北市、花蓮縣
    page.locator("#wmKinds [data-wmk='small']").click()
    page.locator("#wmKinds [data-wmk='mid']").click()
    expect(stats.locator(".wmbars li")).to_have_count(0)                # 百岳山區沒有縣市
    page.locator("#wmKinds [data-wmk='baiyue']").click()
    expect(stats).to_contain_text("請至少選一種山")
    page.locator("#wmKinds [data-wmk='baiyue']").click()
    page.locator("#wmDays [data-wmd='1']").click()
    expect(stats.locator(".wmcounts")).to_have_text("適合 1 處、普通 1 處、不建議 0 處")
    page.locator("#wmMetric [data-wm='pop']").click()
    expect(page.locator("#wmLegend")).to_contain_text("80%+")


def test_hiking_weather_shows_fallback_and_warning_status(page: Page, server_url: str, api_calls: list):
    install_mocks(page, api_calls)
    body = _wx_payload() | {"forecast_source": "cwa", "warnings_enabled": True, "warnings_checked": False}
    page.route("**/api/weather", lambda r: r.fulfill(status=200, content_type="application/json",
                                                     body=json.dumps(body, ensure_ascii=False)))
    page.goto(server_url)
    page.get_by_role("tab", name="登山天氣").click()
    expect(page.locator("#wxSummary")).to_contain_text("改用中央氣象署鄉鎮預報粗估")
    expect(page.locator("#wxSummary")).to_contain_text("這次沒有取得警特報")
    open_wxmap(page)
    expect(page.locator("#wmNote")).to_contain_text("Open-Meteo 暫時無法使用")


def test_hiking_weather_shows_met_norway_fallback(page: Page, server_url: str, api_calls: list):
    install_mocks(page, api_calls)
    body = _wx_payload() | {"forecast_source": "met"}
    page.route("**/api/weather", lambda r: r.fulfill(status=200, content_type="application/json",
                                                     body=json.dumps(body, ensure_ascii=False)))
    page.goto(server_url)
    page.get_by_role("tab", name="登山天氣").click()
    expect(page.locator("#wxSummary")).to_contain_text("改用挪威氣象局 MET Norway 預報")
    open_wxmap(page)
    expect(page.locator("#wmNote")).to_contain_text("MET Norway")


def test_hiking_weather_search_by_mountain(page: Page, server_url: str, api_calls: list):
    body = _wx_payload()
    body["regions"][4]["find"] = ["甲山", "乙山", "丁山", "戊山", "台灣山"]  # 中級山組裡沒顯示的山也搜得到
    body["regions"][4]["rep"] = "甲山"
    install_mocks(page, api_calls)
    page.route("**/api/weather", lambda r: r.fulfill(status=200, content_type="application/json",
                                                     body=json.dumps(body, ensure_ascii=False)))
    page.goto(server_url)
    page.get_by_role("tab", name="登山天氣").click()
    grid, box = page.locator("#wxGrid"), page.get_by_role("combobox", name="搜尋山名")
    expect(page.locator("#wxPeaks option[value='戊山']")).to_have_count(1)
    box.fill("戊山")                                                    # 跨種類：目前在百岳，也找得到中級山
    expect(grid.locator("tbody tr")).to_have_count(1)
    expect(grid.locator("tbody th")).to_contain_text("含 戊山（這一組以 甲山 的位置估算）")
    expect(page.locator("#wxKind button[aria-pressed='true']")).to_have_count(0)
    box.fill("臺灣山")                                                  # 台／臺都可以
    expect(grid.locator("tbody tr")).to_have_count(1)
    box.fill("觀音")
    expect(grid.locator("tbody th")).to_contain_text("小百岳")
    grid.locator("button.cell").first.click()
    expect(page.locator("#wxDetail")).to_be_visible()
    box.fill("不存在的山")
    expect(grid).to_contain_text("找不到「不存在的山」")
    page.locator("#wxKind button[data-wxkind='mid']").click()            # 點種類就離開搜尋
    expect(box).to_have_value("")
    expect(grid.locator("tbody tr")).to_have_count(2)


def test_weather_map_search(page: Page, server_url: str, api_calls: list):
    body = _wx_payload()
    body["regions"][4]["find"] = ["甲山", "乙山", "丁山", "戊山", "觀音尖"]
    body["regions"][4]["rep"] = "甲山"
    install_mocks(page, api_calls)
    page.route("**/api/weather", lambda r: r.fulfill(status=200, content_type="application/json",
                                                     body=json.dumps(body, ensure_ascii=False)))
    page.goto(server_url)
    open_wxmap(page)
    expect(page.locator("#wmStats .wmcounts")).to_be_visible()
    box, found = page.get_by_role("combobox", name="在地圖上找山"), page.locator("#wmFound")
    expect(page.locator("#wxPeaks option[value='戊山']")).to_have_count(1)    # 直接開地圖頁也有建議清單
    page.locator("#wmKinds [data-wmk='mid']").click()                         # 先把中級山關掉
    box.fill("戊山")
    box.press("Enter")
    expect(page.locator("#wmKinds [data-wmk='mid']")).to_have_attribute("aria-pressed", "true")  # 找到就自動打開那一類
    expect(found).to_be_empty()                                               # 只有一個：直接飛過去，不列清單
    box.fill("觀音")
    box.press("Enter")
    expect(found).to_contain_text("找到 2 個地點")                             # 小百岳觀音山＋中級山組裡的觀音尖
    expect(found.get_by_role("button", name="觀音尖（花蓮縣 2,000–2,499 m）")).to_be_visible()
    box.fill("不存在的山")
    box.press("Enter")
    expect(found).to_contain_text("找不到「不存在的山」")
    box.fill("")
    expect(found).to_be_empty()


def test_trail_search_finds_duplicates_and_other_lists(page: Page, server_url: str, api_calls: list):
    """大坑 4、5 號跟小百岳頭嵙山重複，平常不列在步道；搜尋時要找得到，並標示是頭嵙山的路線。"""
    install_mocks(page, api_calls)
    page.goto(server_url)
    open_view(page, "trails")
    search, lst = page.locator("#trSearch"), page.locator("#trList")
    search.fill("大坑5號")                                                # 小百岳：比對路線名稱
    expect(lst).to_contain_text("頭嵙山")
    search.fill("大坑4號")                                                # 小百岳沒有：提示到步道看
    expect(lst).to_contain_text("其他分類有符合的")
    lst.get_by_role("button", name="步道（1）").click()
    expect(page.locator("#trKindSeg [data-kind='forest']")).to_have_attribute("aria-pressed", "true")
    expect(lst).to_contain_text("大坑4號步道")
    expect(lst).to_contain_text("也是小百岳「頭嵙山」的路線")
    search.fill("")                                                       # 沒有搜尋：重複的照舊不列
    search.fill("大坑")
    expect(lst).to_contain_text("大坑10號步道")


def test_google_rated_food_in_food_sheet(page: Page, server_url: str, api_calls: list):
    """伺服器有 Google 金鑰時，下山美食面板上方列出 Google 高評價餐廳，並標示來源 Google Maps。"""
    install_mocks(page, api_calls)

    def index(route: Route):
        r = route.fetch()
        route.fulfill(response=r, body=r.text().replace('data-google="0"', 'data-google="1"', 1))

    page.route(server_url + "/", index)
    places = [{"name": "<b>山腳</b>小吃", "type": "台灣餐廳", "rating": 4.6, "reviews": 3210, "address": "某路 1 號",
               "url": "https://maps.google.com/?cid=123", "lat": 25.1, "lon": 121.5, "dist_km": 3.2}]
    page.route("**/api/poi/google*", lambda r: r.fulfill(status=200, content_type="application/json",
                                                         body=json.dumps({"places": places}, ensure_ascii=False)))
    page.goto(server_url)
    open_view(page, "trails")
    page.locator("#trSearch").fill("七星山")
    page.locator("#trList button.nm").first.click()
    sheet = page.locator("#peakSheet")
    sheet.locator("button[data-food]").first.click()
    g = sheet.locator("#gFood")
    expect(g).to_contain_text("Google 高評價美食")
    expect(g.locator("li")).to_contain_text("<b>山腳</b>小吃")            # 店名當純文字
    expect(g.locator("li")).to_contain_text("★ 4.6・3,210 則評論・台灣餐廳・3.2 公里")
    expect(g.get_by_role("link", name="在 Google 地圖查看")).to_have_attribute("href", "https://maps.google.com/?cid=123")
    expect(g.locator(".gattr")).to_have_text("Google Maps")


FAKE_GMAPS = r"""
(() => {
  const log = window.__gm = { markers: [] };
  class LatLng { constructor(a, b) { this.a = a; this.b = b; } lat() { return this.a; } lng() { return this.b; } }
  class Map {
    constructor(el, o) { this.el = el; this.c = new LatLng(o.center.lat, o.center.lng); this.z = o.zoom; el.dataset.fake = "google"; }
    getCenter() { return this.c; } getZoom() { return this.z; } setZoom(z) { this.z = z; }
    setCenter(p) { this.c = new LatLng(p.lat, p.lng); }
    fitBounds() { this.z = window.__fitZoom || 12; }
  }
  class Marker {
    constructor(o) { this.o = o; this.map = o.map; this.l = {}; log.markers.push(this); }
    setMap(m) { this.map = m; } addListener(e, f) { this.l[e] = f; }
  }
  class InfoWindow { setContent(c) { document.body.dataset.info = c.textContent; } open() {} }
  class LatLngBounds { extend() {} }
  window.google = { maps: { Map, Marker, InfoWindow, LatLngBounds, LatLng, SymbolPath: { CIRCLE: 0 } } };
  const cb = new URL(document.currentScript.src).searchParams.get("callback");
  setTimeout(() => window[cb](), 0);
})();
"""


def test_food_map_with_google(page: Page, server_url: str, api_calls: list, monkeypatch):
    """設了瀏覽器地圖金鑰：美食地圖改用 Google 地圖，放大後可查這一區的 Google 高評價餐廳，畫成編號紅點並列清單。"""
    from hiking_mcp import google_food
    monkeypatch.setattr(google_food, "api_key", lambda: "G-TEST")
    monkeypatch.setattr(google_food, "browser_key", lambda: "AIza" + "C" * 35)
    install_mocks(page, api_calls)
    scripts = []

    def gmaps(route: Route):
        scripts.append(route.request.url)
        route.fulfill(status=200, content_type="text/javascript", body=FAKE_GMAPS)

    page.route("https://maps.googleapis.com/maps/api/js*", gmaps)
    places = [{"name": "<i>好</i>餐廳", "type": "中式餐廳", "rating": 4.7, "reviews": 2100, "address": "某路 2 號",
               "url": "https://maps.google.com/?cid=9", "lat": 23.0, "lon": 120.2, "dist_km": 1.5},
              {"name": "第二家", "type": "餐廳", "rating": 4.3, "reviews": 1500, "address": "",
               "url": "https://maps.google.com/?cid=8", "lat": 23.01, "lon": 120.21, "dist_km": 2.0}]
    food = []

    def food_api(route: Route):
        food.append(route.request.url)
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"places": places}, ensure_ascii=False))

    page.route("**/api/food/google*", food_api)
    page.goto(server_url)
    page.evaluate("window.__fitZoom = 8")
    page.get_by_role("tab", name="美食地圖").click()
    expect(page.locator("#sweetsTitle")).to_contain_text("美食地圖")
    expect(page.locator("#swMap")).to_have_attribute("data-fake", "google")
    assert scripts and "key=AIza" in scripts[0] and "callback=__gmReady" in scripts[0]
    shown = "window.__gm.markers.filter((m) => m.map && !m.o.label).length"
    expect(page.locator("#swGoogleBar")).to_be_hidden()                        # 甜品分頁沒有 Google 查詢
    assert page.evaluate(shown) >= 100                                        # 冰品豆花畫在 Google 地圖上
    page.locator("#swKind button[data-swkind=restaurant]").click()            # 上面的分頁控制地圖顯示
    expect(page.locator("#swGoogleBtn")).to_have_text("查地圖這一區的 Google 高評價餐廳")
    expect(page.locator("#swQuota")).to_contain_text("今天全站還能查")             # 不花額度先顯示還剩幾次
    assert page.evaluate(shown) == 0                                          # 餐廳分頁不畫甜品店
    page.locator("#swGoogleBtn").click()
    expect(page.locator("#swGoogle")).to_contain_text("放大")                  # 範圍太大不查
    assert not food
    page.evaluate("window.__fitZoom = 13")
    page.locator("#swCounty").select_option("臺南市")                          # 重新畫圖、拉近
    page.locator("#swGoogleBtn").click()
    g = page.locator("#swGoogle")
    expect(g).to_contain_text("這一區的 Google 高評價餐廳")
    assert len(food) == 1 and re.search(r"kind=restaurant&lat=[\d.]+&lon=[\d.]+$", food[0])
    expect(g.locator("li").first).to_contain_text("<i>好</i>餐廳")             # 店名當純文字
    expect(g.locator("li .gpin").first).to_have_text("1")
    expect(g.get_by_role("link", name="在 Google 地圖查看").first).to_have_attribute("href", "https://maps.google.com/?cid=9")
    expect(g.locator(".gattr")).to_have_text("Google Maps")
    expect(page.locator("#swGoogleLegend")).to_be_visible()
    labels = page.evaluate("window.__gm.markers.filter((m) => m.map && m.o.label).map((m) => m.o.label.text)")
    assert labels == ["1", "2"]
    page.evaluate("window.__gm.markers.find((m) => m.map && m.o.label).l.click()")
    assert "在 Google 地圖查看" in page.evaluate("document.body.dataset.info")
    labeled = "window.__gm.markers.filter((m) => m.map && m.o.label).length"
    page.locator("#swKind button[data-swkind=snack]").click()                # 小吃：還沒查過，地圖上沒有紅點
    expect(page.locator("#swGoogleBtn")).to_have_text("查地圖這一區的 Google 高評價小吃")
    expect(page.locator("#swGoogleHint")).to_contain_text("大約一個區")
    expect(page.locator("#swGoogle")).to_be_hidden()
    assert page.evaluate(labeled) == 0
    page.locator("#swGoogleBtn").click()
    expect(page.locator("#swGoogle")).to_contain_text("這一區的 Google 高評價小吃")
    assert "kind=snack" in food[-1] and len(food) == 2
    page.locator("#swKind button[data-swkind=restaurant]").click()           # 切回餐廳：顯示上次結果，不重查
    expect(page.locator("#swGoogle")).to_contain_text("這一區的 Google 高評價餐廳")
    assert len(food) == 2 and page.evaluate(labeled) == 2
    page.locator('#swKind button[data-swkind=""]').click()                     # 全部：只有甜品店
    expect(page.locator("#swGoogle")).to_be_hidden()
    assert page.evaluate(labeled) == 0 and page.evaluate(shown) >= 100


def test_food_map_without_browser_key_uses_maplibre(mocked: Page):
    page = mocked
    page.get_by_role("tab", name="美食地圖").click()
    expect(page.locator("#swGoogleBar")).to_be_hidden()
    expect(page.locator("#swMap")).not_to_have_attribute("data-fake", "google")


def test_six_top_tabs_with_sub_pages(mocked: Page):
    """上方只有 6 個分頁；找山、行程工具、我的底下用子頁切換，再點上方分頁回到上次看的子頁。"""
    page = mocked
    tabs = page.locator(".views [role=tab]:visible")
    expect(tabs).to_have_count(6)
    expect(tabs).to_have_text(["山屋名額", "找山", "美食地圖", "行程工具", "登山天氣", re.compile("^我的")])
    expect(page.locator("#subBar")).to_be_hidden()                            # 山屋名額沒有子頁
    page.get_by_role("tab", name="找山").click()
    expect(page.locator("#viewBaiyue")).to_be_visible()
    expect(page.locator("#subSeg button:visible")).to_have_text(["百岳路線", "郊山步道"])
    page.locator("#subSeg button[data-sub=trails]").click()
    expect(page.locator("#viewTrails")).to_be_visible()
    page.get_by_role("tab", name="行程工具").click()
    expect(page.locator("#subSeg button:visible")).to_have_text(["行程規劃", "GPX 估時"])
    page.get_by_role("tab", name="找山").click()
    expect(page.locator("#viewTrails")).to_be_visible()                       # 記得上次看郊山步道
    expect(page.get_by_role("tab", name="找山")).to_have_attribute("aria-selected", "true")


def test_osm_trails_load_only_when_needed(mocked: Page, api_calls: list):
    """郊山步道一打開只下載小百岳等小份資料；切到「步道」或搜尋時才下載最大的 OSM 步道。"""
    page = mocked
    open_view(page, "trails")
    expect(page.locator("#trSummary, #trCount").first).to_contain_text("小百岳")
    assert any(p == "/api/extras" for p, _ in api_calls)
    assert not any(p == "/api/osm-trails" for p, _ in api_calls)
    page.locator("#trKindSeg [data-kind=forest]").click()
    expect(page.locator("#trList tbody button[data-osm]").first).to_be_visible(timeout=30_000)
    assert any(p == "/api/osm-trails" for p, _ in api_calls)


def test_peak_sheet_links_to_weather_and_planner(mocked: Page):
    """百岳面板可以直接看這座山的天氣、用這座山排行程。"""
    page = mocked
    open_view(page, "baiyue")
    yushan = page.locator("button.peak").filter(has_text=re.compile(r"玉山(?!東|北|南|西|前)")).first
    yushan.click()
    sheet = page.locator("#peakSheet")
    sheet.get_by_role("button", name="這座山的天氣").click()
    expect(page.locator("#viewWeather")).to_be_visible()
    expect(page.locator("#wxSearch")).to_have_value("玉山")
    open_view(page, "baiyue")
    yushan.click()
    sheet.get_by_role("button", name="用這座山排行程").click()
    expect(page.locator("#viewPlan")).to_be_visible()
    expect(page.locator("#plVia")).to_contain_text("玉山", timeout=15_000)
    expect(page.locator(".plturn")).to_contain_text("還沒到「玉山」就撤退")


def test_search_boxes_behave_the_same(page: Page, server_url: str, api_calls: list):
    """天氣地圖打字就列出候選（不用按 Enter、也不會先移動地圖）；台／臺當成同一字。"""
    install_mocks(page, api_calls)
    page.route("**/api/weather", lambda r: r.fulfill(status=200, content_type="application/json",
                                                     body=json.dumps(_wx_payload(), ensure_ascii=False)))
    page.goto(server_url)
    open_wxmap(page)
    expect(page.locator("#wmLegend")).to_be_visible()
    page.locator("#wmSearch").press_sequentially("山", delay=50)
    expect(page.locator("#wmFound")).to_contain_text("找到", timeout=10_000)
    expect(page.locator("#wmFound button[data-wmi]").first).to_be_visible()
    open_view(page, "baiyue")
    page.locator("#bySearch").fill("玉山")
    n = page.locator("button.peak").count()
    assert n > 0
    page.locator("#bySearch").fill("台")
    a = page.locator("button.peak").count()
    page.locator("#bySearch").fill("臺")
    expect(page.locator("button.peak")).to_have_count(a)


def test_trail_share_link_intro_and_photos(page: Page, server_url: str, api_calls: list):
    """步道面板：分享按鈕、分享的連結直接打開那條步道、維基百科介紹與附近照片（附出處與授權）。"""
    install_mocks(page, api_calls)
    media = {"intro": {"title": "大屯山", "text": "<b>大屯山</b>位於陽明山國家公園內。", "url": "https://zh.wikipedia.org/wiki/x",
                       "source": "維基百科", "license": "CC BY-SA 4.0", "license_url": "https://creativecommons.org/licenses/by-sa/4.0/"},
             "photos": [{"thumb": "https://thumb.wikimedia.org/a.jpg", "page": "https://commons.wikimedia.org/wiki/File:a.jpg",
                         "license": "CC BY 4.0", "author": "攝影者甲", "title": "山景"}], "photo_source": "維基共享資源"}
    page.route("**/api/media*", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(media, ensure_ascii=False)))
    page.route("https://thumb.wikimedia.org/**", lambda r: r.fulfill(status=200, content_type="image/png", body=b""))
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.goto(server_url + "/#small=1")                                       # 分享的連結：直接開大屯山
    sheet = page.locator("#peakSheet")
    expect(sheet.locator("#sheetTitle")).to_have_text("大屯山", timeout=15_000)
    m = sheet.locator(".tmedia")
    expect(m).to_contain_text("<b>大屯山</b>位於陽明山")                        # 介紹當純文字
    expect(m.get_by_role("link", name="維基百科「大屯山」")).to_have_attribute("href", "https://zh.wikipedia.org/wiki/x")
    expect(m.locator("figcaption")).to_have_text("攝影者甲・CC BY 4.0")
    expect(m.locator(".tphotos a")).to_have_attribute("href", "https://commons.wikimedia.org/wiki/File:a.jpg")
    page.evaluate("delete navigator.share")                                   # 電腦版：複製連結
    sheet.get_by_role("button", name="分享").click()
    copied = page.evaluate("navigator.clipboard.readText()")
    assert copied.splitlines()[0] == "大屯山｜小百岳｜台灣登山資訊" and copied.endswith("/s/small/1")   # 標題和分享頁一樣
    page.goto(server_url + "/s/small/1")                                       # 分享頁會轉到這條步道
    expect(page.locator("#peakSheet #sheetTitle")).to_have_text("大屯山", timeout=15_000)


def test_trail_sheet_without_media_hides_section(mocked: Page):
    """查不到介紹也沒有照片：不留空白區塊；分享按鈕照樣有。"""
    page = mocked
    open_view(page, "trails")
    page.locator("#trList button.nm").first.click()
    sheet = page.locator("#peakSheet")
    expect(sheet.get_by_role("button", name="分享")).to_be_visible()
    expect(sheet.locator(".tmedia")).to_have_count(0)



def test_baiyue_sheet_has_share_and_media(mocked: Page):
    """百岳面板也有分享按鈕；分享連結打開百岳面板。"""
    page = mocked
    page.goto(page.url.split("#")[0] + "#baiyue=玉山")
    page.reload()
    sheet = page.locator("#peakSheet")
    expect(sheet.locator("#sheetTitle")).to_contain_text("玉山", timeout=15_000)
    expect(sheet.get_by_role("button", name="分享")).to_be_visible()


def test_analytics_sends_page_views(page: Page, server_url: str, api_calls: list, monkeypatch):
    """設了 GA 評估 ID：載入 gtag，切換分頁送 page_view（虛擬路徑 /app/分頁），打開步道送 view_item。"""
    from hiking_mcp import web as _web
    monkeypatch.setenv("GA_MEASUREMENT_ID", "G-TEST12345")
    _web._INDEX_CACHE.clear()
    install_mocks(page, api_calls)
    loaded = []
    page.route("https://www.googletagmanager.com/**", lambda r: (loaded.append(r.request.url),
                                                                 r.fulfill(status=200, content_type="text/javascript", body="")))
    page.goto(server_url)
    open_view(page, "trails")
    page.locator("#trList button.nm").first.click()
    events = page.evaluate("Array.from(window.dataLayer, (a) => Array.from(a))")
    _web._INDEX_CACHE.clear()
    assert loaded and "id=G-TEST12345" in loaded[0]
    views = [e[2]["page_location"] for e in events if e[0] == "event" and e[1] == "page_view"]
    assert any(v.endswith("/app/trails") for v in views)
    assert any(e[0] == "event" and e[1] == "view_item" for e in events)
    expect(page.locator("#gaNote")).to_be_visible()
