"""Windows 系統通知（toast）。用 Windows PowerShell 5.1 內建的 WinRT API，不需要額外套件。

標題、內文、網址都透過環境變數傳進 PowerShell，並在 PowerShell 內做 XML 跳脫，
所以山屋名稱裡的特殊字元不會被當成指令或 XML。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

_PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$t = [Security.SecurityElement]::Escape($env:HIKE_TOAST_TITLE)
$b = [Security.SecurityElement]::Escape($env:HIKE_TOAST_BODY)
$u = [Security.SecurityElement]::Escape($env:HIKE_TOAST_URL)
$launch = ''
if ($u) { $launch = " activationType='protocol' launch='$u'" }
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml("<toast$launch><visual><binding template='ToastGeneric'><text>$t</text><text>$b</text></binding></visual><audio src='ms-winsoundevent:Notification.Default'/></toast>")
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


def toast(title: str, body: str, url: str = "") -> tuple[bool, str]:
    """顯示 Windows 通知。回傳 (成功與否, 錯誤訊息)。非 Windows 或環境變數 HIKING_NO_TOAST=1 時不顯示。"""
    if os.environ.get("HIKING_NO_TOAST") == "1":
        return False, "已用 HIKING_NO_TOAST 關閉系統通知"
    if sys.platform != "win32":
        return False, "系統通知只支援 Windows"
    exe = shutil.which("powershell.exe") or shutil.which("powershell")
    if not exe:
        return False, "找不到 Windows PowerShell"
    env = {**os.environ, "HIKE_TOAST_TITLE": title, "HIKE_TOAST_BODY": body,
           "HIKE_TOAST_URL": url if url.startswith("https://") else ""}
    try:
        r = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _PS_SCRIPT],
            env=env, capture_output=True, text=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    if r.returncode != 0:
        return False, (r.stderr or r.stdout).strip()[:300]
    return True, ""
