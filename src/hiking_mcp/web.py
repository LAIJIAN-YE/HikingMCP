"""山屋名額網頁：本機執行的小型網站，後端代查一站式服務網（瀏覽器無法直接跨站讀取官網）。

執行：hiking-web（預設 http://127.0.0.1:8765）
"""

from __future__ import annotations

import argparse
import asyncio
import base64
from functools import lru_cache
import contextlib
import hashlib
import re
import datetime as dt
from collections import deque
from dataclasses import asdict
import ipaddress
import json
from urllib.parse import quote
import html
import logging
import os
import sys
import time
from importlib.resources import files
from pathlib import Path

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import RedirectResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from .portal import PARK_CABIN_PAGES, HikePortal, PortalError, _TTLCache
from . import baiyue as baiyue_rules
from . import extras, google_food, media, seo_pages, seo_topics, weather
from .baiyue import load_tracks
from .notify import toast
from .schedule import CABIN_RULES, RULES
from .timeutil import now_tw, stamp, today_tw
from .progress import create_user, load_progress, load_small_progress, normalize_code, save_progress, summarize, user_progress_path
from .watch import DEFAULT_INTERVAL, MIN_INTERVAL, WatchStore, check_all, describe

PARKS = [*PARK_CABIN_PAGES, "林業署"]
WORKERS = 4  # 同時對官網發出的查詢數上限，避免造成對方負擔
QUEUE_TIMEOUT = 45.0  # 等太久就回 503，不讓請求無限排隊
MAX_BODY = 16 * 1024  # PUT /api/progress 的請求大小上限

# 每個 worker 用自己的連線（各自的 ASP.NET session cookie），但共用同一份快取
_cache = _TTLCache()
_shared = HikePortal(cache=_cache)  # 清單類查詢共用
_pool: asyncio.Queue[HikePortal] | None = None


async def _portal_pool() -> asyncio.Queue[HikePortal]:
    global _pool
    if _pool is None:
        _pool = asyncio.Queue()
        for _ in range(WORKERS):
            _pool.put_nowait(HikePortal(cache=_cache))
    return _pool


# 美食地圖：MapLibre GL 固定版本（前端另用 SRI 驗證檔案沒被竄改），圖磚用 OpenFreeMap（免金鑰、需標示出處）
MAPLIBRE_BASE = "https://cdn.jsdelivr.net/npm/maplibre-gl@4.7.1/dist/"
TILES = "https://tiles.openfreemap.org"


# 美食地圖用 Google 地圖時才加上的網域（Google Maps JavaScript API 的 CSP 說明）
# script-src 加上 'strict-dynamic'：新版瀏覽器只信任由頁面內（雜湊驗證過的）程式載入的腳本，忽略網域清單；
# 網域只留給不支援 'strict-dynamic' 的舊瀏覽器，而且只列 Google 地圖實際用到的兩個
GMAPS_SCRIPT = "'strict-dynamic' https://maps.googleapis.com https://maps.gstatic.com"
GMAPS_IMG = "https://*.googleapis.com https://*.gstatic.com https://*.google.com https://*.googleusercontent.com"
GMAPS_CONNECT = "https://*.googleapis.com https://*.google.com https://*.gstatic.com"


# Google Analytics 4：有設定評估 ID（GA_MEASUREMENT_ID）時才載入，CSP 也才放行這些網域
GA_SCRIPT = "https://www.googletagmanager.com"
GA_CONNECT = "https://*.google-analytics.com https://*.analytics.google.com https://*.googletagmanager.com"
GA_IMG = "https://*.google-analytics.com https://*.googletagmanager.com"
_GA_ID = re.compile(r"G-[A-Z0-9]{4,16}")


def ga_id() -> str:
    """GA4 評估 ID（公開的識別碼，不是祕密）；格式不對就當作沒設定。"""
    v = os.environ.get("GA_MEASUREMENT_ID", "").strip()
    return v if _GA_ID.fullmatch(v) else ""


def _csp_for(html: str, google_maps: bool = False, ga: bool = False) -> str:
    """只允許頁面裡這段內嵌程式（以 SHA-256 雜湊指定），其餘一律不准執行。"""
    hashes = " ".join(
        "'sha256-" + base64.b64encode(hashlib.sha256(m.encode("utf-8")).digest()).decode() + "'"
        for m in re.findall(r"<script>(.*?)</script>", html, flags=re.S)
    )
    g = google_maps
    return (
        "default-src 'self'; "
        f"script-src {hashes} {MAPLIBRE_BASE}maplibre-gl.js{' ' + GMAPS_SCRIPT if g else ''}{' ' + GA_SCRIPT if ga else ''}; "
        f"style-src 'self' 'unsafe-inline' https://fonts.googleapis.com {MAPLIBRE_BASE}maplibre-gl.css; "
        "font-src https://fonts.gstatic.com; "
        f"img-src 'self' data: blob: {TILES} https://upload.wikimedia.org https://thumb.wikimedia.org{' ' + GMAPS_IMG if g else ''}{' ' + GA_IMG if ga else ''}; "
        f"connect-src 'self' {TILES}{' ' + GMAPS_CONNECT if g else ''}{' ' + GA_CONNECT if ga else ''}; "
        f"worker-src blob:; frame-src {'https://*.google.com' if g else chr(39) + 'none' + chr(39)}; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
    )


_DATA_VERSION: str | None = None


# 靜態 API（/api/extras 等）回傳格式的版本：拆分或改欄位時加一，讓瀏覽器不要用到舊格式的快取
PAYLOAD_FORMAT = "2"


def data_version() -> str:
    """靜態資料（data/*.json）的版本：內容雜湊。前端用它當 ?v=，重新部署後瀏覽器快取就會換新。"""
    global _DATA_VERSION
    if _DATA_VERSION is None:
        h = hashlib.sha256(PAYLOAD_FORMAT.encode())  # 靜態 API 的格式改了也要換版
        for name in ("small100.json", "small_tracks.json", "forest_trails.json", "en_names.json", "tracks.json", "hotsprings.json", "poi.json", "osm_trails.json", "traverses.json", "forest_tracks.json", "baiyue_approach.json", "planner.json", "desserts.json", "mid_peaks.json", "trail_dupes.json"):
            try:
                h.update(files("hiking_mcp").joinpath("data", name).read_bytes())
            except (FileNotFoundError, OSError):
                pass
        # 處理資料的程式（過濾、補欄位）改了，輸出也會變，一起算進版本
        try:
            h.update(files("hiking_mcp").joinpath("extras.py").read_bytes())
        except (FileNotFoundError, OSError):
            pass
        _DATA_VERSION = h.hexdigest()[:12]
    return _DATA_VERSION


_INDEX_CACHE: dict[tuple, tuple[bytes, dict]] = {}


