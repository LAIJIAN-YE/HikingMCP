"""把一站式服務網的 HTML 解析成資料。全部是純函式，方便用離線 fixture 測試。"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

BASE_URL = "https://hike.taiwan.gov.tw/"

# open.aspx 的圖例：可否申請 / 路線現況
_APPLY_ICON = {"fa-check": "可申請", "fa-times": "不可申請"}
_STATUS_ICON = {"fa-check-circle": "本日開放", "fa-ban": "本日關閉"}

# open.aspx「是否須要申請」四個欄位
PERMIT_COLUMNS = {
    "入園證": "入園許可證（國家公園）",
    "林業及自然保育署自然保護留區": "自然保護(留)區進入許可（林業及自然保育署）",
    "林業及自然保育署住宿": "山屋/營地住宿（林業及自然保育署）",
    "警政署入山證": "入山許可證（警政署）",
}


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def _text(node: Tag | None) -> str:
    if node is None:
        return ""
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


def _abs(href: str) -> str:
    """轉成絕對網址；只接受一站式服務網本身的 https 網址，其他（例如 javascript:）一律丟掉。"""
    url = urljoin(BASE_URL, (href or "").strip())
    return url if url.startswith(BASE_URL) else ""


def aspnet_form(page: BeautifulSoup) -> dict[str, str]:
    """取出 ASP.NET WebForms 回傳 postback 所需的隱藏欄位與下拉選單目前的值。"""
    form = {i["name"]: i.get("value", "") for i in page.select("input[type=hidden][name]")}
    for sel in page.select("select[name]"):
        opt = sel.select_one("option[selected]") or sel.select_one("option")
        form[sel["name"]] = opt.get("value", "") if opt else ""
    return form


# ---------------------------------------------------------------- 路線開放狀態


@dataclass
class Route:
    route_id: str
    agency: str
    main_route: str
    name: str
    can_apply: str
    today_status: str
    required_permits: list[str]
    level: str
    intro_url: str = ""
    apply_url: str = ""
    note_url: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _icon_label(cell: Tag | None, mapping: dict[str, str]) -> str:
    if cell is None:
        return ""
    icon = cell.select_one("i")
    if icon is None:
        return _text(cell)
    for cls in icon.get("class", []):
        if cls in mapping:
            return mapping[cls]
    return " ".join(icon.get("class", []))


def parse_routes(html: str) -> list[Route]:
    """解析 open.aspx（查詢「全部路線」後）的路線表格。"""
    page = soup(html)
    routes: list[Route] = []
    for name_cell in page.select("td[data-th='路線名稱']"):
        tr = name_cell.parent
        cell = lambda k: tr.select_one(f"td[data-th='{k}']")  # noqa: E731
        links = {a.get_text(strip=True): a["href"] for a in tr.select("td[data-th='功能'] a[href]")}
        level_a = tr.select_one("td[data-th='登山路線難度等級'] a")
        intro = next((h for h in links.values() if "information_1.aspx" in h), "")
        apply = next((h for h in links.values() if "apply_1.aspx" in h), "")
        note = next((h for h in links.values() if "linenote.aspx" in h), "")
        m = re.search(r"(?:c_id|search)=(\d+)", intro or apply or note)
        if not m:
            hid = tr.select_one("input[name$='$f_id']")
            route_id = hid.get("value", "") if hid else ""
        else:
            route_id = m.group(1)
        permits = [label for col, label in PERMIT_COLUMNS.items() if _text(cell(col)).upper() == "V"]
        routes.append(
            Route(
                route_id=route_id,
                agency=_text(cell("機關")),
                main_route=_text(cell("登山主路線")),
                name=_text(name_cell),
                can_apply=_icon_label(cell("可否申請"), _APPLY_ICON),
                today_status=_icon_label(cell("路線現況"), _STATUS_ICON),
                required_permits=permits,
                level=_text(level_a) if level_a else _text(cell("登山路線難度等級")),
                intro_url=_abs(intro) if intro else "",
                apply_url=_abs(apply) if apply else "",
                note_url=_abs(note) if note else "",
            )
        )
    return routes


def parse_route_note(html: str) -> str:
    """解析 linenote.aspx 的登山路線備註。"""
    page = soup(html)
    for t in page.select("script, style"):
        t.decompose()
    text = _text(page.body or page)
    return re.sub(r"^登山路線備註\s*", "", text).strip()


# ---------------------------------------------------------------- 最新消息


@dataclass
class NewsItem:
    publisher: str
    date: str
    title: str
    url: str
    pinned: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_news(html: str) -> list[NewsItem]:
    """解析 news_0.aspx 的消息清單。"""
    page = soup(html)
    items: list[NewsItem] = []
    for a in page.select("a[href*='news_0_1.aspx']"):
        tr = a.find_parent("tr")
        cells = [_text(td) for td in tr.select("td")] if tr is not None else []
        date = next((c for c in cells if _DATE_RE.match(c)), "")
        publisher = cells[0] if cells and cells[0] != date else ""
        title = _text(a)
        pinned = "[置頂]" in title
        items.append(
            NewsItem(
                publisher=publisher,
                date=date,
                title=title.replace("[置頂]", "").strip(),
                url=_abs(a["href"]),
                pinned=pinned,
            )
        )
    return items


def parse_news_detail(html: str) -> str:
    page = soup(html)
    for t in page.select("script, style, nav, header, footer"):
        t.decompose()
    main = page.select_one(".card_main") or page.select_one("main") or page.body
    text = _text(main)
    # 去掉網站選單與頁尾，只留公告本文
    m = re.search(r"RSS 最新消息 (.*?)(?: Previous Next| 回列表頁| Copyright ©)", text)
    return m.group(1).strip() if m else text


# ---------------------------------------------------------------- 山屋 / 宿營地


@dataclass
class Cabin:
    name: str
    weekday_capacity: list[str]
    holiday_capacity: list[str]
    note: str
    postback_target: str = field(default="", repr=False)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("postback_target", None)
        return d


_POSTBACK_RE = re.compile(r"__doPostBack\('([^']+)'")


def parse_cabin_list(html: str) -> list[Cabin]:
    """解析國家公園宿營地查詢頁（bed_6 玉山 / bed_1 雪霸 / bed_4 太魯閣）的宿營地清單。"""
    page = soup(html)
    cabins: list[Cabin] = []
    for a in page.select("a[href*='Repeater_List'][href*='$name']"):
        tr = a.find_parent("tr")
        if tr is None:
            continue
        m = _POSTBACK_RE.search(a["href"])
        nums = [_text(td) for td in tr.select("td")][1:]
        note_cell = tr.select("td")[-1] if tr.select("td") else None
        note = _text(note_cell)
        values = [n for n in nums if re.fullmatch(r"\d+", n)]
        half = len(values) // 2
        cabins.append(
            Cabin(
                name=_text(a),
                weekday_capacity=values[:half],
                holiday_capacity=values[half:],
                note=re.sub(r"\.\.\.more$", "…", note) if not re.fullmatch(r"[\d ]*", note) else "",
                postback_target=m.group(1) if m else "",
            )
        )
    return cabins


@dataclass
class CabinDay:
    date: str
    status: str  # 有餘額 / 額滿 / 未開放
    remaining_beds: int | None
    remaining_tents: int | None
    queued: int | None
    reviewing: int | None
    approved: int | None
    foreign_reserved: str = ""
    detail_url: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _int_after(label: str, text: str) -> int | None:
    m = re.search(re.escape(label) + r"\s*(\d+)", text)
    return int(m.group(1)) if m else None


def _first_int(labels: tuple[str, ...], text: str) -> int | None:
    """各園區用詞不同（玉山：排隊預約/審核中/核准入園；太魯閣、雪霸：候補/待處理/已通過），取第一個找得到的。"""
    found = [v for v in (_int_after(lb, text) for lb in labels) if v is not None]
    return sum(found) if found else None


def selected_year_month(html: str) -> tuple[int, int] | None:
    page = soup(html)
    y = page.select_one("#con_ddlYear option[selected]")
    m = page.select_one("#con_ddlMonth option[selected]")
    if not (y and m):
        return None
    return int(y.get("value") or y.text), int(m.get("value") or m.text)


def parse_cabin_calendar(html: str) -> list[CabinDay]:
    """解析宿營地月曆：每天的餘額、排隊、審核中、核准入園。"""
    page = soup(html)
    days: list[CabinDay] = []
    seen: set[str] = set()
    for a in page.select("a[href*='sdate=']"):
        date = re.search(r"sdate=([\d-]+)", a["href"]).group(1)
        if date in seen:
            continue
        seen.add(date)
        # 玉山把數字放在 <a> 外面的同一格；太魯閣/雪霸放在 <a> 裡面
        cell = a.find_parent("td") or a.parent
        text = _text(cell)
        beds = tents = None
        if "餘額" in text:
            m2 = re.search(r"餘額\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)", text)
            m1 = re.search(r"餘額\s*(\d+)", text)
            if m2:
                beds, tents = int(m2.group(1)), int(m2.group(2))
            elif m1:
                beds = int(m1.group(1))
            status = "有餘額" if (beds or 0) + (tents or 0) > 0 else "額滿"
        elif "額滿" in text:
            beds, tents, status = 0, 0, "額滿"
        else:
            status = re.sub(r"^\d+\s*", "", text) or "未開放"
        foreign = re.search(r"外籍提前\s*([\d+]+)", text)
        days.append(
            CabinDay(
                date=date,
                status=status,
                remaining_beds=beds,
                remaining_tents=tents,
                queued=_first_int(("排隊預約", "候補", "待系統排定"), text),
                reviewing=_first_int(("審核中", "待處理", "補件"), text),
                approved=_first_int(("核准入園", "已通過"), text),
                foreign_reserved=foreign.group(1) if foreign else "",
                detail_url=_abs(a["href"]),
            )
        )
    return days


def parse_forestry_cabin_options(html: str) -> dict[str, str]:
    """林業署宿營地查詢頁（bed_0）的下拉選單：名稱 -> 代碼。"""
    page = soup(html)
    return {
        _text(o): o.get("value", "")
        for o in page.select("select[name='ctl00$con$rooms'] option")
        if o.get("value")
    }


def parse_forestry_calendar(html: str) -> list[dict]:
    """解析林業署宿營地月曆：每天每個設施（山屋床位、營地）的剩餘數量與現在申請數。"""
    ym = selected_year_month(html)
    if ym is None:
        return []
    year, month = ym
    page = soup(html)
    days: list[dict] = []
    for cc in page.select("span[id^='con_cc_']"):
        td = cc.find_parent("td")
        day_p = td.select_one("span[id^='con_cb_'] p") if td else None
        if not day_p or not cc.get_text(strip=True):
            continue
        day = int(_text(day_p))
        facilities = []
        for b in cc.select("b"):
            chunk = []
            for sib in b.next_siblings:
                if getattr(sib, "name", None) in ("b", "hr"):
                    break
                chunk.append(sib.get_text(" ", strip=True) if hasattr(sib, "get_text") else str(sib))
            text = " ".join(chunk)
            facilities.append(
                {
                    "facility": _text(b),
                    "remaining": _int_after("剩餘數量", text),
                    "applied": _int_after("現在申請數", text),
                }
            )
        remaining = sum(f["remaining"] or 0 for f in facilities)
        days.append(
            {
                "date": f"{year:04d}-{month:02d}-{day:02d}",
                "status": "有餘額" if remaining > 0 else "額滿",
                "facilities": facilities,
            }
        )
    return days


# ---------------------------------------------------------------- 單日往返承載量


@dataclass
class DayTripQuota:
    name: str
    weekday_capacity: str
    holiday_capacity: str
    note: str

    def to_dict(self) -> dict:
        return asdict(self)


def parse_day_trip_quotas(html: str) -> list[DayTripQuota]:
    page = soup(html)
    out: list[DayTripQuota] = []
    for a in page.select("a[href*='Repeater_List'][href*='$name']"):
        tr = a.find_parent("tr")
        if tr is None:
            continue
        cells = [_text(td) for td in tr.select("td")]
        out.append(
            DayTripQuota(
                name=_text(a),
                weekday_capacity=cells[1] if len(cells) > 1 else "",
                holiday_capacity=cells[2] if len(cells) > 2 else "",
                note=re.sub(r"\.\.\.more$", "…", cells[3]) if len(cells) > 3 else "",
            )
        )
    return out
