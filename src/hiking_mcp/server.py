"""MCP server：臺灣登山申請一站式服務網（唯讀查詢）。"""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
from dataclasses import asdict

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

import json
from importlib.resources import files

from .baiyue import load_abc, load_peaks, load_tracks, peak_tracks
from . import extras, weather
from .guide import permit_guide
from .parks import national_parks
from .notify import toast
from .schedule import key_dates, rule_for
from .timeutil import stamp, today_tw
from .progress import load_progress, normalize_code, progress_path, save_progress, summarize, user_progress_path
from .watch import WatchStore, check_all, describe
from .portal import FORESTRY_ALIASES, PARK_CABIN_PAGES, HikePortal, PortalError, resolve_park

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True, idempotentHint=True)

mcp = MCPServer(
    name="taiwan-hiking",
    title="臺灣登山申請查詢",
    version="0.1.0",
    instructions=(
        "查詢「臺灣登山申請一站式服務網」(hike.taiwan.gov.tw) 的公開資料："
        "路線開放狀態與所需許可證、國家公園山屋床位、單日往返承載量、最新公告與申請指南。"
        "所有工具都是唯讀，不會代為送出申請；請把申請連結交給使用者自行操作。"
        "回答時請註明資料來源與查詢時間，並提醒以官方網站為準。"
    ),
)

portal = HikePortal()


def _now() -> str:
    return stamp()


def _norm(s: str) -> str:
    return "".join(s.split()).lower()


@mcp.tool(annotations=READ_ONLY)
async def search_routes(
    keyword: str = "",
    agency: str = "",
    only_applicable: bool = False,
    only_open_today: bool = False,
    limit: int = 30,
) -> dict:
    """搜尋一站式服務網受理的登山路線，回傳可否申請、本日開放狀態、需要哪些許可證與難度等級。

    Args:
        keyword: 路線或山名關鍵字，例如「雪山」「嘉明湖」「南湖」「北插天山」。空白則列出全部。
        agency: 篩選管理機關，例如「雪管處」「玉管處」「太管處」「警政署入山」「自然保留區」。
        only_applicable: 只列出目前「可申請」的路線。
        only_open_today: 只列出「本日開放」的路線。
        limit: 最多回傳幾筆（預設 30）。
    """
    try:
        routes = await portal.routes()
    except PortalError as e:
        return {"error": str(e)}
    kw, ag = _norm(keyword), _norm(agency)
    hits = [
        r for r in routes
        if (not kw or kw in _norm(r.name) or kw in _norm(r.main_route))
        and (not ag or ag in _norm(r.agency))
        and (not only_applicable or r.can_apply == "可申請")
        and (not only_open_today or r.today_status == "本日開放")
    ]
    return {
        "source": "https://hike.taiwan.gov.tw/open.aspx",
        "queried_at": _now(),
        "total_matches": len(hits),
        "routes": [r.to_dict() for r in hits[: max(1, limit)]],
    }


@mcp.tool(annotations=READ_ONLY)
async def get_route_detail(route: str) -> dict:
    """查詢單一路線的詳細資訊：開放狀態、需要的許可證、官方備註、介紹與申請連結。

    Args:
        route: 路線編號（search_routes 回傳的 route_id）或完整/部分路線名稱。
    """
    try:
        routes = await portal.routes()
    except PortalError as e:
        return {"error": str(e)}
    q = route.strip()
    matches = [r for r in routes if r.route_id == q] or [r for r in routes if _norm(q) in _norm(r.name)]
    if not matches:
        return {"error": f"找不到路線「{route}」，請先用 search_routes 搜尋。"}
    if len(matches) > 1:
        return {
            "error": f"「{route}」符合 {len(matches)} 條路線，請改用 route_id 指定。",
            "candidates": [{"route_id": r.route_id, "name": r.name, "agency": r.agency} for r in matches[:20]],
        }
    r = matches[0]
    try:
        note = await portal.route_note(r.note_url)
    except Exception as e:  # 備註抓不到不影響主要結果
        note = f"（備註讀取失敗：{e}）"
    return {
        "source": "https://hike.taiwan.gov.tw/open.aspx",
        "queried_at": _now(),
        "route": r.to_dict(),
        "official_note": note,
        "next_steps": (
            "需要的許可都可在一站式服務網一次申請，系統會依路線判斷是否需要入山證。"
            "開放申請期間請用首頁的「可申請日期試算」確認。"
        ),
    }