async def index(request: Request) -> Response:
    """首頁：組好的 HTML 和 CSP 只算一次；用 ETag 讓瀏覽器沒換版時不用重新下載（回 304）。"""
    public, gkey = os.environ.get("HIKING_PUBLIC") == "1", google_food.browser_key()
    path = files("hiking_mcp").joinpath("static/index.html")
    try:
        mtime = os.path.getmtime(str(path))   # 本機開發改了檔案就重新組
    except OSError:
        mtime = 0.0
    ck = (public, google_food.enabled(), gkey, ga_id(), mtime, data_version())
    hit = _INDEX_CACHE.get(ck)
    if hit is None:
        _INDEX_CACHE.clear()
        html, headers = _build_index(path.read_text(encoding="utf-8"), public, gkey)
        body = html.encode("utf-8")
        headers["ETag"] = '"' + hashlib.sha256(body).hexdigest()[:20] + '"'
        headers["Cache-Control"] = "no-cache"   # 每次都問一下有沒有新版，沒變就 304
        hit = _INDEX_CACHE[ck] = (body, headers)
    body, headers = hit
    # Cloudflare 會把 ETag 改成弱版本（W/"…"），瀏覽器回問時也會帶 W/；比對時忽略 W/，也接受多個值
    asked = {t.strip().removeprefix("W/") for t in request.headers.get("if-none-match", "").split(",")}
    if headers["ETag"] in asked:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="text/html; charset=utf-8", headers=headers)


SITE_URL = "https://hiking-web.onrender.com"
_SITE_VERIFY = re.compile(r"[A-Za-z0-9_\-]{10,100}")


def _build_index(html: str, public: bool, gkey: str) -> tuple[str, dict]:
    # Google Search Console 的「HTML 標記」驗證碼（環境變數，不是祕密；只接受英數、底線、連字號）
    verify = os.environ.get("GOOGLE_SITE_VERIFICATION", "").strip()
    if _SITE_VERIFY.fullmatch(verify):
        html = html.replace('<meta name="google-site-verification" content="">',
                            f'<meta name="google-site-verification" content="{verify}">', 1)
    else:
        html = html.replace('<meta name="google-site-verification" content="">\n', "", 1)
    if public:
        html = html.replace('data-public="0"', 'data-public="1"', 1)
    html = html.replace('data-ver="0"', f'data-ver="{data_version()}"', 1)
    if google_food.enabled():  # 有 Google 金鑰才顯示 Google 美食推薦
        html = html.replace('data-google="0"', 'data-google="1"', 1)
    # gkey 已驗證格式（只有英數、底線、連字號）
    if gkey:  # 美食地圖改用 Google 地圖
        html = html.replace('data-gmapkey=""', f'data-gmapkey="{gkey}"', 1)
    ga = ga_id()   # 已驗證格式（G- 加英數）
    if ga:
        html = html.replace('data-ga=""', f'data-ga="{ga}"', 1)
    headers = {"Content-Security-Policy": _csp_for(html, google_maps=bool(gkey), ga=bool(ga))}
    if gkey:
        # Google 地圖金鑰限制「只接受本站」要靠瀏覽器送出來源網域；只送網域、不送路徑
        headers["Referrer-Policy"] = "strict-origin"
    return html, headers


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


