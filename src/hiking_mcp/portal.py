"""臺灣登山申請一站式服務網（hike.taiwan.gov.tw）的唯讀查詢客戶端。

網站是 ASP.NET WebForms，沒有公開 API：查詢要先 GET 取得 __VIEWSTATE，再帶著它 POST postback。
本模組只做查詢，不送出任何申請，也不處理個人資料。
"""

from __future__ import annotations

import contextvars
import time
from typing import Any

import httpx

from . import parsers as p

BASE_URL = p.BASE_URL
USER_AGENT = "Mozilla/5.0 (compatible; HikingMCP/0.1; read-only)"
CALENDAR_TTL = 10 * 60  # 名額變動快，月曆只快取 10 分鐘

# 國家公園宿營地查詢頁
PARK_CABIN_PAGES = {
    "玉山": "bed_6.aspx",
    "雪霸": "bed_1.aspx",
    "太魯閣": "bed_4.aspx",
}
# 林業及自然保育署宿營地查詢頁（天池、向陽、嘉明湖、檜谷）
FORESTRY_CABIN_PAGE = "bed_0.aspx"
FORESTRY_ALIASES = ("林業署", "林業及自然保育署", "林保署", "林務局", "forestry")

PARK_ALIASES = {
    "玉山": "玉山", "玉管處": "玉山", "yushan": "玉山",
    "雪霸": "雪霸", "雪管處": "雪霸", "雪山": "雪霸", "shei-pa": "雪霸", "sheipa": "雪霸",
    "太魯閣": "太魯閣", "太管處": "太魯閣", "taroko": "太魯閣",
}


class PortalError(RuntimeError):
    pass


class SiteErrorPage(PortalError):
    """官網回傳「系統維護中」頁面（官網維護或伺服器端例外）。"""


def _is_error_page(html: str) -> bool:
    return "系統維護中" in html[:3000] and "con_title" not in html


def resolve_park(park: str) -> str:
    key = park.strip().lower()
    for alias, name in PARK_ALIASES.items():
        if alias.lower() == key or alias in park:
            return name
    raise PortalError(f"不支援的國家公園：{park}。可用：{', '.join(PARK_CABIN_PAGES)}")


# 背景預先抓取時設定：在這個 task 裡，還剩這麼多秒就到期的快取視為已過期、重新抓。
# contextvar 只影響預抓的 task，同時間使用者的請求照樣拿到還沒到期的舊資料，不用等。
_refresh_margin: contextvars.ContextVar[float] = contextvars.ContextVar("refresh_margin", default=0.0)


