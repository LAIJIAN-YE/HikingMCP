"""步道、山頭的基本介紹與照片：只用開放授權的來源。

- 介紹：中文維基百科的條目摘要（CC BY-SA 4.0）。條目有座標就要在 MATCH_KM 內；沒有座標的，
  要標題或內文提到這個名稱才採用，避免同名的別處；消歧義頁不用。
- 照片：維基共享資源（Wikimedia Commons）上拍攝地點在步道入口附近的照片，附作者與授權。

名稱與座標由伺服器從自己的資料查出（web.api_media 只收種類＋編號），所以快取的鍵數量有限，
也不能被拿來對維基媒體任意發查詢。另外全站每分鐘最多查 UPSTREAM_PER_MIN 次。
結果在記憶體快取一天；維基媒體出錯時只記 5 分鐘。不抓健行筆記、上河文化等網站的內容。
"""

from __future__ import annotations

import asyncio
import html
import logging
import math
import re
import time
from urllib.parse import quote, urlsplit

import httpx

WIKI_SUMMARY = "https://zh.wikipedia.org/api/rest_v1/page/summary/"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
# 維基媒體要求自動化程式帶可辨識的 User-Agent；用網站網址，不放個人資料
UA = "hiking-mcp/1.0 (https://hiking-web.onrender.com)"
MATCH_KM = 15.0          # 維基條目座標和步道相距多遠內才算同一個地方
PHOTO_RADIUS_M = 1500    # 入口附近多遠內的照片
MAX_PHOTOS = 6
CACHE_TTL = 86400
FAIL_TTL = 300           # 維基媒體出錯（逾時、429、503）時只記 5 分鐘，恢復後很快就查得到
CACHE_MAX = 2000
# 全站每分鐘最多向維基媒體查幾次（每次介紹＋照片算 1 次）。App 和介紹頁分開算，
# 搜尋引擎大量爬介紹頁時，不會把 App 使用者的額度用光
UPSTREAM_PER_MIN = {"app": 45, "seo": 15}
IMAGE_HOSTS = ("upload.wikimedia.org", "thumb.wikimedia.org")   # 網頁的 CSP 只允許這兩個圖片網域
log = logging.getLogger(__name__)

_cache: dict[tuple, tuple[float, float, dict]] = {}   # 鍵 →（存入時間, 有效秒數, 結果）
_inflight: dict[tuple, asyncio.Task] = {}
_upstream: dict[str, list[float]] = {"app": [], "seo": []}


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


def _text(s: object, limit: int = 200) -> str:
    """維基共享資源的作者、說明欄位常含 HTML：去標籤、解碼，只留純文字（網頁顯示時還會再跳脫）。"""
    t = html.unescape(re.sub(r"<[^>]+>", " ", str(s or "")))
    return " ".join(t.split())[:limit]


def _https(u: object) -> str:
    u = str(u or "")
    return u if u.startswith("https://") else ""


def _thumb(u: object) -> str:
    """只接受維基媒體圖片主機的縮圖網址，去掉追蹤參數。"""
    p = urlsplit(_https(u))
    return f"https://{p.netloc}{p.path}" if p.netloc in IMAGE_HOSTS and p.path else ""


def pick_intro(payload: object, lat: float, lon: float, name: str = "") -> dict | None:
    """維基百科摘要 → 介紹；不是一般條目、位置對不上、沒有內容就回 None。"""
    if not isinstance(payload, dict) or payload.get("type") != "standard":
        return None
    extract = " ".join(str(payload.get("extract") or "").split())
    c = payload.get("coordinates")
    if c:
        try:
            if _km(lat, lon, float(c["lat"]), float(c["lon"])) > MATCH_KM:
                return None
        except (KeyError, TypeError, ValueError):
            return None
    elif name and name not in str(payload.get("title") or "") and name not in extract:
        return None
    urls = payload.get("content_urls")
    desk = urls.get("desktop") if isinstance(urls, dict) else None
    url = _https(desk.get("page")) if isinstance(desk, dict) else ""
    if not extract or not url:
        return None
    excerpt = len(extract) > 320
    if excerpt:
        cut = extract[:320]
        extract = cut.rsplit("。", 1)[0] + "。" if "。" in cut else cut + "…"
    return {"title": _text(payload.get("title"), 80), "text": extract, "url": url, "excerpt": excerpt,
            "source": "維基百科", "license": "CC BY-SA 4.0",
            "license_url": "https://creativecommons.org/licenses/by-sa/4.0/deed.zh-hant"}