class SecurityHeaders:
    """每個回應都加上基本安全標頭（純 ASGI，不影響串流）。"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                for k, v in SECURITY_HEADERS.items():
                    if k.lower().encode() not in present:
                        headers.append((k.lower().encode(), v.encode()))
                if scope.get("path", "").startswith("/api/") and b"cache-control" not in present:
                    headers.append((b"cache-control", b"no-store"))
                if os.environ.get("HIKING_PUBLIC") == "1":  # 公開版一定走 HTTPS：要求瀏覽器以後都用 HTTPS
                    headers.append((b"strict-transport-security", b"max-age=31536000"))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


async def api_cabins(request: Request) -> JSONResponse:
    park = request.query_params.get("park", "")
    if park not in PARKS:
        return JSONResponse({"error": f"park 必須是：{'、'.join(PARKS)}"}, status_code=400)
    try:
        if park == "林業署":
            names = await _shared.forestry_cabin_names()
            cabins = [{"name": n, "weekday_capacity": [], "holiday_capacity": []} for n in names]
        else:
            cabins = [c.to_dict() for c in await _shared.cabins(park)]
    except PortalError as e:
        return JSONResponse({"error": str(e)}, status_code=502)
    park_rule = RULES.get(park)
    return JSONResponse({
        "park": park,
        "cabins": cabins,
        "rule": asdict(park_rule) if park_rule else None,
        "cabin_rules": {c["name"]: asdict(CABIN_RULES[c["name"]]) for c in cabins if c["name"] in CABIN_RULES},
    })


def _normalize_forestry(days: list[dict]) -> list[dict]:
    out = []
    for d in days:
        beds = tents = None
        beds_applied = tents_applied = None
        for f in d["facilities"]:
            if "營地" in f["facility"]:
                tents, tents_applied = f["remaining"], f["applied"]
            else:
                beds, beds_applied = f["remaining"], f["applied"]
        out.append(
            {
                "date": d["date"],
                "status": d["status"],
                "beds": beds,
                "tents": tents,
                "queued": None,
                "reviewing": None,
                "approved": None,
                "applied_beds": beds_applied,
                "applied_tents": tents_applied,
                "url": "https://hike.taiwan.gov.tw/bed_0.aspx",
            }
        )
    return out


async def api_calendar(request: Request) -> JSONResponse:
    if not LIMITS.allow("calendar", _client_ip(request), *LIMIT_CALENDAR):
        return _too_many()
    q = request.query_params
    park, cabin = q.get("park", ""), q.get("cabin", "")
    try:
        year, month = int(q.get("year", "")), int(q.get("month", ""))
    except ValueError:
        return JSONResponse({"error": "year、month 必須是數字"}, status_code=400)
    if park not in PARKS or not cabin or not 1 <= month <= 12:
        return JSONResponse({"error": "參數錯誤：需要 park、cabin、year、month"}, status_code=400)
    # 只接受今年前後一年，避免超出範圍的年份讓伺服器對官網連打二十幾次
    this_year = today_tw().year
    if not this_year - 1 <= year <= this_year + 1:
        return JSONResponse({"error": "year 只能是今年前後一年"}, status_code=400)
    # 山屋名稱必須和官網清單完全一致（用官網的名稱當快取鍵，避免任意字串塞爆快取、放大對官網的查詢）
    try:
        names = await _shared.forestry_cabin_names() if park == "林業署" else [c.name for c in await _shared.cabins(park)]
    except PortalError as e:
        return JSONResponse({"error": str(e)}, status_code=502)
    if cabin not in names:
        return JSONResponse({"error": "找不到這個山屋，請從清單選擇"}, status_code=400)

    try:
        entry, stale = await asyncio.wait_for(STORE.get(park, cabin, year, month), timeout=QUEUE_TIMEOUT)
    except TimeoutError:
        return JSONResponse({"error": "查詢的人太多，請稍後再試"}, status_code=503)
    if entry.get("error"):
        return JSONResponse({"error": entry["error"]}, status_code=502)
    return JSONResponse(entry["payload"] | {"stale": stale})


async def _fetch_calendar(park: str, cabin: str, year: int, month: int) -> dict:
    pool = await _portal_pool()
    portal = await pool.get()
    try:
        if park == "林業署":
            name, fdays = await portal.forestry_cabin_calendar(cabin, year, month, fresh=True)
            days = _normalize_forestry(fdays)
        else:
            name, cdays = await portal.cabin_calendar(park, cabin, year, month, fresh=True)
            days = [
                {
                    "date": d.date,
                    "status": d.status,
                    "beds": d.remaining_beds,
                    "tents": d.remaining_tents,
                    "queued": d.queued,
                    "reviewing": d.reviewing,
                    "approved": d.approved,
                    "foreign": d.foreign_reserved,
                    "url": d.detail_url,
                }
                for d in cdays
            ]
    finally:
        pool.put_nowait(portal)
    return {
        "park": park,
        "cabin": name,
        "month": f"{year}-{month:02d}",
        "queried_at": stamp(),
        "days": days,
    }


class CalendarStore:
    """月曆快取（stale-while-revalidate）：

    - 10 分鐘內：直接回傳。
    - 超過 10 分鐘但在 24 小時內：先回傳舊資料（stale），背景重新查詢。
    - 沒有資料或超過 24 小時：等查詢完成再回傳。
    - 同一個山屋同一個月同時只會有一個查詢在跑；查詢失敗的結果快取 5 分鐘，避免一直重試。
    - 快取寫到硬碟，重開伺服器不用從零開始。
    """

    FRESH = 10 * 60
    MAX_STALE = 24 * 60 * 60
    ERROR_TTL = 5 * 60
    MAX_ENTRIES = 2000  # 約 70 個山屋 × 幾個月，綽綽有餘

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.data: dict[str, dict] = {}
        self._inflight: dict[str, asyncio.Task] = {}
        self._save_task: asyncio.Task | None = None
        if path and path.exists():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.data = {}

    @staticmethod
    def key(park: str, cabin: str, year: int, month: int) -> str:
        return f"{park}|{cabin}|{year}-{month:02d}"

    async def get(self, park: str, cabin: str, year: int, month: int) -> tuple[dict, bool]:
        k = self.key(park, cabin, year, month)
        entry = self.data.get(k)
        now = time.time()
        if entry:
            age = now - entry["at"]
            if entry.get("error"):
                if age < self.ERROR_TTL:
                    return entry, False
            elif age < self.FRESH:
                return entry, False
            elif age < self.MAX_STALE:
                self._refresh(k, park, cabin, year, month)
                return entry, True
        # shield：呼叫端逾時被取消時，不連帶取消其他人也在等的同一個查詢
        return await asyncio.shield(self._refresh(k, park, cabin, year, month)), False

    def _refresh(self, k: str, park: str, cabin: str, year: int, month: int) -> asyncio.Task:
        task = self._inflight.get(k)
        if task is None:
            task = asyncio.create_task(self._load(k, park, cabin, year, month))
            self._inflight[k] = task
            task.add_done_callback(lambda _: self._inflight.pop(k, None))
        return task

    async def _load(self, k: str, park: str, cabin: str, year: int, month: int) -> dict:
        try:
            entry = {"at": time.time(), "payload": await _fetch_calendar(park, cabin, year, month)}
        except PortalError as e:
            entry = {"at": time.time(), "error": str(e)}
        self.data[k] = entry
        if len(self.data) > self.MAX_ENTRIES:  # 上限：先丟過期的，還太多就丟最舊的
            cutoff = time.time() - self.MAX_STALE
            self.data = {kk: v for kk, v in self.data.items() if v["at"] > cutoff}
            for kk in sorted(self.data, key=lambda x: self.data[x]["at"])[: len(self.data) - self.MAX_ENTRIES]:
                del self.data[kk]
        self._schedule_save()
        return entry

    def _schedule_save(self) -> None:
        if self.path is None or (self._save_task and not self._save_task.done()):
            return

        async def save() -> None:
            await asyncio.sleep(2)  # 合併短時間內的多次寫入
            cutoff = time.time() - self.MAX_STALE
            self.data = {k: v for k, v in self.data.items() if v["at"] > cutoff}
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
                tmp.replace(self.path)
            except OSError:
                pass  # 寫不進硬碟就只用記憶體快取

        self._save_task = asyncio.create_task(save())


def _default_cache_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".cache")
    return Path(base) / "HikingMCP" / "calendar-cache.json"


STORE = CalendarStore(None if os.environ.get("HIKING_NO_DISK_CACHE") else _default_cache_path())


async def api_baiyue(_: Request) -> JSONResponse:
    try:
        plans = await _shared.baiyue()
    except PortalError as e:
        return JSONResponse({"error": str(e)}, status_code=502)
    meta = load_tracks()
    return JSONResponse({
        "queried_at": stamp(),
        "peaks": [p.to_dict() | {"approach": extras.baiyue_approach()["peaks"].get(p.name)} for p in plans],
        "approach_note": extras.baiyue_approach()["note"],
        "tracks_source": meta.get("source", ""),
        "tracks_note": meta.get("note", ""),
    })


def _extras_payload() -> dict:
    """小百岳＋林業署步道：靜態資料，可讓瀏覽器快取一天。"""
    small, trails = extras.small100(), extras.forest_trails()
    return {
        "small100": small["peaks"],
        "small100_source": small["source"],
        "small100_tracks_source": small["tracks_source"],
        "small100_tracks_note": small["tracks_note"],
        "hot_springs": extras.hot_springs()["springs"],
        # OSM 步道（約占九成大小）另外由 /api/osm-trails 提供，看「步道」或搜尋時才下載
        "osm_source": extras.osm_trails()["source"],
        "osm_note": extras.osm_trails()["note"],
        "hot_source": extras.hot_springs()["source"],
        "hot_note": extras.hot_springs()["note"],
        "trails": trails["trails"],
        "trails_source": trails["source"],
        "trails_note": trails["note"],
        "levels": trails["levels"],
    }


_STATIC_JSON: dict[str, bytes] = {}


def _static_json(key: str, build) -> Response:
    """靜態資料只序列化一次（資安審查：避免每次請求都重新轉 JSON 吃 CPU）。"""
    if key not in _STATIC_JSON:
        _STATIC_JSON[key] = json.dumps(build(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return Response(_STATIC_JSON[key], media_type="application/json", headers={"Cache-Control": "public, max-age=86400"})


async def api_extras(_: Request) -> Response:
    """小百岳、林業署步道、OSM 步道、溫泉：靜態資料，序列化一次後重複使用，可讓瀏覽器快取一天。"""
    return _static_json("extras", _extras_payload)


async def api_osm_trails(_: Request) -> Response:
    """OpenStreetMap 上有名稱的步道（靜態資料，郊山步道裡最大的一份）。"""
    return _static_json("osm_trails", lambda: {"osm_trails": extras.osm_trails()["trails"]})


async def api_names(_: Request) -> Response:
    """英文介面的名稱對照（山名、步道、縣市、分區）。"""
    return _static_json("names", extras.en_names)


async def api_planner(_: Request) -> Response:
    """百岳行程規劃路網（靜態資料）。"""
    return _static_json("planner", extras.planner)


async def api_desserts(_: Request) -> Response:
    """全台冰品豆花店（靜態資料）。"""
    return _static_json("desserts", extras.desserts)


async def api_mid(_: Request) -> Response:
    """全台中級山與登頂路線（靜態資料）。"""
    return _static_json("mid", extras.mid_peaks)


async def api_poi(_: Request) -> Response:
    """登山口周邊便利商店與下山順路美食（靜態資料）。"""
    return _static_json("poi", extras.poi_summary)


async def api_weather(_: Request) -> Response:
    """百岳山區、小百岳、中級山未來 7 天的登山天氣評分（伺服器端快取 3 小時，瀏覽器快取 30 分鐘）。"""
    try:
        data = await weather.outlook()
    except weather.UpstreamDown as e:  # reason 只有錯誤類型與狀態碼，方便判斷是不是被限流
        return JSONResponse({"error": "天氣預報暫時取不到，請稍後再試。", "reason": e.reason}, status_code=503,
                            headers={"Retry-After": str(weather.FAIL_WAIT)})
    except Exception:  # 其他錯誤：不把內部細節丟給前端
        logging.getLogger(__name__).exception("天氣預報取得失敗")
        return JSONResponse({"error": "天氣預報暫時取不到，請稍後再試。"}, status_code=503)
    return Response(weather.web_body(data), media_type="application/json", headers={"Cache-Control": "public, max-age=1800"})


_POI_KEY = re.compile(r"^-?\d{1,3}\.\d{5},-?\d{1,3}\.\d{5}$")


async def api_poi_food(request: Request) -> Response:
    """一個登山口的下山美食清單（靜態資料；key 是「緯度,經度」各 5 位小數）。"""
    key = request.query_params.get("k", "")
    food = extras.poi_food(key) if _POI_KEY.fullmatch(key) else None
    if food is None:
        return JSONResponse({"error": "找不到這個登山口"}, status_code=404)
    body = json.dumps({"food": food}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return Response(body, media_type="application/json", headers={"Cache-Control": "public, max-age=86400"})


LIMIT_GOOGLE = (5, 3600)      # 每個 IP 每小時最多 5 次 Google 美食查詢（每次都可能計費；避免一個人用光大家的每日額度）


async def api_poi_google(request: Request) -> Response:
    """一個登山口附近的 Google 高評價餐廳（4.0 星以上、1,000 則評論以上）。只接受已知登山口，避免任意座標被拿來刷用量。"""
    if not google_food.enabled():
        return JSONResponse({"enabled": False}, status_code=404)
    key = request.query_params.get("k", "")
    if not _POI_KEY.fullmatch(key) or extras.poi_food(key) is None:
        return JSONResponse({"error": "找不到這個登山口"}, status_code=404)
    if not LIMITS.allow("google", _client_ip(request), *LIMIT_GOOGLE):
        return _too_many()
    lat, lon = (float(x) for x in key.split(","))
    try:
        places = await google_food.nearby(lat, lon)
    except google_food.Unavailable as e:
        msg = "今天的 Google 美食查詢次數已用完，明天再試。" if e.limited else "Google 美食推薦暫時取不到，請稍後再試。"
        return JSONResponse({"error": msg}, status_code=503)
    body = json.dumps({"places": places, "remaining": google_food.remaining(), "min_rating": google_food.MIN_RATING,
                       "min_reviews": google_food.MIN_REVIEWS},
                      ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    # 只讓使用者自己的瀏覽器短暫快取，不給中間的共用快取存
    return Response(body, media_type="application/json", headers={"Cache-Control": "private, max-age=3600"})


async def api_google_quota(_: Request) -> Response:
    """今天全站還剩幾次 Google 查詢（不會呼叫 Google，不花額度）。"""
    if not google_food.enabled():
        return JSONResponse({"enabled": False}, status_code=404)
    return JSONResponse({"remaining": google_food.remaining(), "cap": google_food.daily_cap()},
                        headers={"Cache-Control": "no-store"})


LIMIT_MEDIA = (30, 60)        # 每個 IP 每分鐘最多 30 次步道介紹與照片查詢


@lru_cache(maxsize=1)
def _media_targets() -> dict[tuple[str, str], tuple[str, float, float]]:
    """（種類, 編號）→（名稱, 緯度, 經度）：介紹與照片只查網站自己資料裡有的步道和山。"""
    out: dict[tuple[str, str], tuple[str, float, float]] = {}

    def add(kind, key, name, lat, lon):
        if name and lat is not None and lon is not None:
            out[(kind, str(key))] = (str(name), float(lat), float(lon))

    for p in extras.small100()["peaks"]:
        add("small", p.get("no"), p.get("name"), (p.get("coords") or {}).get("lat"), (p.get("coords") or {}).get("lon"))
    for x in extras.forest_trails()["trails"]:
        e = (x.get("entrances") or [{}])[0]
        add("trail", x.get("id"), x.get("name"), e.get("lat"), e.get("lon"))
    for x in extras.osm_trails()["trails"]:
        add("osm", x.get("id"), x.get("name"), (x.get("trailhead") or {}).get("lat"), (x.get("trailhead") or {}).get("lon"))
    for x in extras.hot_springs()["springs"]:
        add("hot", x.get("id"), x.get("name"), x.get("lat"), x.get("lon"))
    for p in extras.mid_peaks()["peaks"]:
        add("mid", p.get("id"), p.get("name"), p.get("lat"), p.get("lon"))
    try:
        names = {p["name"] for p in json.loads(files("hiking_mcp").joinpath("data", "baiyue.json").read_text(encoding="utf-8"))}
        coords = json.loads(files("hiking_mcp").joinpath("data", "peak_coords.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError, KeyError, TypeError):
        names, coords = set(), {}
    for name in names:
        c = coords.get(name) or {}
        add("baiyue", name, name, c.get("lat"), c.get("lon"))
    return out


SHARE_KIND_LABEL = {"small": "小百岳", "trail": "步道", "osm": "步道", "hot": "野溪溫泉", "mid": "中級山", "baiyue": "百岳"}


async def robots_txt(_: Request) -> Response:
    """讓搜尋引擎收錄首頁與分享頁，不要爬 API。"""
    body = f"User-agent: *\nAllow: /\nDisallow: /api/\nDisallow: /tracks/\nSitemap: {SITE_URL}/sitemap.xml\n"
    return Response(body, media_type="text/plain; charset=utf-8", headers={"Cache-Control": "public, max-age=86400"})


async def sitemap_xml(_: Request) -> Response:
    """網站地圖：首頁、總覽，以及每座山、每條步道的介紹頁。"""
    urls = "".join(f"<url><loc>{html.escape(u)}</loc></url>" for u in seo_pages.sitemap_urls())
    body = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>\n')
    return Response(body, media_type="application/xml", headers={"Cache-Control": "public, max-age=86400"})


# 介紹頁只有 HTML 與內嵌樣式、結構化資料（JSON-LD 不會執行）；有 GA 時只多放行本站的 /ga.js 與 GA 網域
def seo_csp() -> str:
    ga = bool(ga_id())
    return ("default-src 'none'; style-src 'unsafe-inline'; "
            f"img-src https://upload.wikimedia.org https://thumb.wikimedia.org{' ' + GA_IMG if ga else ''}; "
            + (f"script-src 'self' {GA_SCRIPT}; connect-src {GA_CONNECT}; " if ga else "")
            + "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


GA_JS = """// Google Analytics 4（介紹頁用）：評估 ID 寫在 <script data-ga>，不用內嵌程式
(function () {
  var s = document.currentScript, id = s && s.dataset.ga;
  if (!id || !/^G-[A-Z0-9]{4,16}$/.test(id)) return;
  window.dataLayer = window.dataLayer || [];
  window.gtag = function () { window.dataLayer.push(arguments); };
  window.gtag("js", new Date());
  window.gtag("config", id);
  var g = document.createElement("script");
  g.async = true;
  g.src = "https://www.googletagmanager.com/gtag/js?id=" + encodeURIComponent(id);
  document.head.appendChild(g);
})();
"""


async def ga_js(_: Request) -> Response:
    return Response(GA_JS, media_type="text/javascript; charset=utf-8", headers={"Cache-Control": "public, max-age=86400"})


async def seo_page(request: Request) -> Response:
    """一座山或一條步道的介紹頁（給搜尋引擎收錄）。"""
    e = seo_pages.entries().get((request.path_params["kind"], request.path_params["key"]))
    if e is None:
        return RedirectResponse("/p/", status_code=302)
    m = None
    try:  # 有維基百科介紹與照片就放進去；慢就不等。同一個人爬太快就先不附照片（頁面照樣給）
        if LIMITS.allow("seo-media", _client_ip(request), 10, 60):
            m = await asyncio.wait_for(media.trail_media(e["name"], e["lat"], e["lon"], budget="seo"), timeout=4.0)
    except Exception as ex:  # noqa: BLE001
        logging.getLogger(__name__).info("介紹頁沒有介紹或照片：%s", type(ex).__name__)
        m = None
    live = {"weather": _seo_weather(e), "cabins": _seo_cabins(e)}
    # 有天氣、名額時快取 1 小時（會變）；只有介紹與照片時一天；維基媒體出錯時短一點，之後重抓
    cc = ("public, max-age=3600" if live["weather"] or live["cabins"] else "public, max-age=86400") if m and m.get("ok") \
        else "public, max-age=600"
    return HTMLResponse(seo_pages.page(e, m, ga_id(), live), headers={"Content-Security-Policy": seo_csp(), "Cache-Control": cc})


# ---- 介紹頁、主題頁的即時資料：只讀伺服器現有的快取，不為了搜尋引擎多打官網或天氣服務 ----
def _weather_regions() -> tuple[dict, dict]:
    data = weather._cache.data
    if not data:
        return {}, {}
    meta = {"source": data.get("source", ""), "updated": data.get("updated", "")}
    return {(r.get("kind"), r.get("name")): r for r in data.get("regions") or []}, meta


def _seo_weather(e: dict) -> dict | None:
    regions, meta = _weather_regions()
    if not regions:
        return None
    r = None
    if e["kind"] == "baiyue":
        r = next((x for x in regions.values() if x.get("kind") == "baiyue" and e["name"] in (x.get("peaks") or [])), None)
        area = f"{r['name']}山區（以區內最高點 {r.get('ele', '')} 公尺評估）" if r else ""
    elif e["kind"] == "small":
        r = regions.get(("small", e["name"]))
        area = "山頂"
    elif e["kind"] == "mid":
        r = next((x for x in regions.values() if x.get("kind") == "mid" and e["name"] in (x.get("find") or [])), None)
        area = f"{r['name']}（以{r.get('rep', '')}評估）" if r else ""
    if not r:
        return None
    return {**meta, "days": r.get("days") or [], "area_text": area + "，"}


def _cached_cabin(park: str, cabin: str, days: int = 10) -> dict | None:
    today = today_tw()
    out: list[dict] = []
    queried = ""
    for d in (today, (today.replace(day=1) + dt.timedelta(days=32))):
        entry = STORE.data.get(STORE.key(park, cabin, d.year, d.month))
        if not entry or entry.get("error") or time.time() - entry["at"] > STORE.MAX_STALE:
            continue
        p = entry["payload"]
        queried = queried or p.get("queried_at", "")
        out += [{"date": x["date"], "status": x.get("status", ""), "beds": x.get("beds"), "tents": x.get("tents")}
                for x in p.get("days") or [] if x.get("date", "") >= today.isoformat()]
    out.sort(key=lambda x: x["date"])
    return {"name": cabin, "park": park, "queried_at": queried, "days": out[:days]} if out else None


def _seo_cabins(e: dict) -> list[dict]:
    if e["kind"] != "baiyue":
        return []
    rule = baiyue_rules.PEAK_RULES.get(e["name"]) or baiyue_rules.GROUP_RULES.get(e.get("area", ""))
    if not rule:
        return []
    return [c for park, names in rule.cabins for n in names if (c := _cached_cabin(park, n))][:4]


async def topic_page(request: Request) -> Response:
    slug = request.path_params["slug"]
    if slug not in seo_pages.TOPICS:
        return RedirectResponse("/p/#guides", status_code=302)
    regions, meta = _weather_regions()
    live = {"weather": {r["name"]: {**meta, "days": r.get("days") or [], "area_text": f"以{r['name']}最高點評估，"}
                        for (k, _), r in regions.items() if k == "baiyue"},
            "cabins": [c for c in [_cached_cabin("玉山", "排雲山莊")] if c]}
    return HTMLResponse(seo_topics.page(slug, live, ga_id()) or "",
                        headers={"Content-Security-Policy": seo_csp(), "Cache-Control": "public, max-age=3600"})


async def seo_index(_: Request) -> Response:
    return HTMLResponse(seo_pages.directory(ga_id()), headers={"Content-Security-Policy": seo_csp(),
                                                        "Cache-Control": "public, max-age=86400"})


def og_image_url(base: str, kind: str, key: str) -> str:
    return f"{base}/og/{quote(kind)}/{quote(key, safe='')}.jpg"


async def og_image(request: Request) -> Response:
    """分享預覽圖：這座山或這條步道的第一張維基共享資源照片，由本站抓來提供（LINE、FB 抓得到）。"""
    kind, key = request.path_params["kind"], request.path_params["key"]
    key = key[:-4] if key.endswith(".jpg") else key
    target = _media_targets().get((kind, key))
    if target is None:
        return Response(status_code=404)
    try:
        m = await asyncio.wait_for(media.trail_media(*target), timeout=6.0)
        photo = (m.get("photos") or [None])[0]
        got = await media.og_image(photo["thumb"]) if photo else None
    except Exception as ex:  # noqa: BLE001 — 預覽圖只是附加的
        logging.getLogger(__name__).info("預覽圖沒有取得：%s", type(ex).__name__)
        got = None
    if not got:
        return Response(status_code=404, headers={"Cache-Control": "public, max-age=600"})
    body, ctype = got
    return Response(body, media_type=ctype, headers={"Cache-Control": "public, max-age=86400"})


async def share_page(request: Request) -> Response:
    """分享連結（/s/種類/編號）：給 LINE、FB 等抓預覽用的標題、說明、圖片，然後馬上轉到那條步道的面板。
    「#」後面的部分抓預覽時會被忽略，所以分享用一般路徑。"""
    kind, key = request.path_params["kind"], request.path_params["key"]
    target = _media_targets().get((kind, key))
    if target is None:
        return RedirectResponse("/", status_code=302)
    name = target[0]
    desc, image = f"{name}：{SHARE_KIND_LABEL[kind]}的路線、天氣、下山美食與交通。", ""
    try:  # 有介紹和照片就放進預覽；維基媒體慢就不等太久
        m = await asyncio.wait_for(media.trail_media(*target), timeout=4.0)
        if m.get("intro"):
            desc = m["intro"]["text"][:150]
        if m.get("photos"):
            image = "og"   # 預覽圖改由本站轉提供（維基媒體會擋 LINE 抓圖）
    except Exception as e:  # noqa: BLE001 — 預覽只是附加的，查不到就用預設文字
        logging.getLogger(__name__).info("分享頁預覽沒有介紹或照片：%s", type(e).__name__)
    base = str(request.base_url).rstrip("/")
    if request.headers.get("x-forwarded-proto") == "https" and base.startswith("http://"):
        base = "https://" + base[len("http://"):]
    target_url = f"/?share={quote(kind)}:{quote(key)}#{quote(kind)}={quote(key)}"
    canon = seo_pages.url(kind, key) if (kind, key) in seo_pages.entries() else base + request.url.path
    e = html.escape
    title = f"{name}｜{SHARE_KIND_LABEL[kind]}｜台灣登山資訊"
    page = (
        "<!doctype html><html lang=\"zh-Hant-TW\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{e(title)}</title>"
        f"<meta name=\"description\" content=\"{e(desc)}\">"
        f"<meta property=\"og:type\" content=\"website\"><meta property=\"og:title\" content=\"{e(title)}\">"
        f"<meta property=\"og:description\" content=\"{e(desc)}\">"
        f"<meta property=\"og:url\" content=\"{e(canon)}\"><link rel=\"canonical\" href=\"{e(canon)}\">"
        + (f"<meta property=\"og:image\" content=\"{e(og_image_url(base, kind, key))}\">" if image else "")
        + f"<meta http-equiv=\"refresh\" content=\"0; url={e(target_url)}\">"
        "</head><body style=\"font-family:sans-serif;padding:24px\">"
        f"<p>正在打開「{e(name)}」…</p><p><a href=\"{e(target_url)}\">沒有自動打開請點這裡</a></p></body></html>"
    )
    # 這一頁沒有程式：只允許自己的連結與樣式
    csp = "default-src 'none'; style-src 'unsafe-inline'; img-src https:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    return HTMLResponse(page, headers={"Content-Security-Policy": csp, "Cache-Control": "public, max-age=3600"})


