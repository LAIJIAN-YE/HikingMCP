"""缺額通知：盯著指定山屋的指定日期，空位夠時通知。

- 只在「不夠 → 夠」時通知一次；之後又被訂走再空出來，會再通知。
- 空位計算會扣掉排隊人數：抽籤期或已有人排隊遞補時，帳面上的「餘額」不代表新申請的人拿得到。
- 只讀取官網公開資料，不會代為申請。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import secrets
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .portal import FORESTRY_ALIASES, PARK_CABIN_PAGES, HikePortal, PortalError

KINDS = ("any", "beds", "tents")
MAX_DATES = 31
MIN_INTERVAL = 5 * 60
DEFAULT_INTERVAL = 15 * 60


def data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".cache")
    return Path(base) / "HikingMCP"


def watches_path() -> Path:
    return Path(os.environ["HIKING_WATCH_FILE"]) if os.environ.get("HIKING_WATCH_FILE") else data_dir() / "watches.json"


@dataclass
class Watch:
    id: str
    park: str
    cabin: str
    dates: list[str]
    need: int = 1
    kind: str = "any"
    created_at: str = ""
    last_check: str = ""
    last_error: str = ""
    # date -> {"remaining": int|None, "queued": int|None, "effective": int|None, "ok": bool}
    last_result: dict[str, dict] = field(default_factory=dict)
    notified: dict[str, bool] = field(default_factory=dict)

    def active_dates(self, today: dt.date | None = None) -> list[str]:
        today = today or dt.date.today()
        return [d for d in self.dates if d >= today.isoformat()]


@dataclass
class Event:
    id: str
    at: str
    watch_id: str
    park: str
    cabin: str
    date: str
    remaining: int | None
    queued: int | None
    effective: int | None
    need: int
    url: str


def _now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M")


def _norm_park(park: str) -> str:
    if any(a.lower() in park.lower() for a in FORESTRY_ALIASES):
        return "林業署"
    for name in PARK_CABIN_PAGES:
        if name in park:
            return name
    raise ValueError(f"park 必須是：{'、'.join([*PARK_CABIN_PAGES, '林業署'])}")


def _check_dates(dates: list[str]) -> list[str]:
    out = []
    for d in dates:
        try:
            out.append(dt.date.fromisoformat(d).isoformat())
        except ValueError as e:
            raise ValueError(f"日期格式要是 YYYY-MM-DD：{d}") from e
    out = sorted(set(out))
    if not out:
        raise ValueError("至少要有一個日期")
    if len(out) > MAX_DATES:
        raise ValueError(f"一次最多盯 {MAX_DATES} 天")
    if out[-1] < dt.date.today().isoformat():
        raise ValueError("日期都已經過了")
    return out


class WatchStore:
    """watches.json：{"watches": [...], "events": [...]}；events 只保留最近 200 筆。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or watches_path()
        self.watches: list[Watch] = []
        self.events: list[Event] = []
        self.load()

    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        self.watches = [Watch(**w) for w in raw.get("watches", []) if isinstance(w, dict)]
        self.events = [Event(**e) for e in raw.get("events", []) if isinstance(e, dict)]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        payload = {"watches": [asdict(w) for w in self.watches], "events": [asdict(e) for e in self.events[-200:]]}
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def add(self, park: str, cabin: str, dates: list[str], need: int = 1, kind: str = "any") -> Watch:
        if kind not in KINDS:
            raise ValueError(f"kind 必須是 {KINDS}")
        if not 1 <= int(need) <= 50:
            raise ValueError("人數要在 1 到 50 之間")
        if not cabin.strip():
            raise ValueError("要指定山屋")
        w = Watch(
            id=secrets.token_hex(4), park=_norm_park(park), cabin=cabin.strip(), dates=_check_dates(dates),
            need=int(need), kind=kind, created_at=_now(),
        )
        self.watches.append(w)
        self.save()
        return w

    def remove(self, watch_id: str) -> bool:
        before = len(self.watches)
        self.watches = [w for w in self.watches if w.id != watch_id]
        if len(self.watches) != before:
            self.save()
            return True
        return False

    def prune(self) -> None:
        """刪掉日期全部過期的通知。"""
        self.watches = [w for w in self.watches if w.active_dates()]