def _is_forestry(park: str) -> bool:
    return any(a.lower() in park.lower() for a in FORESTRY_ALIASES)


@mcp.tool(annotations=READ_ONLY)
async def list_cabins(park: str) -> dict:
    """列出山屋/營地。國家公園會附平日、假日承載量（床位、營位）。

    Args:
        park: 「玉山」「雪霸」「太魯閣」，或「林業署」（天池、向陽、嘉明湖、檜谷）。
    """
    try:
        if _is_forestry(park):
            return {"park": "林業及自然保育署", "queried_at": _now(), "cabins": await portal.forestry_cabin_names()}
        cabins = await portal.cabins(park)
    except PortalError as e:
        return {"error": str(e)}
    return {
        "park": park,
        "queried_at": _now(),
        "capacity_format": "[山屋床位, 營地營位]",
        "cabins": [c.to_dict() for c in cabins],
    }


@mcp.tool(annotations=READ_ONLY)
async def get_cabin_availability(
    park: str,
    cabin: str,
    year: int | None = None,
    month: int | None = None,
    only_available: bool = False,
) -> dict:
    """查詢山屋/營地某個月份每天的名額：餘額、額滿、排隊/候補、審核中、核准。

    Args:
        park: 「玉山」「雪霸」「太魯閣」，或「林業署」（天池、向陽、嘉明湖、檜谷）。
        cabin: 山屋或營地名稱，例如「排雲山莊」「七卡山莊」「嘉明湖」「天池山莊」。
        year: 西元年，預設今年。
        month: 月份 1-12，預設本月。
        only_available: 只回傳還有餘額的日期。
    """
    today = today_tw()
    year = year or today.year
    month = month or today.month
    if not 1 <= month <= 12:
        return {"error": "month 必須介於 1 到 12。"}
    if _is_forestry(park):
        try:
            name, fdays = await portal.forestry_cabin_calendar(cabin, year, month)
        except PortalError as e:
            return {"error": str(e)}
        if only_available:
            fdays = [d for d in fdays if d["status"] == "有餘額"]
        return {
            "park": "林業及自然保育署",
            "cabin": name,
            "booking_rule": rule_for("林業署", name).summary,
            "month": f"{year}-{month:02d}",
            "queried_at": _now(),
            "legend": {"remaining": "剩餘數量", "applied": "現在申請數"},
            "days": fdays,
            "note": "未出現的日期代表尚未開放申請或該月已過。名額隨時變動，請以官網為準。",
        }
    try:
        name, days = await portal.cabin_calendar(park, cabin, year, month)
    except PortalError as e:
        return {"error": str(e)}
    if only_available:
        days = [d for d in days if d.status == "有餘額"]
    rule = rule_for(resolve_park(park), name)
    return {
        "park": park,
        "cabin": name,
        "booking_rule": rule.summary if rule else "",
        "month": f"{year}-{month:02d}",
        "queried_at": _now(),
        "legend": {
            "remaining_beds/remaining_tents": "剩餘床位/營位",
            "queued": "排隊預約（等候抽籤或遞補，備取有優先遞補權）",
            "reviewing": "審核中（已核發名額，含中籤、初審完成、待補件、待繳費等）",
            "approved": "核准入園",
        },
        "days": [d.to_dict() for d in days],
        "note": "未出現的日期代表尚未開放申請或該月已過。名額隨時變動，請以官網為準。",
    }


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False, idempotentHint=True))
def get_booking_dates(park: str, date: str, cabin: str = "") -> dict:
    """算出某個入住／入園日的申請關鍵日期：哪天開放申請、哪天抽籤、哪天截止，以及現在處於哪個階段。

    Args:
        park: 「玉山」「雪霸」「太魯閣」或「林業署」。
        date: 預定入住／入園日 YYYY-MM-DD。
        cabin: 山屋名稱（選填；檜谷山莊的規則和其他林業署山屋不同）。
    """
    name = "林業署" if _is_forestry(park) else next((p for p in PARK_CABIN_PAGES if p in park), park)
    try:
        out = key_dates(name, cabin, date)
    except ValueError:
        return {"error": "date 格式要是 YYYY-MM-DD"}
    if not out:
        return {"error": f"沒有「{park}」的申請時程資料。可用：玉山、雪霸、太魯閣、林業署"}
    return out | {"note": "依各單位申辦須知整理（2026-11），抽籤日遇假日可能順延，請以官網公告為準。"}


