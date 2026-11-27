"""申請時程：關鍵日期計算（依各單位申辦須知）。"""

import datetime as dt

from hiking_mcp.schedule import key_dates, months_before, rule_for


def test_months_before_follows_sheipa_example():
    # 雪霸說明：11/1 行程 → 9/1 開放；4/29 → 2/29（沒有 2/29 時為 3/1）
    assert months_before(dt.date(2026, 11, 1), 2) == dt.date(2026, 9, 1)
    assert months_before(dt.date(2027, 4, 29), 2) == dt.date(2027, 3, 1)
    assert months_before(dt.date(2028, 4, 29), 2) == dt.date(2028, 2, 29)  # 閏年
    assert months_before(dt.date(2027, 1, 15), 2) == dt.date(2026, 11, 15)  # 跨年
    assert months_before(dt.date(2027, 3, 31), 1) == dt.date(2027, 3, 1)    # 2/31 不存在


def test_yushan_lottery_one_month_before():
    k = key_dates("玉山", "排雲山莊", "2027-01-15")
    assert k["opens"] == "2026-11-15"
    assert k["lottery"] == "2026-12-15"
    assert k["closes"] == "2027-01-10"
    assert k["rule"]["lottery_time"] == "15:00"


def test_sheipa_and_taroko_have_no_lottery():
    for park in ("雪霸", "太魯閣"):
        k = key_dates(park, "", "2027-01-15")
        assert "lottery" not in k
        assert k["opens"] == "2026-11-15" and k["closes"] == "2027-01-10"
    assert key_dates("雪霸", "", "2027-01-15")["rule"]["close_time"] == "23:00"


def test_forestry_60_days_and_30_day_lottery():
    k = key_dates("林業署", "嘉明湖山屋/營地", "2027-01-15")
    assert k["opens"] == "2026-11-16"   # 前 60 天
    assert k["lottery"] == "2026-12-16"  # 前 30 天
    assert k["closes"] == "2027-01-10"


def test_kuaigu_has_its_own_rule():
    assert rule_for("林業署", "檜谷山莊/營地").lottery_time == "15:30"
    k = key_dates("林業署", "檜谷山莊/營地", "2027-01-15")
    assert k["lottery"] == "2026-12-16" and "opens" not in k


def test_phase():
    from hiking_mcp.timeutil import today_tw

    today = today_tw()
    far = (today + dt.timedelta(days=200)).isoformat()
    assert key_dates("玉山", "", far)["phase"] == "尚未開放申請"
    soon = (today + dt.timedelta(days=2)).isoformat()
    assert key_dates("玉山", "", soon)["phase"] == "已截止申請"
    mid = (today + dt.timedelta(days=45)).isoformat()
    assert key_dates("林業署", "", mid)["phase"] == "可申請，等待抽籤"
    late = (today + dt.timedelta(days=15)).isoformat()
    assert key_dates("林業署", "", late)["phase"] == "已抽籤，現在是候補／遞補階段"
    assert key_dates("雪霸", "", mid)["phase"] == "可申請"


def test_unknown_park():
    assert key_dates("陽明山", "", "2027-01-01") == {}