def _meta(meta: dict, key: str) -> object:
    v = meta.get(key)
    return v.get("value") if isinstance(v, dict) else None


def pick_photos(payload: object) -> list[dict]:
    """維基共享資源的地理搜尋 → 照片（只要一般圖檔、有縮圖、有授權資訊的）；格式不對就當沒有。"""
    q = payload.get("query") if isinstance(payload, dict) else None
    pages = q.get("pages") if isinstance(q, dict) else None
    pages = [p for p in pages if isinstance(p, dict)] if isinstance(pages, list) else []
    pages.sort(key=lambda p: p.get("index") if isinstance(p.get("index"), int) else 0)
    out = []
    for p in pages:
        infos = p.get("imageinfo")
        info = infos[0] if isinstance(infos, list) and infos and isinstance(infos[0], dict) else {}
        if info.get("mime") not in ("image/jpeg", "image/png", "image/webp"):
            continue
        meta = info.get("extmetadata") if isinstance(info.get("extmetadata"), dict) else {}
        lic = _text(_meta(meta, "LicenseShortName"), 40)
        thumb, page = _thumb(info.get("thumburl")), _https(info.get("descriptionurl"))
        if not (thumb and page and lic):
            continue
        # 作者指定的署名（Attribution）優先，其次是作者（Artist）、提供者（Credit）
        who = _text(_meta(meta, "Attribution"), 160) or _text(_meta(meta, "Artist"), 160) or _text(_meta(meta, "Credit"), 160)
        out.append({"thumb": thumb, "page": page, "license": lic, "license_url": _https(_meta(meta, "LicenseUrl")),
                    "author": who or "（未署名）",
                    "title": _text(_meta(meta, "ObjectName") or str(p.get("title") or "").removeprefix("File:"), 80)})
        if len(out) >= MAX_PHOTOS:
            break
    return out


async def _fetch(name: str, lat: float, lon: float) -> dict:
    """介紹與照片分開查、分開防錯；任何一邊逾時或被擋（不是 200、404）就標成不完整（ok=False）。"""
    headers = {"User-Agent": UA, "Accept-Language": "zh-tw"}
    intro, photos, ok = None, [], True
    async with httpx.AsyncClient(timeout=8.0, headers=headers, follow_redirects=True,
                                 limits=httpx.Limits(max_connections=4)) as c:
        try:
            r = await c.get(WIKI_SUMMARY + quote(name, safe=""))
            if r.status_code == 200:
                intro = pick_intro(r.json(), lat, lon, name)
            elif r.status_code != 404:
                ok = False
        except Exception as e:  # noqa: BLE001 — 一邊出錯不影響另一邊
            ok = False
            log.warning("維基百科摘要取得失敗：%s", type(e).__name__)
        try:
            r = await c.get(COMMONS_API, params={
                "action": "query", "format": "json", "formatversion": "2",
                "generator": "geosearch", "ggscoord": f"{lat:.5f}|{lon:.5f}", "ggsradius": str(PHOTO_RADIUS_M),
                "ggsnamespace": "6", "ggslimit": "15",
                "prop": "imageinfo", "iiprop": "url|mime|extmetadata", "iiurlwidth": "480",
                "iiextmetadatafilter": "Artist|Attribution|Credit|LicenseShortName|LicenseUrl|ObjectName"})
            if r.status_code == 200:
                photos = pick_photos(r.json())
            else:
                ok = False
        except Exception as e:  # noqa: BLE001
            ok = False
            log.warning("維基共享資源照片取得失敗：%s", type(e).__name__)
    return {"intro": intro, "photos": photos, "ok": ok,
            "photo_source": "維基共享資源（Wikimedia Commons）" if photos else ""}