@mcp.tool(annotations=READ_ONLY)
async def list_day_trip_quotas() -> dict:
    """列出國家公園單日往返路線的平日/假日承載量（例如玉山前峰、玉山線單日往返）。"""
    try:
        quotas = await portal.day_trip_quotas()
    except PortalError as e:
        return {"error": str(e)}
    return {
        "source": "https://hike.taiwan.gov.tw/bed_7.aspx",
        "queried_at": _now(),
        "routes": [q.to_dict() for q in quotas],
    }


@mcp.tool(annotations=READ_ONLY)
async def get_latest_news(keyword: str = "", page: int = 1) -> dict:
    """取得一站式服務網的最新公告（封路、施工、山屋床位異動、申請規定變更等）。

    Args:
        keyword: 只回傳標題或發布單位含此關鍵字的公告，例如「封閉」「天池」「雪霸」。
        page: 第幾頁（每頁約 10 則）。
    """
    try:
        items = await portal.news(max(1, page))
    except PortalError as e:
        return {"error": str(e)}
    kw = _norm(keyword)
    if kw:
        items = [i for i in items if kw in _norm(i.title) or kw in _norm(i.publisher)]
    return {
        "source": "https://hike.taiwan.gov.tw/news_0.aspx",
        "queried_at": _now(),
        "page": page,
        "news": [i.to_dict() for i in items],
    }


@mcp.tool(annotations=READ_ONLY)
async def get_news_detail(news_id: int) -> dict:
    """讀取單則公告全文。

    Args:
        news_id: 公告編號，即公告網址 news_0_1.aspx?id= 後面的數字。
    """
    try:
        text = await portal.news_detail(news_id)
    except PortalError as e:
        return {"error": str(e)}
    return {"url": f"https://hike.taiwan.gov.tw/news_0_1.aspx?id={news_id}", "content": text[:6000]}


@mcp.tool(annotations=READ_ONLY)
async def search_baiyue(
    keyword: str = "", area: str = "", only_needs_permit: bool = False, abc: str = "", limit: int = 20
) -> dict:
    """查臺灣百岳要申請什麼、走哪條官方路線、沿線有哪些山屋（可再用 get_cabin_availability 查名額），
    以及舊制 A/B/C/C+ 難度分級。

    Args:
        keyword: 山名，例如「秀姑巒山」「北大武山」「奇萊」。空白列出全部。
        area: 路線分區，例如「南二段」「北一段」「武陵四秀」「玉山群峰」。
        only_needs_permit: 排除合歡群峰等不需申請的山。
        abc: 只列出某個難度等級：「A」「B」「C」「C+」。
        limit: 最多回傳幾座（預設 20）。
    """
    try:
        plans = await portal.baiyue()
    except PortalError as e:
        return {"error": str(e)}
    kw, ar = _norm(keyword), _norm(area)
    hits = [
        p for p in plans
        if (not kw or kw in _norm(p.name)) and (not ar or ar in _norm(p.area))
        and (not only_needs_permit or not p.no_permit)
        and (not abc or p.abc == abc.strip().upper())
    ]
    summary = {c: sum(1 for p in plans if p.coverage == c) for c in ("已對到路線", "不需申請", "未找到")}
    grading = load_abc()
    return {
        "source": "百岳清單：維基百科「台灣百岳」；路線狀態：https://hike.taiwan.gov.tw/open.aspx",
        "abc_levels": grading["levels"],
        "abc_source": grading["source"] + "。" + grading["note"],
        "queried_at": _now(),
        "coverage_of_100": summary,
        "total_matches": len(hits),
        "peaks": [p.to_dict() for p in hits[: max(1, limit)]],
        "note": "山與路線的對照是人工整理，路線開放狀態為即時資料；申請前請以官網為準。",
    }


