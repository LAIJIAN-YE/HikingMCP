"""我的百岳：進度存檔與推薦（離線）。"""

from pathlib import Path

import pytest

from hiking_mcp import parsers as p
from hiking_mcp.baiyue import GROUP_RULES, PEAK_RULES, plan_peaks
from hiking_mcp.progress import load_progress, save_progress, summarize

FX = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def plans():
    routes = p.parse_routes((FX / "open_all.html").read_text(encoding="utf-8"))
    cabins: dict[str, list[str]] = {}
    for rules in (GROUP_RULES, PEAK_RULES):
        for rule in rules.values():
            for park, names in rule.cabins:
                cabins.setdefault(park, []).extend(names)
    return plan_peaks(routes, cabins)


def test_save_and_load_roundtrip(tmp_path):
    f = tmp_path / "p.json"
    assert load_progress(f) == {}
    save_progress({"雪山": {"date": "2025-10-01"}, "玉山": {}}, f)
    assert load_progress(f) == {"雪山": {"date": "2025-10-01"}, "玉山": {"date": ""}}


def test_save_rejects_unknown_peak_and_bad_date(tmp_path):
    f = tmp_path / "p.json"
    with pytest.raises(ValueError, match="不是百岳"):
        save_progress({"陽明山": {}}, f)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        save_progress({"雪山": {"date": "2025/10/01"}}, f)
    assert not f.exists()


def test_corrupt_file_reads_as_empty(tmp_path):
    f = tmp_path / "p.json"
    f.write_text("{not json", encoding="utf-8")
    assert load_progress(f) == {}


def test_summary_counts_and_areas(plans):
    s = summarize(plans, {"雪山": {"date": ""}, "雪山東峰": {"date": ""}, "玉山": {"date": ""}})
    assert s["done"] == 3 and s["total"] == 100 and s["percent"] == 3.0
    assert s["highest"] == "玉山"
    areas = {a["area"]: a for a in s["areas"]}
    assert areas["雪東線"] == {"area": "雪東線", "done": 2, "total": 2}
    assert areas["玉山群峰"]["done"] == 1
    # 完成度高的分區排前面
    assert s["areas"][0]["area"] == "雪東線"


def test_suggestions_skip_climbed_and_unmapped(plans):
    s = summarize(plans, {"玉山": {"date": ""}}, top=100)
    names = [x["name"] for x in s["suggestions"]]
    assert "玉山" not in names
    assert "白姑大山" not in names  # 找不到申請路線的不推薦
    assert len(names) == 98


def test_suggestions_prefer_started_area(plans):
    # 已經爬了玉山群峰 3 座，下一座應優先推薦同分區
    s = summarize(plans, {n: {"date": ""} for n in ("玉山", "玉山北峰", "玉山東峰")}, top=3)
    assert s["suggestions"][0]["area"] == "玉山群峰"
    assert any("順路補齊" in r for r in s["suggestions"][0]["reasons"])


def test_empty_progress_still_suggests(plans):
    s = summarize(plans, {})
    assert s["done"] == 0 and len(s["suggestions"]) == 3 and s["highest"] == ""