def _remaining(day: dict, kind: str) -> int | None:
    beds, tents = day.get("beds"), day.get("tents")
    if kind == "beds":
        return beds
    if kind == "tents":
        return tents
    if beds is None and tents is None:
        return None
    return (beds or 0) + (tents or 0)


async def _calendar(portal: HikePortal, park: str, cabin: str, year: int, month: int) -> tuple[str, dict[str, dict]]:
    """回傳 (官網山屋名稱, {date: {"beds", "tents", "queued", "url"}})。"""
    if park == "林業署":
        name, days = await portal.forestry_cabin_calendar(cabin, year, month, fresh=True)
        out = {}
        for d in days:
            beds = tents = None
            for f in d["facilities"]:
                if "營地" in f["facility"]:
                    tents = f["remaining"]
                else:
                    beds = f["remaining"]
            out[d["date"]] = {"beds": beds, "tents": tents, "queued": None, "url": "https://hike.taiwan.gov.tw/bed_0.aspx"}
        return name, out
    name, days = await portal.cabin_calendar(park, cabin, year, month, fresh=True)
    return name, {
        d.date: {"beds": d.remaining_beds, "tents": d.remaining_tents, "queued": d.queued, "url": d.detail_url}
        for d in days
    }


async def check_all(store: WatchStore, portal: HikePortal) -> list[Event]:
    """檢查所有通知，回傳這次新產生的事件（並存檔）。同一個山屋同一個月只查一次。"""
    store.prune()
    months: dict[tuple[str, str, int, int], tuple[str, dict] | str] = {}
    for w in store.watches:
        for d in w.active_dates():
            y, m = int(d[:4]), int(d[5:7])
            months.setdefault((w.park, w.cabin, y, m), "")
    for key in months:
        try:
            months[key] = await _calendar(portal, *key)
        except PortalError as e:
            months[key] = str(e)

    new: list[Event] = []
    now = _now()
    for w in store.watches:
        w.last_check, w.last_error = now, ""
        query_name, official_name = w.cabin, w.cabin
        for d in w.active_dates():
            got = months[(w.park, query_name, int(d[:4]), int(d[5:7]))]
            if isinstance(got, str):
                w.last_error = got
                continue
            official_name, days = got
            day = days.get(d)
            if day is None:  # 尚未開放申請或已截止
                w.last_result[d] = {"remaining": None, "queued": None, "effective": None, "ok": False}
                w.notified[d] = False
                continue
            remaining = _remaining(day, w.kind)
            queued = day.get("queued")
            effective = None if remaining is None else remaining - (queued or 0)
            ok = effective is not None and effective >= w.need
            w.last_result[d] = {"remaining": remaining, "queued": queued, "effective": effective, "ok": ok}
            if ok and not w.notified.get(d):
                ev = Event(
                    id=secrets.token_hex(4), at=now, watch_id=w.id, park=w.park, cabin=w.cabin, date=d,
                    remaining=remaining, queued=queued, effective=effective, need=w.need, url=day["url"],
                )
                store.events.append(ev)
                new.append(ev)
            w.notified[d] = ok
        w.cabin = official_name  # 之後用官網的完整名稱（例如「嘉明湖」→「嘉明湖山屋/營地」）
    store.save()
    return new


def describe(ev: Event) -> tuple[str, str]:
    """通知的標題與內文。"""
    title = f"{ev.cabin} {ev.date[5:].replace('-', '/')} 有空位"
    q = f"，排隊 {ev.queued} 人" if ev.queued else ""
    body = f"剩 {ev.remaining} 位{q}，扣掉排隊還有 {ev.effective} 位（你要 {ev.need} 位）。點這裡到官網申請。"
    return title, body