def _progress_file(user_code: str):
    """有代碼用代碼對應的檔（和網頁「我的百岳」同一份）；沒有則用環境變數 HIKING_USER_CODE；再沒有用本機預設檔。"""
    code = user_code or os.environ.get("HIKING_USER_CODE", "")
    if not code:
        return progress_path()
    path = user_progress_path(normalize_code(code))
    if not path.exists():
        raise ValueError("找不到這組個人代碼，請到網頁「我的百岳」確認代碼")
    return path


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False, idempotentHint=True))
def get_peak_track(peak: str) -> dict:
    """查百岳的路線軌跡：經過這座山的 OSM 登山路線、距離、累積爬升／下降、最高點，以及本機 GPX 檔路徑。

    Args:
        peak: 百岳山名，例如「雪山」「北大武山」「奇萊北峰」。
    """
    meta = load_tracks()
    names = {p["name"] for p in load_peaks()}
    if peak not in names:
        return {"error": f"不是百岳：{peak}"}
    hits = peak_tracks(peak, meta)
    base = files("hiking_mcp").joinpath("data/tracks")
    coords = json.loads(files("hiking_mcp").joinpath("data/peak_coords.json").read_text(encoding="utf-8")) \
        if files("hiking_mcp").joinpath("data/peak_coords.json").is_file() else {}
    approach = extras.baiyue_approach()
    return {
        "peak": peak,
        "summit": coords.get(peak),
        # 從登山口到山頂的完整路線（多段 OSM 路線接起來），時間以這個為準
        "from_trailhead": approach["peaks"].get(peak),
        "from_trailhead_note": approach["note"],
        "tracks": [h | {"gpx_path": str(base.joinpath(h["file"])),
                        "osm_url": f"https://www.openstreetmap.org/relation/{h['osm_id']}"} for h in hits],
        "source": meta.get("source", ""),
        "note": meta.get("note", "") + ("" if hits else " 這座山目前在 OSM 上沒有對應的登山路線關係。"),
    }


@mcp.tool(annotations=READ_ONLY)
async def get_my_baiyue_progress(suggestions: int = 3, user_code: str = "") -> dict:
    """讀取使用者記錄的百岳進度，回傳完成度、各分區進度與下一座建議。

    Args:
        suggestions: 要推薦幾座（預設 3）。
        user_code: 網頁「我的百岳」顯示的個人代碼（例如 K7QM-3XRP-9TWD）。留空時使用本機預設進度。
    """
    try:
        path = _progress_file(user_code)
    except ValueError as e:
        return {"error": str(e)}
    climbed = load_progress(path)
    try:
        summary = summarize(await portal.baiyue(), climbed, top=max(1, suggestions))
    except PortalError as e:
        return {"climbed": climbed, "error": str(e)}
    return {"climbed": climbed, **summary}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
def mark_baiyue_climbed(peak: str, date: str = "", climbed: bool = True, user_code: str = "") -> dict:
    """在使用者的百岳進度裡記錄（或取消）爬過某座山。

    Args:
        peak: 百岳山名，例如「雪山」「玉山東峰」。
        date: 登頂日期 YYYY-MM-DD，可留空。
        climbed: True 表示記為已爬；False 表示取消記錄。
        user_code: 網頁「我的百岳」顯示的個人代碼。留空時使用本機預設進度。
    """
    try:
        path = _progress_file(user_code)
        progress = load_progress(path)
        if climbed:
            progress[peak] = {"date": date}
        else:
            progress.pop(peak, None)
        progress = save_progress(progress, path)
    except ValueError as e:
        return {"error": str(e)}
    return {"ok": True, "done": len(progress), "total": 100, "climbed": progress}


LOCAL_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)


@mcp.tool(annotations=LOCAL_WRITE)
async def add_vacancy_watch(park: str, cabin: str, dates: list[str], need: int = 1, kind: str = "any") -> dict:
    """設定缺額通知：指定山屋與日期，空位（扣掉排隊人數後）夠時跳出 Windows 通知。
    只是本機提醒，不會代為申請。設定後會立刻檢查一次。
    通知要靠 hiking-web 網頁伺服器開著，或用 hiking-watch 指令／工作排程器定時檢查。

    Args:
        park: 「玉山」「雪霸」「太魯閣」或「林業署」。
        cabin: 山屋或營地名稱，例如「排雲山莊」「嘉明湖」。
        dates: 要盯的日期（YYYY-MM-DD），最多 31 天。
        need: 需要幾個位子（隊伍人數）。
        kind: "any"（床位或營位合計）、"beds"（只算床位）、"tents"（只算營位）。
    """
    try:
        store = WatchStore()
        w = store.add(park, cabin, dates, need, kind)
        events = await check_all(store, portal)
    except (ValueError, PortalError) as e:
        return {"error": str(e)}
    for ev in events:
        toast(*describe(ev), ev.url)
    w = next(x for x in store.watches if x.id == w.id)
    return {"created": asdict(w), "available_now": [asdict(e) for e in events]}