async def api_media(request: Request) -> Response:
    """步道、山頭的介紹（維基百科）與附近照片（維基共享資源），開放授權；查不到就回空的。
    只收種類＋編號，名稱和座標由伺服器自己的資料查，不能拿任意名稱叫伺服器去查維基媒體。"""
    target = _media_targets().get((request.query_params.get("kind", ""), request.query_params.get("id", "")))
    if target is None:
        return JSONResponse({"error": "找不到這條步道"}, status_code=404)
    if not LIMITS.allow("media", _client_ip(request), *LIMIT_MEDIA):
        return _too_many()
    try:
        data = await media.trail_media(*target)
    except Exception as e:  # noqa: BLE001 — 介紹和照片只是附加資訊，出錯就當沒有
        logging.getLogger(__name__).warning("步道介紹與照片取得失敗：%s", type(e).__name__)
        data = {"intro": None, "photos": [], "ok": False, "photo_source": ""}
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    # 完整的結果讓瀏覽器快取一天；維基媒體出錯時只快取 5 分鐘
    cc = "public, max-age=86400" if data.get("ok") else "public, max-age=300"
    return Response(body, media_type="application/json", headers={"Cache-Control": cc})


FOOD_GRID = 0.02  # 美食地圖查詢的中心點對齊到約 2 公里的格子，鄰近的查詢共用快取


