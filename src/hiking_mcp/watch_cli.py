"""hiking-watch：在命令列檢查缺額通知，可以掛到 Windows 工作排程器，網頁沒開也會檢查。

    hiking-watch              檢查一次，有空位就跳出 Windows 通知
    hiking-watch --loop       每 15 分鐘檢查一次（--interval 改秒數，最少 300）
    hiking-watch --list       列出目前的通知設定與最近結果
    hiking-watch --test       送一則測試通知，確認系統通知能顯示
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from .notify import toast
from .portal import HikePortal
from .watch import DEFAULT_INTERVAL, MIN_INTERVAL, WatchStore, check_all, describe


def _print_list(store: WatchStore) -> None:
    if not store.watches:
        print("目前沒有缺額通知。可以在網頁的山屋名額點日期後按「有空位時通知我」，或請 Claude 幫你設定。")
        return
    for w in store.watches:
        kind = {"any": "床位或營位", "beds": "床位", "tents": "營位"}[w.kind]
        print(f"[{w.id}] {w.park} {w.cabin}：{', '.join(w.active_dates())}，需要 {w.need} 個{kind}")
        if w.last_check:
            print(f"    上次檢查 {w.last_check}" + (f"，錯誤：{w.last_error}" if w.last_error else ""))
        for d, r in sorted(w.last_result.items()):
            if d in w.active_dates() and r.get("remaining") is not None:
                print(f"    {d}：剩 {r['remaining']}，排隊 {r.get('queued') or 0}，可用 {r['effective']} {'✓' if r['ok'] else ''}")


async def _check_once(store: WatchStore, portal: HikePortal) -> int:
    events = await check_all(store, portal)
    for ev in events:
        title, body = describe(ev)
        ok, err = toast(title, body, ev.url)
        print(f"{title}：{body}" + ("" if ok else f"（系統通知失敗：{err}）"))
    if not events:
        print(f"檢查完成，沒有新的空位（{len(store.watches)} 個通知）。")
    return len(events)


async def _main(args: argparse.Namespace) -> int:
    store = WatchStore()
    if args.list:
        _print_list(store)
        return 0
    if args.test:
        ok, err = toast("缺額通知測試", "看到這則就代表系統通知可以正常顯示。", "https://hike.taiwan.gov.tw/")
        print("已送出測試通知。" if ok else f"系統通知失敗：{err}")
        return 0 if ok else 1
    portal = HikePortal()
    try:
        if not args.loop:
            await _check_once(store, portal)
            return 0
        interval = max(MIN_INTERVAL, args.interval)
        print(f"每 {interval // 60} 分鐘檢查一次，按 Ctrl+C 停止。")
        while True:
            store.load()  # 網頁或 Claude 可能新增了通知
            await _check_once(store, portal)
            await asyncio.sleep(interval)
    finally:
        await portal.aclose()


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    logging.getLogger("httpx").setLevel(logging.WARNING)
    ap = argparse.ArgumentParser(prog="hiking-watch", description="山屋名額通知")
    ap.add_argument("--loop", action="store_true", help="持續檢查")
    ap.add_argument("--interval", type=int, default=DEFAULT_INTERVAL, help="檢查間隔秒數（最少 300）")
    ap.add_argument("--list", action="store_true", help="列出通知設定")
    ap.add_argument("--test", action="store_true", help="送一則測試通知")
    try:
        sys.exit(asyncio.run(_main(ap.parse_args())))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