@mcp.tool(annotations=READ_ONLY)
def list_vacancy_watches() -> dict:
    """列出目前的缺額通知、上次檢查結果與最近的通知紀錄。"""
    store = WatchStore()
    return {
        "watches": [asdict(w) | {"active_dates": w.active_dates()} for w in store.watches],
        "recent_events": [asdict(e) for e in store.events[-20:]],
        "file": str(store.path),
    }


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
def remove_vacancy_watch(watch_id: str) -> dict:
    """刪除一個缺額通知。

    Args:
        watch_id: list_vacancy_watches 回傳的 id。
    """
    store = WatchStore()
    return {"removed": store.remove(watch_id), "remaining": len(store.watches)}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True))
async def check_vacancy_watches() -> dict:
    """立刻檢查所有缺額通知，有新空位就跳出 Windows 通知並回傳。"""
    store = WatchStore()
    if not store.watches:
        return {"message": "目前沒有缺額通知。"}
    events = await check_all(store, portal)
    for ev in events:
        toast(*describe(ev), ev.url)
    return {
        "new_events": [asdict(e) for e in events],
        "watches": [{"id": w.id, "cabin": w.cabin, "last_result": w.last_result, "last_error": w.last_error} for w in store.watches],
    }


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False, idempotentHint=True))
def search_small_baiyue(keyword: str = "", county: str = "", limit: int = 20) -> dict:
    """查臺灣小百岳（教育部體育署選定的 100 座郊山）：編號、標高、所在縣市、山頂座標，
    以及由 OpenStreetMap 路網算出的登頂路線（最近車道 → 山頂）距離、爬升與 GPX 下載路徑（網頁 /tracks/<file>）。
    小百岳都不需入園／入山申請。

    Args:
        keyword: 山名或別名，例如「大屯山」「鳶山」。空白列出全部。
        county: 縣市，例如「新北市」「台中」。
        limit: 最多回傳幾座（預設 20）。
    """
    data = extras.small100()
    hits = extras.search_small(keyword, county)
    return {
        "source": data["source"],
        "total_matches": len(hits),
        "peaks": hits[: max(1, limit)],
        "tracks_source": data["tracks_source"],
        "note": "小百岳不需申請。" + data["tracks_note"],
    }


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False, idempotentHint=True))
def search_popular_trails(
    keyword: str = "", county: str = "", max_level: int = 6, national_only: bool = False, limit: int = 20
) -> dict:
    """查林業保育署管理的自然步道與國家步道（大眾登山健行路線）：長度、海拔、步道分級 1–6、
    鋪面、所需時間、最佳季節、登山口 Google 地圖連結。

    Args:
        keyword: 步道名或系統，例如「加里山」「淡蘭」「合歡山」。
        county: 縣市或鄉鎮，例如「宜蘭」「南投縣仁愛鄉」。
        max_level: 只列出「體力等級」不超過此值的步道（1 輕鬆～6 很困難，依距離與爬升計算），親子可設 2。
            林業署官方分級（difficulty，含高海拔與路況）另外附在每條步道。
        national_only: 只列國家步道。
        limit: 最多回傳幾條（預設 20）。
    """
    data = extras.forest_trails()
    hits = extras.search_trails(keyword, county, max_level, national_only)
    return {
        "source": data["source"],
        "levels": data["levels"],
        "effort_scale": data["effort_scale"],
        "effort_note": "體力等級 = 距離（公里）＋ 上升（公尺）÷100；爬升為最高海拔減登山口海拔的估計。高海拔（3000 公尺以上）另外標示。",
        "total_matches": len(hits),
        "trails": hits[: max(1, limit)],
        "note": data["note"],
    }


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False, idempotentHint=True))
def search_more_trails(keyword: str = "", county: str = "", max_level: int = 6, limit: int = 20) -> dict:
    """查 OpenStreetMap 上全台具名的步道、古道、登山路線（林業署步道以外的大眾路線，約上千條），
    也包含郊山縱走（例如三員縱走、高島縱走、大屯連峰；traverse=true，單程或 O 型，peaks 為依序經過的山頭）：
    長度、上升下降、最高海拔、體力等級、時間（一般步道為來回、縱走為單程／一圈）、登山口導航與 GPX。

    Args:
        keyword: 步道名稱，例如「皇帝殿」「鳶山」「淡蘭」「縱走」。
        county: 縣市（依最近的已知地點估算），例如「新北」「臺中」。
        max_level: 只列體力等級不超過此值的（1 輕鬆～6 很困難）。
        limit: 最多回傳幾條（預設 20）。
    """
    data = extras.osm_trails()
    hits = extras.search_osm_trails(keyword, county, max_level)
    return {"source": data["source"], "total_matches": len(hits), "trails": hits[: max(1, limit)], "note": data["note"]}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False, idempotentHint=True))