async def api_food_google(request: Request) -> Response:
    """美食地圖：地圖中心附近的 Google 高評價餐廳或小吃（kind=restaurant|snack）。只接受台灣本島範圍，和登山口查詢共用每日上限與每個 IP 的次數限制。"""
    if not google_food.enabled() or not google_food.browser_key():
        return JSONResponse({"enabled": False}, status_code=404)
    try:
        lat = float(request.query_params.get("lat", ""))
        lon = float(request.query_params.get("lon", ""))
    except ValueError:
        return JSONResponse({"error": "座標格式不對"}, status_code=400)
    if not (21.85 <= lat <= 25.35 and 119.95 <= lon <= 122.05) or not extras.on_main_island("", lat, lon):
        return JSONResponse({"error": "請把地圖移到台灣本島再查"}, status_code=404)
    kind = request.query_params.get("kind", "restaurant")
    if kind not in google_food.KINDS:
        return JSONResponse({"error": "種類不對"}, status_code=400)
    if not LIMITS.allow("google", _client_ip(request), *LIMIT_GOOGLE):
        return _too_many()
    lat, lon = (round(round(v / FOOD_GRID) * FOOD_GRID, 5) for v in (lat, lon))
    try:
        places = await google_food.nearby(lat, lon, kind)
    except google_food.Unavailable as e:
        msg = "今天的 Google 美食查詢次數已用完，明天再試。" if e.limited else "Google 美食推薦暫時取不到，請稍後再試。"
        return JSONResponse({"error": msg}, status_code=503)
    body = json.dumps({"places": places, "kind": kind, "center": [lat, lon], "remaining": google_food.remaining(), "min_rating": google_food.MIN_RATING,
                       "min_reviews": google_food.RULES[kind]["min_reviews"], "max_km": google_food.RULES[kind]["max_km"]},
                      ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return Response(body, media_type="application/json", headers={"Cache-Control": "private, max-age=3600"})


async def _progress_payload(climbed: dict) -> dict:
    try:
        summary = summarize(await _shared.baiyue(), climbed)
    except PortalError as e:
        summary = {"error": str(e)}
    return {"climbed": climbed, "summary": summary}


# ---------------------------------------------------------------- 頻率限制（上網後防濫用、防猜代碼）


class RateLimiter:
    """記憶體內的滑動視窗計數，依 (類別, IP) 分開。"""

    MAX_KEYS = 50_000  # 超過就整個清掉，避免被大量不同 IP 撐爆記憶體

    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque] = {}

    def allow(self, bucket: str, key: str, limit: int, window: float) -> bool:
        now = time.monotonic()
        if len(self._hits) > self.MAX_KEYS:
            self._sweep(now, window)
        k = (bucket, key)
        q = self._hits.get(k)
        if q is None:
            q = self._hits[k] = deque()
        while q and q[0] <= now - window:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True

    def _sweep(self, now: float, window: float) -> None:
        # 刪掉已經沒有近期紀錄的鍵；還是太多就只留最近活動的一半（不全部清掉，免得一口氣重置所有人的限制）
        self._hits = {k: q for k, q in self._hits.items() if q and q[-1] > now - window}
        if len(self._hits) > self.MAX_KEYS:
            keep = sorted(self._hits.items(), key=lambda kv: kv[1][-1], reverse=True)[: self.MAX_KEYS // 2]
            self._hits = dict(keep)


LIMITS = RateLimiter()
LIMIT_CREATE = (5, 3600)      # 每個 IP 每小時最多建立 5 組代碼
LIMIT_PROGRESS = (120, 60)    # 每個 IP 每分鐘最多 120 次讀寫
LIMIT_BAD_CODE = (20, 3600)   # 每個 IP 每小時最多查錯 20 次代碼
LIMIT_CALENDAR = (300, 60)    # 每個 IP 每分鐘最多 300 次月曆查詢（一個園區約 30 次）


def _mask_ip(ip: str) -> str:
    """只留前兩段（IPv6 前兩組），足以分辨是不是代理或雲端業者的位址，又不會記下使用者完整 IP。"""
    ip = ip.strip()
    if ":" in ip:
        return ":".join(ip.split(":")[:2]) + ":…"
    parts = ip.split(".")
    return ".".join(parts[:2]) + ".x.x" if len(parts) == 4 else "?"


# Render 前面是 Cloudflare：X-Forwarded-For 是「訪客, Cloudflare, Render 內部」。
# Cloudflare 公布的 IP 範圍（https://www.cloudflare.com/ips/）；從右邊往左跳過這些和內部位址，第一個剩下的才是訪客
CLOUDFLARE_NETS = tuple(ipaddress.ip_network(n) for n in (
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18",
    "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17",
    "162.158.0.0/15", "104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
    "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32", "2405:b500::/32", "2405:8100::/32",
    "2a06:98c0::/29", "2c0f:f248::/32"))


def _is_proxy(ip: str) -> bool:
    """Render 內部（私有位址）或 Cloudflare 的位址；格式不對的也當成不是訪客。"""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return True
    return a.is_private or a.is_loopback or a.is_link_local or any(a in n for n in CLOUDFLARE_NETS)


# Render 實際加上的代理層數：Cloudflare 邊緣＋Render 內部（2026-12 在正式站 log 確認）
PROXY_HOPS = int(os.environ.get("HIKING_PROXY_HOPS", "2"))
_HOPS_WARNED = False


def _forwarded_client(fwd: str) -> str:
    """X-Forwarded-For 從右邊數過固定層數的代理（Render 內部、Cloudflare），下一個就是訪客。
    只跳固定層數、不是「跳過所有 Cloudflare 位址」：否則從 Cloudflare Workers 發的請求可以自己指定被算的位址。
    訪客可以在最左邊塞假位址，但塞不到代理加上去的位址右邊。"""
    global _HOPS_WARNED
    hops = [h.strip() for h in fwd.split(",") if h.strip()]
    if len(hops) <= PROXY_HOPS:
        return hops[-1] if hops else ""
    skipped = hops[-PROXY_HOPS:]
    if not all(_is_proxy(h) for h in skipped) and not _HOPS_WARNED:
        _HOPS_WARNED = True   # Render 前面的架構可能改了：記一次，提醒檢查 HIKING_PROXY_HOPS
        logging.getLogger(__name__).warning("X-Forwarded-For 最右邊 %d 個不全是代理位址：%s", PROXY_HOPS, [_mask_ip(h) for h in skipped])
    return hops[-(PROXY_HOPS + 1)]


_PROXY_SHAPE_LOGGED = 0


def _log_proxy_shape(fwd: str, chosen: str) -> None:
    """啟動後前幾個請求記一次 X-Forwarded-For 的長相和採用的位址（都只留前兩段），方便確認次數限制算對人。"""
    global _PROXY_SHAPE_LOGGED
    if _PROXY_SHAPE_LOGGED >= 3:
        return
    _PROXY_SHAPE_LOGGED += 1
    hops = [_mask_ip(h) for h in fwd.split(",")] if fwd else []
    logging.getLogger(__name__).warning("代理標頭：X-Forwarded-For %d 個位址 %s；採用 %s", len(hops), hops, _mask_ip(chosen))


def _client_ip(request: Request) -> str:
    # 部署在反向代理後面時，設定 HIKING_TRUST_PROXY=1 才採用 X-Forwarded-For（見 _forwarded_client）。
    # 不用 request.client：uvicorn 開了 proxy headers 時，它取的是最左邊、訪客可以偽造的那個。
    ip = request.client.host if request.client else "?"
    if os.environ.get("HIKING_TRUST_PROXY") == "1":
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            ip = _forwarded_client(fwd) or ip
        _log_proxy_shape(fwd, ip)
    # IPv6 用戶通常拿到一整段 /64，可以隨意換位址；次數限制以 /64 為單位計算
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    return str(ipaddress.ip_network(f"{addr}/64", strict=False)) if addr.version == 6 else ip


def _too_many(msg: str = "請求太頻繁，請稍後再試。") -> JSONResponse:
    return JSONResponse({"error": msg}, status_code=429)


async def api_users(request: Request) -> JSONResponse:
    """建立一組新的匿名個人代碼。"""
    if not LIMITS.allow("create", _client_ip(request), *LIMIT_CREATE):
        return _too_many("建立代碼太頻繁，請一小時後再試。")
    try:
        code = await asyncio.to_thread(create_user)
    except (OSError, RuntimeError):
        logging.getLogger(__name__).exception("建立代碼失敗")
        return JSONResponse({"error": "建立失敗，請稍後再試"}, status_code=500)
    return JSONResponse({"code": code})


async def api_progress(request: Request) -> JSONResponse:
    ip = _client_ip(request)
    if not LIMITS.allow("progress", ip, *LIMIT_PROGRESS):
        return _too_many()
    # 代碼放在標頭，不放網址，避免出現在瀏覽紀錄或伺服器 log
    raw = request.headers.get("x-hike-code", "")
    if not raw:
        return JSONResponse({"error": "缺少個人代碼"}, status_code=401)
    try:
        code = normalize_code(raw)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    path = user_progress_path(code)
    # 免費方案的伺服器重啟會清掉資料：瀏覽器帶著備份回來時，用同一組代碼重建（和建立新代碼共用次數限制）
    restoring = not path.exists() and request.method == "PUT" and request.headers.get("x-hike-restore") == "1"
    # 檔案要等內容檢查通過才由 save_progress 一次寫入，不先建空檔
    if restoring and not LIMITS.allow("create", ip, *LIMIT_CREATE):
        return _too_many("還原太頻繁，請一小時後再試。")
    if not restoring and not path.exists():
        if not LIMITS.allow("badcode", ip, *LIMIT_BAD_CODE):
            return _too_many("查錯代碼太多次，請一小時後再試。")
        return JSONResponse({"error": "找不到這組代碼，請確認有沒有打錯"}, status_code=404)
    if request.method == "PUT":
        # 限制大小：先看 Content-Length，再邊讀邊算，避免超大請求吃光記憶體
        if int(request.headers.get("content-length") or 0) > MAX_BODY:
            return JSONResponse({"error": "資料太大"}, status_code=413)
        raw_body = bytearray()
        async for chunk in request.stream():
            raw_body += chunk
            if len(raw_body) > MAX_BODY:
                return JSONResponse({"error": "資料太大"}, status_code=413)
        try:
            body = json.loads(raw_body or b"{}")
            if not isinstance(body, dict) or not isinstance(body.get("climbed", {}), dict):
                raise ValueError("格式錯誤")
            # 只送百岳或只送小百岳時，另一邊保留原本的
            climbed = save_progress(body["climbed"] if "climbed" in body else load_progress(path), path,
                                    small=body.get("small") if "small" in body else None)
        except RecursionError:
            return JSONResponse({"error": "格式錯誤"}, status_code=400)
        except (ValueError, TypeError, AttributeError) as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        except OSError:
            logging.getLogger(__name__).exception("存檔失敗")
            return JSONResponse({"error": "存檔失敗，請稍後再試"}, status_code=500)
    else:
        climbed = load_progress(path)
    return JSONResponse({**await _progress_payload(climbed), "small": load_small_progress(path)})


# ---------------------------------------------------------------- 缺額通知

_watch_lock = asyncio.Lock()
_watch_state = {"next_check": "", "running": False}
WATCH_INTERVAL = int(os.environ.get("HIKING_WATCH_INTERVAL", DEFAULT_INTERVAL))


def _watch_payload(store: WatchStore, new_events: list | None = None) -> dict:
    return {
        "watches": [asdict(w) | {"active_dates": w.active_dates()} for w in store.watches],
        "events": [asdict(e) for e in reversed(store.events[-50:])],
        "new_events": [asdict(e) for e in (new_events or [])],
        "interval_minutes": max(MIN_INTERVAL, WATCH_INTERVAL) // 60,
        "next_check": _watch_state["next_check"],
    }


async def _run_check() -> tuple[WatchStore, list]:
    async with _watch_lock:
        store = WatchStore()
        if not store.watches:
            return store, []
        _watch_state["running"] = True
        pool = await _portal_pool()
        portal = await pool.get()
        try:
            events = await check_all(store, portal)
        finally:
            pool.put_nowait(portal)
            _watch_state["running"] = False
    for ev in events:
        title, body = describe(ev)
        await asyncio.to_thread(toast, title, body, ev.url)
    return store, events


async def _watch_loop() -> None:
    interval = max(MIN_INTERVAL, WATCH_INTERVAL)
    await asyncio.sleep(5)
    while True:
        try:
            await _run_check()
        except Exception as e:  # 背景工作不能因單次錯誤停掉
            logging.getLogger(__name__).warning("缺額檢查失敗：%s", e)
        _watch_state["next_check"] = (now_tw() + dt.timedelta(seconds=interval)).strftime("%H:%M")
        await asyncio.sleep(interval)


async def api_watches(request: Request) -> JSONResponse:
    if request.method == "POST":
        try:
            body = await request.json()
            async with _watch_lock:
                store = WatchStore()
                w = store.add(body.get("park", ""), body.get("cabin", ""), body.get("dates", []),
                              int(body.get("need", 1)), body.get("kind", "any"))
        except (ValueError, TypeError, AttributeError) as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        store, events = await _run_check()  # 新增後馬上檢查一次
        return JSONResponse(_watch_payload(store, events) | {"created": w.id})
    async with _watch_lock:
        store = WatchStore()
    return JSONResponse(_watch_payload(store))


async def api_watch_delete(request: Request) -> JSONResponse:
    async with _watch_lock:
        store = WatchStore()
        if not store.remove(request.path_params["watch_id"]):
            return JSONResponse({"error": "找不到這個通知"}, status_code=404)
    return JSONResponse(_watch_payload(store))


async def api_watch_check(_: Request) -> JSONResponse:
    store, events = await _run_check()
    return JSONResponse(_watch_payload(store, events))


# 公開部署（例如 Render）時設 HIKING_PUBLIC=1：
# 缺額通知目前是全站共用、而且靠 Windows 系統通知，公開版先關閉，只留在本機版使用。
PUBLIC = os.environ.get("HIKING_PUBLIC") == "1"


# 背景預先抓取（HIKING_PREFETCH=1 才開，正式站在 render.yaml 打開）：
# 每 5 分鐘檢查一次，天氣與山屋清單快到期就先在背景重抓，使用者打開頁面直接拿現成的資料。
# 山屋月曆不預抓：山屋數 × 月份太多，會對官網造成很大負擔；月曆本來就是先回舊資料、背景更新。
PREFETCH = os.environ.get("HIKING_PREFETCH", "1" if PUBLIC else "0") == "1"  # 公開模式預設開
PREFETCH_EVERY = 5 * 60
PREFETCH_MARGIN = 6 * 60  # 比檢查間隔稍長，到期前一定來得及重抓
PORTAL_QUIET_HOURS = range(0, 6)  # 半夜沒什麼人用，不去打一站式服務網


async def _prefetch_once() -> None:
    log = logging.getLogger(__name__)
    try:
        await weather.outlook(refresh_before=PREFETCH_MARGIN)
    except Exception as e:  # 背景工作不能因單次錯誤停掉；只記錯誤類型
        log.warning("預先抓取天氣失敗：%s", type(e).__name__)
    if now_tw().hour in PORTAL_QUIET_HOURS:
        return
    try:
        await _shared.warm(PREFETCH_MARGIN)
    except Exception as e:
        log.warning("預先抓取山屋清單失敗：%s", type(e).__name__)


async def _prefetch_loop() -> None:
    await asyncio.sleep(2)  # 等伺服器先起來
    while True:
        await _prefetch_once()
        await asyncio.sleep(PREFETCH_EVERY)


@contextlib.asynccontextmanager
async def lifespan(_app):
    run_loop = not PUBLIC and not os.environ.get("HIKING_NO_WATCH_LOOP")
    tasks = [asyncio.create_task(_watch_loop())] if run_loop else []
    if PREFETCH:
        tasks.append(asyncio.create_task(_prefetch_loop()))
    yield
    for task in tasks:
        task.cancel()


async def healthz(_: Request) -> JSONResponse:
    return JSONResponse({"ok": True, "public": PUBLIC})


_GPX_NAME = re.compile(r"^(?:osm|small|hs|ot|ft|ap|mid|tv)-\d{1,12}(?:-\d)?\.gpx$")


async def gpx_file(request: Request) -> Response:
    """下載預先建好的 GPX。檔名只接受 osm-<數字>.gpx，避免路徑穿越。"""
    name = request.path_params["name"]
    if not _GPX_NAME.fullmatch(name):
        return JSONResponse({"error": "找不到這個檔案"}, status_code=404)
    res = files("hiking_mcp").joinpath(f"data/tracks/{name}")
    try:
        content = res.read_bytes()
    except (FileNotFoundError, OSError):
        return JSONResponse({"error": "找不到這個檔案"}, status_code=404)
    return Response(content, media_type="application/gpx+xml",
                    headers={"Content-Disposition": f'attachment; filename="{name}"',
                             "Cache-Control": "public, max-age=86400"})


_routes = [
    Route("/", index),
    Route("/healthz", healthz),
    Route("/tracks/{name}", gpx_file),
    Route("/api/cabins", api_cabins),
    Route("/api/calendar", api_calendar),
    Route("/api/baiyue", api_baiyue),
    Route("/api/extras", api_extras),
    Route("/api/osm-trails", api_osm_trails),
    Route("/api/names", api_names),
    Route("/api/poi", api_poi),
    Route("/api/poi/food", api_poi_food),
    Route("/api/poi/google", api_poi_google),
    Route("/api/food/google", api_food_google),
    Route("/api/google/quota", api_google_quota),
    Route("/api/media", api_media),
    Route("/s/{kind}/{key}", share_page),
    Route("/og/{kind}/{key}", og_image),
    Route("/robots.txt", robots_txt),
    Route("/sitemap.xml", sitemap_xml),
    Route("/ga.js", ga_js),
    Route("/p/", seo_index),
    Route("/p/{kind}/{key}", seo_page),
    Route("/g/{slug}", topic_page),
    Route("/api/weather", api_weather),
    Route("/api/planner", api_planner),
    Route("/api/desserts", api_desserts),
    Route("/api/mid", api_mid),
    Route("/api/progress", api_progress, methods=["GET", "PUT"]),
    Route("/api/users", api_users, methods=["POST"]),
]
if not PUBLIC:
    _routes += [
        Route("/api/watches", api_watches, methods=["GET", "POST"]),
        Route("/api/watches/check", api_watch_check, methods=["POST"]),
        Route("/api/watches/{watch_id}", api_watch_delete, methods=["DELETE"]),
    ]

# GZip：步道、周邊資料等大型 JSON 壓縮後約剩 1/10，省免費方案的流量；回應裡沒有密鑰，不受 BREACH 類攻擊影響
app = Starlette(routes=_routes, lifespan=lifespan,
                middleware=[Middleware(SecurityHeaders), Middleware(GZipMiddleware, minimum_size=1024)])


def main() -> None:
    import uvicorn

    ap = argparse.ArgumentParser(description="山屋名額網頁")
    # 雲端平台（Render 等）會給 PORT；本機預設 127.0.0.1:8765
    ap.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8765)))
    args = ap.parse_args()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    print(f"山屋名額網頁：http://{args.host}:{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
