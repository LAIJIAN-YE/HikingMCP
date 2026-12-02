"""我的百岳：記錄爬過哪些山、算完成度、推薦下一座。

沒有登入機制，改用「匿名個人代碼」區分使用者：
- 代碼像 K7QM-3XRP-9TWD（12 碼、去掉 0/O/1/I/L 等易混字元，約 60 位元）。
- 伺服器只用代碼的 SHA-256 當檔名，資料夾被看到也還原不出代碼。
- 不帶代碼時用本機預設檔（%LOCALAPPDATA%\\HikingMCP\\baiyue-progress.json），給只在本機用的 MCP。
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import secrets
import tempfile
from collections import defaultdict
from pathlib import Path

from .baiyue import ABC_ORDER, PeakPlan, load_peaks

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)   # 用 fullmatch：不接受結尾換行、非 ASCII 數字
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"  # 去掉 0 O 1 I L
CODE_LEN = 12


def _data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".cache")
    return Path(os.environ.get("HIKING_DATA_DIR") or Path(base) / "HikingMCP")


def progress_path() -> Path:
    """本機預設進度檔（沒有代碼時使用）。"""
    if os.environ.get("HIKING_PROGRESS_FILE"):
        return Path(os.environ["HIKING_PROGRESS_FILE"])
    return _data_dir() / "baiyue-progress.json"


def new_code() -> str:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))
    return f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"


def normalize_code(code: str) -> str:
    """接受大小寫、空白、有沒有破折號；把易混字元換成正確的（O→0 不存在，所以 O 視為錯）。回傳標準格式或丟 ValueError。"""
    raw = re.sub(r"[\s\-]", "", code or "").upper()
    if len(raw) != CODE_LEN or any(c not in CODE_ALPHABET for c in raw):
        raise ValueError("代碼格式不對：應為 12 個英數字，例如 K7QM-3XRP-9TWD")
    return f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"


def users_dir() -> Path:
    return _data_dir() / "users"


def user_progress_path(code: str) -> Path:
    digest = hashlib.sha256(normalize_code(code).encode()).hexdigest()
    return users_dir() / f"{digest}.json"


def create_user() -> str:
    """產生一組新代碼並建立空白進度檔（避免和已存在的撞號）。"""
    for _ in range(10):
        code = new_code()
        path = user_progress_path(code)
        if not path.exists():
            save_progress({}, path)
            return code
    raise RuntimeError("無法產生不重複的代碼")


def user_exists(code: str) -> bool:
    return user_progress_path(code).exists()


def load_progress(path: Path | None = None) -> dict[str, dict]:
    """回傳 {山名: {"date": "YYYY-MM-DD" 或 ""}}。檔案不存在或壞掉時回傳空的。"""
    path = path or progress_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    climbed = data.get("climbed", {}) if isinstance(data, dict) else {}
    return {k: v for k, v in climbed.items() if isinstance(v, dict)}


def _valid_date(date: str) -> bool:
    if not _DATE.fullmatch(date):
        return False
    try:
        _dt.date.fromisoformat(date)
    except ValueError:
        return False
    return True


def load_small_progress(path: Path | None = None) -> dict[str, dict]:
    """小百岳進度：{"編號": {"date": ...}}（編號 1～100 的字串）。"""
    path = path or progress_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    small = data.get("small", {}) if isinstance(data, dict) else {}
    return {k: v for k, v in small.items() if isinstance(v, dict) and k.isascii() and k.isdigit() and 1 <= int(k) <= 100}


def _clean_small(small: dict) -> dict[str, dict]:
    if not isinstance(small, dict):
        raise ValueError("小百岳格式錯誤")
    clean: dict[str, dict] = {}
    for no, info in small.items():
        no = str(no)
        if not (no.isdigit() and 1 <= int(no) <= 100 and no == str(int(no))):
            raise ValueError(f"不是小百岳編號：{no[:10]}")
        if info is not None and not isinstance(info, dict):
            raise ValueError(f"格式錯誤：小百岳 {no}")
        date = (info or {}).get("date", "") or ""
        if not isinstance(date, str) or (date and not _valid_date(date)):
            raise ValueError(f"日期格式要是 YYYY-MM-DD：小百岳 {no}")
        clean[no] = {"date": date}
    return clean


def save_progress(climbed: dict[str, dict], path: Path | None = None, small: dict | None = None) -> dict[str, dict]:
    """驗證後寫入：只接受百岳清單裡的山名，日期須為 YYYY-MM-DD 或空白。
    small 是小百岳進度（編號 → 日期）；沒給就保留檔案裡原本的。"""
    path = path or progress_path()
    small_clean = _clean_small(small) if small is not None else load_small_progress(path)
    names = {p["name"] for p in load_peaks()}
    clean: dict[str, dict] = {}
    for name, info in climbed.items():
        if name not in names:
            raise ValueError(f"不是百岳：{str(name)[:20]}")
        if info is not None and not isinstance(info, dict):
            raise ValueError(f"格式錯誤：{name}")
        date = (info or {}).get("date", "") or ""
        if not isinstance(date, str):
            raise ValueError(f"日期格式要是 YYYY-MM-DD：{name}")
        if date and not _valid_date(date):
            raise ValueError(f"日期格式要是 YYYY-MM-DD：{name} {date}")
        clean[name] = {"date": date}
    path.parent.mkdir(parents=True, exist_ok=True)
    # 每次用不同的暫存檔名，同一組代碼同時存兩次也不會互相蓋到暫存檔
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.stem[:16], suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps({"climbed": clean, "small": small_clean}, ensure_ascii=False, indent=1))
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return clean


def _grade(p: PeakPlan) -> int:
    try:
        return int(p.grade)
    except (TypeError, ValueError):
        return 4


def summarize(plans: list[PeakPlan], climbed: dict[str, dict], top: int = 3) -> dict:
    """完成度、各分區進度、下一座建議。"""
    done = [p for p in plans if p.name in climbed]
    areas: dict[str, dict] = defaultdict(lambda: {"done": 0, "total": 0})
    for p in plans:
        areas[p.area]["total"] += 1
        if p.name in climbed:
            areas[p.area]["done"] += 1

    candidates = []
    for p in plans:
        if p.name in climbed or p.coverage == "未找到":
            continue
        a = areas[p.area]
        open_now = any(r["can_apply"] == "可申請" and r["today_status"] == "本日開放" for r in p.routes)
        reasons = []
        score = 0.0
        if 0 < a["done"] < a["total"]:
            score += 3 * a["done"] / a["total"] + 1
            reasons.append(f"{p.area}已完成 {a['done']}/{a['total']} 座，順路補齊")
        siblings = a["total"] - a["done"]
        if siblings >= 3:
            score += 0.5
            reasons.append(f"同分區還有 {siblings} 座，一趟可以連走")
        g = _grade(p)
        level = ABC_ORDER.get(p.abc)
        if level:  # 以 A/B/C/C+ 為主，沒有時才用國家公園 0～6 級
            score += (5 - level) * 0.8
            reasons.append(f"難度 {p.abc} 級（步道分級第 {g} 級）")
        else:
            score += (6 - g) * 0.6
            reasons.append(f"難度第 {g} 級")
        if p.no_permit:
            score += 1.2
            reasons.append("不用申請，說走就走")
        elif open_now:
            score += 1
            reasons.append("路線目前可申請且開放")
        else:
            score -= 1.5
            reasons.append("路線目前不可申請或今天關閉")
        if p.cabins:
            reasons.append(f"沿線山屋：{'、'.join(c['name'] for c in p.cabins[:3])}")
        candidates.append((score, -p.rank, p, reasons))
    candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)

    return {
        "done": len(done),
        "total": len(plans),
        "percent": round(len(done) * 100 / len(plans), 1) if plans else 0,
        "highest": max(done, key=lambda p: float(p.height_m or 0)).name if done else "",
        "areas": [{"area": k, **v} for k, v in sorted(areas.items(), key=lambda kv: (-kv[1]["done"] / kv[1]["total"], kv[0]))],
        "suggestions": [
            {"name": p.name, "rank": p.rank, "area": p.area, "grade": p.grade, "abc": p.abc, "height_m": p.height_m,
             "reasons": reasons, "cabins": p.cabins, "routes": p.routes[:3], "no_permit": p.no_permit}
            for _, _, p, reasons in candidates[:top]
        ],
    }