def search_desserts(keyword: str = "", county: str = "", kind: str = "", limit: int = 20) -> dict:
    """查台灣本島（不含離島）的冰品、豆花、傳統甜品店（OpenStreetMap 標記）：名稱、類型、縣市、營業時間、Google 地圖導航。

    Args:
        keyword: 店名關鍵字，例如「豆花」「冰果室」。
        county: 縣市，例如「臺南」「花蓮縣」。
        kind: 類型：douhua（豆花）、shaved（剉冰／雪花冰）、icecream（冰淇淋）、sweet（傳統甜品，芋圓、仙草、愛玉等）。
        limit: 最多回傳幾家（預設 20）。
    """
    data = extras.desserts()
    hits = extras.search_desserts(keyword, county, kind)
    return {"source": data["source"], "kinds": data["kinds"], "total_matches": len(hits),
            "shops": hits[: max(1, limit)], "note": data["note"]}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False, idempotentHint=True))
def search_mid_peaks(keyword: str = "", county: str = "", min_elevation_m: int = 1000, max_elevation_m: int = 3000,
                     max_level: int = 6, with_route_only: bool = False, limit: int = 20) -> dict:
    """查臺灣中級山（海拔 1,000～2,999 公尺、OSM 上有名稱與標高的山頭，不含小百岳與百岳）：
    標高、縣市，以及由 OpenStreetMap 路網算出的登頂路線（距離、上升／下降、體力等級、預估時間、登山口導航與 GPX）。

    中級山路跡常不明顯、需要讀圖與探勘經驗；回答時提醒使用者搭配正式地圖與最新記錄，並注意天候。

    Args:
        keyword: 山名，例如「鳥嘴山」「那結山」。
        county: 縣市，例如「新竹縣」「宜蘭」。
        min_elevation_m: 最低標高（公尺）。
        max_elevation_m: 最高標高（公尺，不含）。
        max_level: 只列體力等級不超過此值的路線（1～6，6 表示不限）。
        with_route_only: 只列有算出登頂路線的山。
        limit: 最多回傳幾座（預設 20）。
    """
    data = extras.mid_peaks()
    hits = extras.search_mid_peaks(keyword, county, min_elevation_m, max_elevation_m, max_level, with_route_only)
    return {"source": data["source"], "total_matches": len(hits), "peaks": hits[: max(1, min(limit, 100))], "note": data["note"]}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False, idempotentHint=True))
