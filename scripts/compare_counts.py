"""每月資料更新的把關：比較這次重抓的筆數和 git 裡上一版，任何一份少超過 10% 就失敗（不開 PR）。

上游偶爾只回部分資料（Overpass 逾時、開放資料平台維護），筆數突然變少多半是抓壞了，不是真的少了。
輸出 Markdown 表格到標準輸出，給 PR 說明用。
執行：python scripts/compare_counts.py [--max-drop 0.10]
"""

from __future__ import annotations

import json
import subprocess  # nosec B404 — 只呼叫固定的 git 指令
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = "src/hiking_mcp/data"
# 檔名 → 取出清單的鍵
SETS = {
    "forest_trails.json": "trails",
    "small100.json": "peaks",
    "hotsprings.json": "springs",
    "mid_peaks.json": "peaks",
    "osm_trails.json": "trails",
    "traverses.json": "trails",
    "poi.json": None,
    "forest_tracks.json": None,
}


def count(obj: object, key: str | None) -> int:
    if key and isinstance(obj, dict):
        obj = obj.get(key, [])
    if isinstance(obj, dict):
        # poi、forest_tracks 這類以編號為鍵的資料：數最外層裡最大的那個集合
        sizes = [len(v) for v in obj.values() if isinstance(v, (list, dict))]
        return max(sizes) if sizes else len(obj)
    return len(obj) if isinstance(obj, list) else 0


def old_json(name: str) -> object | None:
    try:
        out = subprocess.run(["git", "show", f"HEAD:{DATA}/{name}"], cwd=ROOT, capture_output=True,  # nosec B603 B607
                             check=True).stdout
        return json.loads(out)
    except (subprocess.CalledProcessError, ValueError, FileNotFoundError):
        return None


def main() -> int:
    max_drop = float(sys.argv[sys.argv.index("--max-drop") + 1]) if "--max-drop" in sys.argv else 0.10
    rows, bad = [], []
    for name, key in SETS.items():
        path = ROOT / DATA / name
        if not path.exists():
            continue
        new = count(json.loads(path.read_text(encoding="utf-8")), key)
        old_obj = old_json(name)
        old = count(old_obj, key) if old_obj is not None else None
        mark = ""
        if old and new < old * (1 - max_drop):
            mark = "⚠ 少太多"
            bad.append(name)
        rows.append(f"| {name} | {old if old is not None else '—'} | {new} | {mark} |")
    print("| 資料 | 上一版 | 這次 | |\n|---|---|---|---|\n" + "\n".join(rows))
    if bad:
        print(f"\n筆數比上一版少超過 {max_drop:.0%}：{'、'.join(bad)}；可能是上游只回部分資料，這次不更新。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