def _upstream_allowed(now: float, budget: str = "app") -> bool:
    """這份額度（app／seo）每分鐘最多 UPSTREAM_PER_MIN 次向維基媒體查詢；超過就先不查。"""
    q = _upstream.setdefault(budget, [])
    while q and q[0] <= now - 60:
        q.pop(0)
    if len(q) >= UPSTREAM_PER_MIN.get(budget, 15):
        return False
    q.append(now)
    return True


def _store(ck: tuple, now: float, result: dict) -> None:
    if len(_cache) >= CACHE_MAX:   # 先丟過期的，還太多就丟最舊的一半（不整個清空）
        alive = sorted(((k, v) for k, v in _cache.items() if now - v[0] < v[1]), key=lambda kv: kv[1][0])
        _cache.clear()
        _cache.update(alive[len(alive) // 2:] if len(alive) >= CACHE_MAX else alive)
    _cache[ck] = (now, CACHE_TTL if result.get("ok") else FAIL_TTL, result)


async def trail_media(name: str, lat: float, lon: float, budget: str = "app") -> dict:
    """一條步道或一座山的介紹與照片。同一個地方一天內只查一次、同時間的查詢共用；
    查詢失敗只記 5 分鐘；額度用完時回空的、不記（之後有額度就能查）。
    回傳的 ok 表示資料完整（網頁據此決定瀏覽器快取多久）。"""
    ck = (name, round(lat, 3), round(lon, 3))
    now = time.monotonic()
    hit = _cache.get(ck)
    if hit and now - hit[0] < hit[1]:
        return hit[2]
    task = _inflight.get(ck)
    if task is None:
        if not _upstream_allowed(now, budget):
            return {"intro": None, "photos": [], "ok": False, "photo_source": ""}
        task = asyncio.create_task(_fetch(name, lat, lon))
        _inflight[ck] = task
        task.add_done_callback(lambda t: _finished(ck, t))
    return await asyncio.shield(task)


def _finished(ck: tuple, task: asyncio.Task) -> None:
    """查完就存進快取（在工作本身完成時存：呼叫的人等太久先放棄了，結果也不會白查）。"""
    _inflight.pop(ck, None)
    if not task.cancelled() and task.exception() is None:
        _store(ck, time.monotonic(), task.result())


# ---- 分享預覽圖：維基媒體會擋 LINE、Facebook 抓預覽的程式（回 403），所以由本站抓來轉給它們 ----
OG_MAX_BYTES = 1_500_000
OG_CACHE_MAX = 200
OG_FETCH_PER_MIN = 30
_og_cache: dict[str, tuple[float, bytes, str]] = {}
_og_fetches: list[float] = []


async def og_image(thumb: str) -> tuple[bytes, str] | None:
    """抓一張維基媒體縮圖（只接受維基媒體圖片主機），快取一天；抓不到、太大或格式不對就回 None。"""
    url = _thumb(thumb)
    if not url:
        return None
    now = time.monotonic()
    hit = _og_cache.get(url)
    if hit and now - hit[0] < CACHE_TTL:
        return hit[1], hit[2]
    while _og_fetches and _og_fetches[0] <= now - 60:
        _og_fetches.pop(0)
    if len(_og_fetches) >= OG_FETCH_PER_MIN:
        return None
    _og_fetches.append(now)
    try:
        async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": UA}, follow_redirects=False) as c:
            r = await c.get(url)
    except httpx.HTTPError as e:
        log.warning("預覽圖取得失敗：%s", type(e).__name__)
        return None
    ctype = r.headers.get("content-type", "").split(";")[0].strip()
    if r.status_code != 200 or ctype not in ("image/jpeg", "image/png", "image/webp") or len(r.content) > OG_MAX_BYTES:
        return None
    if len(_og_cache) >= OG_CACHE_MAX:
        _og_cache.pop(next(iter(_og_cache)))   # 丟最早放進來的
    _og_cache[url] = (now, r.content, ctype)
    return r.content, ctype
