"""用 tests/fixtures 裡存下的真實頁面測試解析器（不連網）。"""

from pathlib import Path

from hiking_mcp import parsers as p

FX = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return (FX / name).read_text(encoding="utf-8")


def test_parse_routes_all():
    routes = p.parse_routes(load("open_all.html"))
    assert len(routes) > 400
    agencies = {r.agency for r in routes}
    assert {"雪管處", "玉管處", "太管處"} <= agencies
    assert all(r.can_apply in {"可申請", "不可申請"} for r in routes)
    assert all(r.today_status in {"本日開放", "本日關閉"} for r in routes)


def test_parse_routes_permits_and_links():
    routes = {r.route_id: r for r in p.parse_routes(load("open_all.html"))}
    snow = routes["99"]  # (3級) 雪山主峰(多日行程)
    assert "雪山主峰" in snow.name
    assert snow.agency == "雪管處"
    assert "入園許可證（國家公園）" in snow.required_permits
    assert snow.level == "第3級"
    assert snow.intro_url.endswith("information_1.aspx?c_id=99")
    assert "linenote.aspx" in snow.note_url
    # 南湖大山線需要入園證 + 入山證
    nanhu = routes["667"]
    assert "入山許可證（警政署）" in nanhu.required_permits


def test_parse_route_note():
    assert p.parse_route_note(load("linenote.html")) == "無"


def test_parse_news():
    items = p.parse_news(load("news_0.html"))
    assert len(items) >= 5
    first = items[0]
    assert first.date and first.date[:4].isdigit()
    assert first.publisher
    assert "news_0_1.aspx?id=" in first.url
    assert "[置頂]" not in first.title
    assert any(i.pinned for i in items)


def test_parse_cabin_list():
    cabins = p.parse_cabin_list(load("bed_6.html"))
    names = [c.name for c in cabins]
    assert "排雲山莊" in names
    paiyun = cabins[names.index("排雲山莊")]
    assert paiyun.weekday_capacity == ["136", "0"]
    assert paiyun.postback_target.endswith("$name")


def test_parse_cabin_calendar():
    html = load("bed_6_calendar_2027_01.html")
    assert p.selected_year_month(html) == (2027, 1)
    days = p.parse_cabin_calendar(html)
    assert days and all(d.date.startswith("2027-01") for d in days)
    first = days[0]
    assert first.status in {"有餘額", "額滿"}
    assert first.queued is not None and first.approved is not None
    if first.status == "有餘額":
        assert first.remaining_beds is not None


def test_parse_day_trip_quotas():
    quotas = p.parse_day_trip_quotas(load("bed_7.html"))
    names = [q.name for q in quotas]
    assert "玉山前峰單日往返" in names
    assert quotas[names.index("玉山前峰單日往返")].weekday_capacity == "100"