def search_hot_springs(keyword: str = "", county: str = "", wild_only: bool = True, limit: int = 20) -> dict:
    """查臺灣的野溪溫泉（與溫泉區）位置，以及由 OpenStreetMap 路網算出的步行路線：
    距離、下切／爬升、體力等級、預估時間、登山口導航與 GPX。

    野溪溫泉常因颱風、豪雨、落石、林道中斷、私有地或保護區而封閉；資料只是群眾標記，
    回答時務必提醒使用者出發前查當地公告、注意溪水暴漲。

    Args:
        keyword: 溫泉名稱，例如「栗松」「四重溪」。
        county: 縣市（依最近的已知地點估算），例如「臺東」「宜蘭」。
        wild_only: 只列野溪溫泉（排除開發過的溫泉區、浴室）。
        limit: 最多回傳幾處（預設 20）。
    """
    data = extras.hot_springs()
    hits = extras.search_hot_springs(keyword, county, wild_only)
    return {
        "source": data["source"],
        "total_matches": len(hits),
        "springs": hits[: max(1, limit)],
        "note": data["note"],
        "safety": "雨季與颱風後溪水暴漲、落石頻繁；請勿單獨前往，避開午後雷陣雨，並確認沒有封閉或禁止進入的公告。",
    }


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False, idempotentHint=True))
def estimate_hiking_time(
    gpx_text: str = "", distance_km: float = 0, ascent_m: float = 0, descent_m: float = 0, pace_factor: float = 1.0
) -> dict:
    """估算登山行程時間（不含休息）。可以給 GPX 內容，或直接給距離與上升／下降。

    用公開的 DIN 33466 健行時間公式（水平 4 km/h、上升 300 m/h、下降 500 m/h），另附 Tobler 健行函數的結果。
    GPX 若有時間戳記（別人或自己的實際紀錄），會算出實際移動時間與速度係數（實際 ÷ 公式），
    可以把這個係數當作 pace_factor，套用到其他路線。上河時間是上河文化的著作，這裡不使用。

    Args:
        gpx_text: GPX 檔的文字內容（上限 20 MB）。有給就忽略距離與爬升參數。
        distance_km: 沒有 GPX 時的路線距離（公里）。
        ascent_m: 累積上升（公尺）。
        descent_m: 累積下降（公尺）。
        pace_factor: 你的速度係數，1 = 標準，0.8 = 比標準快 20%，1.3 = 慢 30%。
    """
    from .effort import analyze_gpx, din_hours, effort

    pf = min(max(pace_factor or 1.0, 0.3), 3.0)
    if gpx_text.strip():
        try:
            r = analyze_gpx(gpx_text)
        except ValueError as e:
            return {"error": str(e)}
    else:
        if distance_km <= 0:
            return {"error": "請提供 gpx_text，或 distance_km（以及 ascent_m、descent_m）"}
        r = {"distance_km": distance_km, "ascent_m": ascent_m, "descent_m": descent_m,
             "din_h": din_hours(distance_km, ascent_m, descent_m), **(effort(distance_km, ascent_m) or {})}
    r["your_estimate_h"] = round(r["din_h"] * pf, 2)
    r["pace_factor_used"] = pf
    r["method"] = "DIN 33466：時間 = max(水平, 垂直) + min(水平, 垂直)/2；水平 = 公里/4，垂直 = 上升/300 + 下降/500（小時）"
    r["note"] = "預估不含休息與拍照；高海拔、負重、路況差時要再加時間。"
    return r


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False, idempotentHint=True))
def list_national_parks() -> dict:
    """列出臺灣所有國家公園的登山/生態保護區申請規定與管道：哪些在一站式服務網（可即時查詢），
    哪些要到管理處自己的系統（陽明山磺嘴山、墾丁南仁山/龍坑），哪些不需申請。"""
    return national_parks()


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False, idempotentHint=True))
def get_permit_guide() -> dict:
    """說明臺灣常用的登山申請（入園證、入山證、林業署山屋、自然保護區）、申請流程與官方連結。"""
    return permit_guide() | {"supported_cabin_parks": [*PARK_CABIN_PAGES, "林業署"]}


@mcp.tool(annotations=READ_ONLY)
async def get_hiking_weather(region: str = "", date: str = "", kind: str = "", county: str = "") -> dict:
    """百岳山區、小百岳、中級山未來 7 天的登山天氣評分：哪一天、哪裡比較適合爬山。

    每天 0～100 分，level 為 good（適合）、fair（普通）、poor（不建議），並附扣分原因。
    前三天累積雨量太多、陣風太強或行走時段雨量太大，會直接判為不建議（veto）。
    只看 05:00–14:00 行走時段。百岳以山區最高點估算；小百岳每座山各自估算；
    中級山依「縣市 × 500 m 海拔帶」分組，每組以一座代表山估算。

    Args:
        region: 山區或山名關鍵字，例如「玉山」「合歡」「南二段」「大屯山」；留空不限。
        date: 指定日期 YYYY-MM-DD 時，回傳該日依分數排名；留空時回傳每個地點最佳的 3 天。
        kind: baiyue（百岳山區）、small（小百岳）、mid（中級山）；留空三種都查。
        county: 縣市，例如「新北市」「臺中」「花蓮」；百岳山區跨縣市，不適用。

    回答時請註明這只是參考，出發前要看中央氣象署最新預報與警特報。
    """
    if date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        return {"error": "date 格式要是 YYYY-MM-DD"}
    if kind and kind not in weather.KINDS:
        return {"error": "kind 只能是 baiyue、small、mid 或留空"}
    try:
        data = await weather.outlook()
    except Exception as e:
        return {"error": f"天氣預報暫時取不到：{type(e).__name__}"}
    return {"source": data["source"], "updated": data["updated"], "note": data["note"],
            **weather.pick(data, region, date, kind, county)}


def main() -> None:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    mcp.run("stdio")


if __name__ == "__main__":
    main()
