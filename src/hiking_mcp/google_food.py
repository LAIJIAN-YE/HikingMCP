"""登山口附近 Google 高評價美食：Google 評分 4.0 以上、評論 1,000 則以上。

資料：Google Places API (New) Text Search。需要環境變數 GOOGLE_MAPS_API_KEY（本機可放在 .env）；
沒有金鑰時整個功能關閉。金鑰放在 HTTP header，不放網址，也不會送到瀏覽器。

Google 的使用規定：
- 店名、評分、評論數等內容不能長期保存，所以只在記憶體裡短暫快取（減少重複查詢），不寫進硬碟。
- 顯示時要標示來源「Google Maps」，並附上每家店在 Google 地圖上的連結。
- 不畫在非 Google 的地圖上，只用清單顯示。

費用控制：評分與評論數屬於 Text Search Enterprise 計費項目（每月前 1,000 次免費），
所以只在使用者打開某個登山口的美食清單時才查，每個登山口一次請求（最多 20 家），
另外有每日查詢上限（GOOGLE_PLACES_DAILY_CAP，預設 32 次，31 天最多 992 次，在 Text Search Enterprise 每月 1,000 次的免費額度內）。
這個計數只在記憶體裡，伺服器重啟就歸零，所以只是第二道防線；真正的上限要在 Google Cloud 主控台
替 Places API (New) 的 Text Search 設每日配額，並設預算警示、限制金鑰只能用 Places API (New)。
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import time
from functools import lru_cache
from pathlib import Path

import httpx

from .timeutil import today_tw

API = "https://places.googleapis.com/v1/places:searchText"
FIELDS = ",".join(f"places.{f}" for f in (
    "id", "displayName", "rating", "userRatingCount", "formattedAddress", "googleMapsUri", "location",
    "primaryTypeDisplayName", "types"))
# 查詢種類：餐廳只要 Google 分類是餐廳的店；小吃用關鍵字找，再排除夜市、景點這類「地點」
KINDS = {
    "restaurant": {"textQuery": "餐廳", "includedType": "restaurant"},
    "snack": {"textQuery": "小吃"},
}
FOOD_TYPES = {"food", "restaurant", "meal_takeaway", "meal_delivery", "bakery", "cafe", "dessert_shop",
              "fast_food_restaurant", "chinese_restaurant", "taiwanese_restaurant", "noodle_shop"}
NOT_SHOP_TYPES = {"tourist_attraction", "market", "night_market", "shopping_mall", "park"}
MIN_RATING = 4.0
MIN_REVIEWS = 1000
RADIUS_M = 15_000      # 以登山口為中心，下山順路開車 15 分鐘左右的範圍
MAX_KM = 20.0          # locationBias 只是偏好，範圍外的結果另外濾掉
# 各種類的門檻與範圍：小吃評論本來就少，門檻放寬到 500 則；範圍縮到地圖中心約 4 公里（大約一個區），
# 用 locationRestriction 硬限制在這個方框裡，結果才不會跑到別區
RULES = {
    "restaurant": {"min_reviews": MIN_REVIEWS, "max_km": MAX_KM, "box_km": None},
    "snack": {"min_reviews": 500, "max_km": 4.5, "box_km": 4.0},
}
CACHE_TTL = 3600       # 記憶體快取 1 小時
CACHE_MAX = 500
log = logging.getLogger(__name__)


class Unavailable(Exception):
    """沒有金鑰、超過每日上限或 Google 回錯；reason 不含網址與金鑰。"""

    def __init__(self, reason: str, limited: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.limited = limited


def _setting(name: str) -> str:
    """環境變數；本機開發時也讀專案根目錄的 .env。"""
    val = os.environ.get(name, "").strip()
    env = Path(__file__).resolve().parents[2] / ".env"
    if not val and env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith(name + "="):
                val = line.split("=", 1)[1].strip()
    return val


@lru_cache(maxsize=1)
def api_key() -> str:
    """伺服器查 Places API 用的金鑰 GOOGLE_MAPS_API_KEY（不會送到瀏覽器）。啟動後只讀一次。"""
    return _setting("GOOGLE_MAPS_API_KEY")


_BROWSER_KEY = re.compile(r"AIza[0-9A-Za-z_\-]{35}")


@lru_cache(maxsize=1)
def browser_key() -> str:
    """美食地圖在瀏覽器載入 Google 地圖用的金鑰 GOOGLE_MAPS_BROWSER_KEY。

    這把金鑰會出現在網頁裡（Google 地圖本來就是這樣用），所以要另外建一把，
    在 Google Cloud 限制只能用 Maps JavaScript API、只接受本站網址（HTTP referrer），
    並設每日配額。格式不對就當作沒設定，避免把奇怪的字串塞進網頁。
    """
    key = _setting("GOOGLE_MAPS_BROWSER_KEY")
    if key and key == api_key():  # 伺服器用的金鑰不能公開在網頁上
        log.warning("GOOGLE_MAPS_BROWSER_KEY 和 GOOGLE_MAPS_API_KEY 相同，不載入 Google 地圖")
        return ""
    return key if _BROWSER_KEY.fullmatch(key) else ""


def enabled() -> bool:
    return bool(api_key())


def daily_cap() -> int:
    try:
        return max(0, int(os.environ.get("GOOGLE_PLACES_DAILY_CAP", "32")))
    except ValueError:
        return 32


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


def pick(payload: dict, lat: float, lon: float, kind: str = "restaurant") -> list[dict]:
    """Text Search 回應 → 4.0 星以上、評論數與距離符合這個種類（RULES）的店，依評分、評論數排序。"""
    rule = RULES[kind]
    out = []
    places = payload.get("places") if isinstance(payload, dict) else None
    for p in places if isinstance(places, list) else []:
        if not isinstance(p, dict):
            continue
        rating, count = p.get("rating"), p.get("userRatingCount")
        loc = p.get("location") or {}
        uri = str(p.get("googleMapsUri") or "")
        try:
            rating, count = float(rating), int(count)
            plat, plon = float(loc["latitude"]), float(loc["longitude"])
        except (TypeError, ValueError, KeyError):
            continue
        if rating < MIN_RATING or count < rule["min_reviews"] or not uri.startswith("https://"):
            continue
        types = {t for t in p.get("types") or [] if isinstance(t, str)}
        if kind == "snack" and (not types & FOOD_TYPES or types & NOT_SHOP_TYPES):
            continue  # 小吃只要賣吃的店，不要整個夜市或景點
        dist = _km(lat, lon, plat, plon)
        if dist > rule["max_km"]:
            continue
        out.append({
            "name": str((p.get("displayName") or {}).get("text") or ""),
            "type": str((p.get("primaryTypeDisplayName") or {}).get("text") or ""),
            "rating": round(rating, 1),
            "reviews": count,
            "address": str(p.get("formattedAddress") or ""),
            "url": uri,
            "lat": round(plat, 5),
            "lon": round(plon, 5),
            "dist_km": round(dist, 1),
        })
    out.sort(key=lambda x: (-x["rating"], -x["reviews"]))
    return [x for x in out if x["name"]]


class _State:
    def __init__(self) -> None:
        self.cache: dict[str, tuple[float, list[dict]]] = {}
        self.day = ""
        self.used = 0
        self.inflight: dict[str, asyncio.Task] = {}


_state = _State()


def _error_codes(r: httpx.Response) -> list[str]:
    """Google 錯誤回應裡的 status、ErrorInfo.reason、出錯欄位名（只留英數底線點，最多 5 個）。"""
    try:
        err = r.json().get("error") or {}
    except (ValueError, AttributeError):
        return []
    found = [err.get("status")]
    for d in err.get("details") or []:
        if isinstance(d, dict):
            found.append(d.get("reason"))
            found += [v.get("field") for v in d.get("fieldViolations") or [] if isinstance(v, dict)]
    ok = [c for c in found if isinstance(c, str) and 0 < len(c) <= 60 and all(ch.isalnum() or ch in "_." for ch in c)]
    return list(dict.fromkeys(ok))[:5]


def _error_message(r: httpx.Response, key: str) -> str:
    """Google 錯誤說明：遮掉金鑰、任何 AIza 開頭的字串和網址，只留一行、最多 200 字。"""
    try:
        msg = str((r.json().get("error") or {}).get("message") or "")
    except (ValueError, AttributeError):
        return ""
    if key:
        msg = msg.replace(key, "<key>")
    msg = re.sub(r"AIza[0-9A-Za-z_\-]+", "<key>", msg)
    msg = re.sub(r"https?://\S+", "<url>", msg)
    return " ".join(msg.split())[:200]


async def _search(key: str, lat: float, lon: float, kind: str = "restaurant") -> list[dict]:
    body = {
        **KINDS[kind],
        "minRating": MIN_RATING,
        "pageSize": 20,
        "languageCode": "zh-TW",
        "regionCode": "TW",
    }
    box = RULES[kind]["box_km"]
    if box:   # 硬限制在地圖中心附近的方框（大約一個區）
        dlat, dlon = box / 111.0, box / (111.0 * math.cos(math.radians(lat)))
        body["locationRestriction"] = {"rectangle": {"low": {"latitude": lat - dlat, "longitude": lon - dlon},
                                                     "high": {"latitude": lat + dlat, "longitude": lon + dlon}}}
    else:
        body["locationBias"] = {"circle": {"center": {"latitude": lat, "longitude": lon}, "radius": RADIUS_M}}
    headers = {"X-Goog-Api-Key": key, "X-Goog-FieldMask": FIELDS, "User-Agent": "hiking-mcp"}
    async with httpx.AsyncClient(timeout=20.0) as c:
        r = await c.post(API, json=body, headers=headers)
    if r.status_code != 200:
        # 只記狀態碼、Google 的錯誤代碼／欄位名，和遮掉金鑰與網址的錯誤說明
        log.warning("Google Places 錯誤說明：%s", _error_message(r, key))
        raise Unavailable(f"HTTP {r.status_code}" + "".join(f" {c}" for c in _error_codes(r)))
    try:
        return pick(r.json(), lat, lon, kind)
    except ValueError as e:
        raise Unavailable("格式不符") from e


def remaining() -> int:
    """今天全站還能查幾次（這個伺服器自己的計數；1 小時內查過的地點不用再算）。"""
    used = _state.used if _state.day == today_tw().isoformat() else 0
    return max(0, daily_cap() - used)


def _finished(ck: str, task: asyncio.Task) -> None:
    _state.inflight.pop(ck, None)
    if task.cancelled() or task.exception() is not None:
        _state.used = max(0, _state.used - 1)  # 沒拿到結果的查詢不算進每日上限（每個查詢只退一次）


async def nearby(lat: float, lon: float, kind: str = "restaurant") -> list[dict]:
    """附近的 Google 高評價餐廳或小吃（kind）。同一個地點、種類 1 小時內只查一次，同時間的查詢共用。"""
    key = api_key()
    if not key:
        raise Unavailable("沒有設定 GOOGLE_MAPS_API_KEY")
    if kind not in KINDS:
        raise ValueError(kind)
    ck = f"{kind}:{lat:.5f},{lon:.5f}"
    now = time.monotonic()
    hit = _state.cache.get(ck)
    if hit and now - hit[0] < CACHE_TTL:
        return hit[1]
    task = _state.inflight.get(ck)
    if task is None:
        today = today_tw().isoformat()
        if _state.day != today:
            _state.day, _state.used = today, 0
        if _state.used >= daily_cap():
            raise Unavailable("今天的查詢次數已達上限", limited=True)
        _state.used += 1
        task = asyncio.create_task(_search(key, lat, lon, kind))
        _state.inflight[ck] = task
        task.add_done_callback(lambda t: _finished(ck, t))
    try:
        result = await asyncio.shield(task)
    except (httpx.HTTPError, Unavailable) as e:
        reason = e.reason if isinstance(e, Unavailable) else type(e).__name__
        log.warning("Google Places 查詢失敗：%s", reason)
        if isinstance(e, Unavailable):
            raise
        raise Unavailable(reason) from e
    if len(_state.cache) >= CACHE_MAX:  # 先丟過期的，還太多就全清
        _state.cache = {k: v for k, v in _state.cache.items() if now - v[0] < CACHE_TTL}
        if len(_state.cache) >= CACHE_MAX:
            _state.cache.clear()
    _state.cache[ck] = (now, result)
    return result
