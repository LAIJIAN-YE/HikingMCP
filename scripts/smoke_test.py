"""端對端煙霧測試：用 MCP stdio 啟動 server，對線上網站呼叫每個工具。

執行：.venv\\Scripts\\python.exe scripts\\smoke_test.py
"""

import asyncio
import datetime as dt
import json
import sys
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.stdout.reconfigure(encoding="utf-8")


def show(name: str, result) -> dict:
    data = result.structured_content or json.loads(result.content[0].text)
    data = data.get("result", data) if isinstance(data, dict) else data
    print(f"\n=== {name}  is_error={result.is_error}")
    print(json.dumps(data, ensure_ascii=False, indent=1)[:1500])
    return data


async def main() -> None:
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "hiking_mcp.server"], cwd=str(ROOT)
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as s:
        await s.initialize()
        tools = await s.list_tools()
        print("tools:", [t.name for t in tools.tools])

        r = show("search_routes 雪山", await s.call_tool("search_routes", {"keyword": "雪山", "limit": 5}))
        assert r["total_matches"] > 0
        show("search_routes 嘉明湖", await s.call_tool("search_routes", {"keyword": "嘉明湖"}))
        show("get_route_detail 99", await s.call_tool("get_route_detail", {"route": "99"}))
        show("list_cabins 雪霸", await s.call_tool("list_cabins", {"park": "雪霸"}))
        nxt = (dt.date.today().replace(day=1) + dt.timedelta(days=32))
        r = show(
            "get_cabin_availability 排雲山莊",
            await s.call_tool(
                "get_cabin_availability",
                {"park": "玉山", "cabin": "排雲山莊", "year": nxt.year, "month": nxt.month},
            ),
        )
        assert r.get("days"), r
        show("list_day_trip_quotas", await s.call_tool("list_day_trip_quotas", {}))
        news = show("get_latest_news", await s.call_tool("get_latest_news", {}))
        nid = int(news["news"][0]["url"].split("id=")[1])
        show("get_news_detail", await s.call_tool("get_news_detail", {"news_id": nid}))
        show("get_permit_guide", await s.call_tool("get_permit_guide", {}))
        r = show("search_small_baiyue 大屯山", await s.call_tool("search_small_baiyue", {"keyword": "大屯山"}))
        assert r["total_matches"] == 1
        r = show("search_popular_trails 宜蘭", await s.call_tool("search_popular_trails", {"county": "宜蘭", "max_level": 2, "limit": 3}))
        assert r["total_matches"] > 0
        r = show("list_national_parks", await s.call_tool("list_national_parks", {}))
        assert len(r["national_parks"]) >= 6
        show("list_cabins 林業署", await s.call_tool("list_cabins", {"park": "林業署"}))
        r = show(
            "get_cabin_availability 嘉明湖",
            await s.call_tool(
                "get_cabin_availability",
                {"park": "林業署", "cabin": "嘉明湖", "year": nxt.year, "month": nxt.month, "only_available": True},
            ),
        )
        assert r.get("days"), r
        r = show(
            "get_cabin_availability 雪霸七卡",
            await s.call_tool("get_cabin_availability", {"park": "雪霸", "cabin": "七卡山莊", "year": nxt.year, "month": nxt.month}),
        )
        assert r.get("days"), r
        r = show("search_baiyue 南二段", await s.call_tool("search_baiyue", {"area": "南二段", "limit": 2}))
        assert r["coverage_of_100"]["已對到路線"] >= 90, r
        r = show("mark_baiyue_climbed 雪山", await s.call_tool("mark_baiyue_climbed", {"peak": "雪山", "date": "2025-10-01"}))
        assert r.get("ok"), r
        r = show("get_my_baiyue_progress", await s.call_tool("get_my_baiyue_progress", {}))
        assert r["done"] == 1 and r["suggestions"], r
        show("mark_baiyue_climbed 取消", await s.call_tool("mark_baiyue_climbed", {"peak": "雪山", "climbed": False}))
        show("錯誤處理：不是百岳", await s.call_tool("mark_baiyue_climbed", {"peak": "陽明山"}))

        r = show("get_booking_dates 排雲", await s.call_tool(
            "get_booking_dates", {"park": "玉山", "cabin": "排雲山莊", "date": "2027-01-15"}))
        assert r["lottery"] == "2026-12-15" and r["opens"] == "2026-11-15", r
        r = show("get_peak_track 雪山", await s.call_tool("get_peak_track", {"peak": "雪山"}))
        assert r["tracks"] and r["tracks"][0]["gpx_path"].endswith(".gpx"), r
        r = show("get_peak_track 不是百岳", await s.call_tool("get_peak_track", {"peak": "陽明山"}))
        assert "error" in r, r

        # 缺額通知：新增 → 列出 → 檢查 → 刪除（run_all_tests.ps1 會把通知檔指到暫存位置）
        day = (dt.date.today() + dt.timedelta(days=10)).isoformat()
        r = show("add_vacancy_watch", await s.call_tool(
            "add_vacancy_watch", {"park": "雪霸", "cabin": "七卡山莊", "dates": [day], "need": 1}))
        assert "created" in r, r
        wid = r["created"]["id"]
        r = show("list_vacancy_watches", await s.call_tool("list_vacancy_watches", {}))
        assert any(w["id"] == wid for w in r["watches"]), r
        show("check_vacancy_watches", await s.call_tool("check_vacancy_watches", {}))
        r = show("remove_vacancy_watch", await s.call_tool("remove_vacancy_watch", {"watch_id": wid}))
        assert r["removed"], r
        r = show("錯誤處理：日期格式", await s.call_tool(
            "add_vacancy_watch", {"park": "玉山", "cabin": "排雲山莊", "dates": ["12/3"]}))
        assert "error" in r, r
        show("錯誤處理：不存在的國家公園", await s.call_tool("list_cabins", {"park": "合歡山"}))


if __name__ == "__main__":
    asyncio.run(main())