class _TTLCache:
    def __init__(self) -> None:
        self._data: dict[str, tuple[float, Any]] = {}

    def get(self, key: str) -> Any | None:
        hit = self._data.get(key)
        if hit and hit[0] > time.monotonic() + _refresh_margin.get():
            return hit[1]
        return None

    MAX_ITEMS = 5000

    def set(self, key: str, value: Any, ttl: float) -> None:
        now = time.monotonic()
        if len(self._data) >= self.MAX_ITEMS:  # 先丟過期的；還是太多就丟最早到期的一半
            self._data = {k: v for k, v in self._data.items() if v[0] > now}
            if len(self._data) >= self.MAX_ITEMS:
                keep = sorted(self._data.items(), key=lambda kv: kv[1][0])[len(self._data) // 2:]
                self._data = dict(keep)
        self._data[key] = (now + ttl, value)


class HikePortal:
    def __init__(self, client: httpx.AsyncClient | None = None, cache: _TTLCache | None = None) -> None:
        self._client = client or httpx.AsyncClient(
            base_url=BASE_URL,
            timeout=httpx.Timeout(30.0),
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "zh-TW,zh;q=0.9"},
        )
        self._cache = cache if cache is not None else _TTLCache()

    async def aclose(self) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------ HTTP 基礎

    async def _get(self, path: str) -> str:
        try:
            r = await self._client.get(path)
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise PortalError(f"連線一站式服務網失敗（{path}）：{e}") from e
        if _is_error_page(r.text):
            raise SiteErrorPage("一站式服務網目前顯示「系統維護中」，請稍後再試。")
        return r.text

    async def _page(self, path: str) -> str:
        """查詢起點頁面（含 __VIEWSTATE）快取 10 分鐘，每次查月曆可少打一次官網。"""
        key = f"page:{path}"
        html = self._cache.get(key)
        if html is None:
            html = await self._get(path)
            self._cache.set(key, html, ttl=10 * 60)
        return html

    async def _postback(self, path: str, html: str, target: str, **fields: str) -> str:
        form = p.aspnet_form(p.soup(html))
        form.update(fields)
        form["__EVENTTARGET"] = target
        form["__EVENTARGUMENT"] = ""
        try:
            r = await self._client.post(path, data=form)
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise PortalError(f"連線一站式服務網失敗（{path}）：{e}") from e
        if _is_error_page(r.text):
            # 官網發生例外時會回傳「系統維護中」頁面
            raise SiteErrorPage("一站式服務網回傳「系統維護中」錯誤頁。")
        return r.text

    # ------------------------------------------------------------ 路線

    async def routes(self) -> list[p.Route]:
        cached = self._cache.get("routes")
        if cached is not None:
            return cached
        first = await self._get("open.aspx")
        html = await self._postback("open.aspx", first, "ctl00$con$btnselect", **{"ctl00$con$line": ""})
        routes = p.parse_routes(html)
        if not routes:
            raise PortalError("讀不到路線清單，網站版面可能已改版。")
        self._cache.set("routes", routes, ttl=15 * 60)
        return routes

    async def route_note(self, note_url: str) -> str:
        if not note_url:
            return ""
        cached = self._cache.get(note_url)
        if cached is not None:
            return cached
        note = p.parse_route_note(await self._get(note_url))
        self._cache.set(note_url, note, ttl=60 * 60)
        return note

    # ------------------------------------------------------------ 公告

    async def news(self, page: int = 1) -> list[p.NewsItem]:
        key = f"news:{page}"
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        items = p.parse_news(await self._get(f"news_0.aspx?Page={page}" if page > 1 else "news_0.aspx"))
        self._cache.set(key, items, ttl=10 * 60)
        return items

    async def news_detail(self, news_id: int) -> str:
        return p.parse_news_detail(await self._get(f"news_0_1.aspx?id={news_id}"))

    # ------------------------------------------------------------ 山屋

    async def cabins(self, park: str) -> list[p.Cabin]:
        name = resolve_park(park)
        key = f"cabins:{name}"
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        cabins = p.parse_cabin_list(await self._get(PARK_CABIN_PAGES[name]))
        self._cache.set(key, cabins, ttl=60 * 60)
        return cabins

    async def cabin_calendar(
        self, park: str, cabin: str, year: int, month: int, fresh: bool = False
    ) -> tuple[str, list[p.CabinDay]]:
        name = resolve_park(park)
        key = f"cal:{name}:{cabin}:{year}-{month}"
        cached = None if fresh else self._cache.get(key)
        if cached is not None:
            return cached
        path = PARK_CABIN_PAGES[name]
        html = await self._page(path)
        cabins = p.parse_cabin_list(html)
        match = _find_cabin(cabins, cabin)
        try:
            html = await self._postback(path, html, match.postback_target)
        except SiteErrorPage as e:
            raise PortalError(
                f"官網查詢「{match.name}」時回傳「系統維護中」錯誤頁；在官網直接點這個宿營地也一樣，"
                "是官網端的問題（可能目前不開放申請）。"
            ) from e
        if p.selected_year_month(html) is None:
            raise PortalError(f"官網沒有提供「{match.name}」的月曆，可能目前不開放申請。")
        html = await self._goto_month(path, html, year, month)
        result = (match.name, p.parse_cabin_calendar(html))
        self._cache.set(key, result, ttl=CALENDAR_TTL)
        return result

    async def forestry_cabin_names(self) -> list[str]:
        cached = self._cache.get("forestry")
        if cached is None:
            cached = p.parse_forestry_cabin_options(await self._get(FORESTRY_CABIN_PAGE))
            self._cache.set("forestry", cached, ttl=60 * 60)
        return list(cached)

    async def forestry_cabin_calendar(
        self, cabin: str, year: int, month: int, fresh: bool = False
    ) -> tuple[str, list[dict]]:
        key = f"fcal:{cabin}:{year}-{month}"
        cached = None if fresh else self._cache.get(key)
        if cached is not None:
            return cached
        html = await self._page(FORESTRY_CABIN_PAGE)
        options = p.parse_forestry_cabin_options(html)
        name = _match_name(list(options), cabin)
        html = await self._postback(
            FORESTRY_CABIN_PAGE, html, "ctl00$con$btnsearch", **{"ctl00$con$rooms": options[name]}
        )
        html = await self._goto_month(FORESTRY_CABIN_PAGE, html, year, month)
        result = (name, p.parse_forestry_calendar(html))
        self._cache.set(key, result, ttl=CALENDAR_TTL)
        return result

    async def _goto_month(self, path: str, html: str, year: int, month: int) -> str:
        """先直接切換年月下拉選單；不成功再用「下個月/上個月」逐月切換。"""
        if p.selected_year_month(html) != (year, month):
            html2 = await self._postback(
                path, html, "ctl00$con$ddlMonth",
                **{"ctl00$con$ddlYear": str(year), "ctl00$con$ddlMonth": str(month)},
            )
            if p.selected_year_month(html2) == (year, month):
                html = html2
        for _ in range(24):
            cur = p.selected_year_month(html)
            if cur is None or cur == (year, month):
                break
            step = "ctl00$con$lbDownMonth" if cur < (year, month) else "ctl00$con$lbUpMonth"
            html = await self._postback(path, html, step)
        if p.selected_year_month(html) != (year, month):
            raise PortalError(f"無法切換到 {year}-{month:02d} 的月曆（可能超出網站提供的年份範圍）。")
        return html

    async def warm(self, within: float) -> None:
        """背景預先抓取：路線、各園區山屋清單、林業署山屋、百岳規劃；還剩 within 秒內到期的才重抓。"""
        token = _refresh_margin.set(within)
        try:
            await self.routes()
            await self.all_cabin_names()
            await self.baiyue()
        finally:
            _refresh_margin.reset(token)

    async def all_cabin_names(self) -> dict[str, list[str]]:
        names = {park: [c.name for c in await self.cabins(park)] for park in PARK_CABIN_PAGES}
        names["林業署"] = await self.forestry_cabin_names()
        return names

    async def baiyue(self):
        """百岳 → 申請路線與山屋（路線狀態即時，快取 15 分鐘）。"""
        from .baiyue import plan_peaks

        cached = self._cache.get("baiyue")
        if cached is None:
            cached = plan_peaks(await self.routes(), await self.all_cabin_names())
            self._cache.set("baiyue", cached, ttl=15 * 60)
        return cached

    # ------------------------------------------------------------ 單日往返

    async def day_trip_quotas(self) -> list[p.DayTripQuota]:
        cached = self._cache.get("daytrip")
        if cached is not None:
            return cached
        quotas = p.parse_day_trip_quotas(await self._get("bed_7.aspx"))
        self._cache.set("daytrip", quotas, ttl=60 * 60)
        return quotas


def _match_name(names: list[str], query: str) -> str:
    q = query.strip()
    if q in names:
        return q
    partial = [n for n in names if q in n or n.split("/")[0] in q]
    if len(partial) == 1:
        return partial[0]
    if partial:
        raise PortalError(f"「{query}」符合多個宿營地：{'、'.join(partial)}，請指定完整名稱。")
    raise PortalError(f"找不到宿營地「{query}」。可用的有：{'、'.join(names)}")


def _find_cabin(cabins: list[p.Cabin], query: str) -> p.Cabin:
    name = _match_name([c.name for c in cabins], query)
    return next(c for c in cabins if c.name == name)
