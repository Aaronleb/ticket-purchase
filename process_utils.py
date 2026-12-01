from __future__ import annotations

import os
import signal
import subprocess
import sys


def no_window_kwargs() -> dict:
    """Stop Windows from opening a console for adb.exe, node.exe and taskkill.

    A windowed PyInstaller app has no console. Each console-subsystem child
    otherwise allocates a new black window for the life of that process.
    """
    if os.name != "nt":
        return {}
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    startupinfo_type = getattr(subprocess, "STARTUPINFO", None)
    if startupinfo_type is None:
        return {"creationflags": creationflags}
    startupinfo = startupinfo_type()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": creationflags, "startupinfo": startupinfo}


def background_popen_kwargs() -> dict:
    if os.name == "nt":
        kwargs = no_window_kwargs()
        kwargs["creationflags"] |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        return kwargs
    return {"start_new_session": True}


def terminate_process_tree(proc, timeout: float = 4) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            **no_window_kwargs(),
        )
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            proc.kill()
        else:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
        proc.wait(timeout=2)


def unblock_downloaded_binaries(roots=None) -> int:
    """去掉浏览器下载带上的 Zone.Identifier，否则 Python.Runtime.dll 无法解析导出。

    从网页下载的 zip 解压后，DLL 会被标记为来自网络。Windows 仍能打开文件，
    但拒绝解析 ``Python.Runtime.Loader.Initialize``，pythonnet 就在这里启动失败。
    """
    if os.name != "nt":
        return 0
    if roots is None:
        roots = _frozen_runtime_dirs()
    cleared = 0
    seen = set()
    for root in roots:
        root = os.path.abspath(root)
        if root in seen or not os.path.isdir(root):
            continue
        seen.add(root)
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                if not name.lower().endswith((".dll", ".pyd")):
                    continue
                zone = os.path.join(dirpath, name) + ":Zone.Identifier"
                try:
                    os.remove(zone)
                except OSError:
                    continue
                cleared += 1
    return cleared


def _frozen_runtime_dirs() -> list[str]:
    if not getattr(sys, "frozen", False):
        return []
    bases = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bases.append(meipass)
    bases.append(os.path.dirname(os.path.abspath(sys.executable)))
    relatives = (
        os.path.join("pythonnet", "runtime"),
        "clr_loader",
        os.path.join("_internal", "pythonnet", "runtime"),
        os.path.join("_internal", "clr_loader"),
    )
    found = []
    for base in bases:
        for relative in relatives:
            path = os.path.join(base, relative)
            if os.path.isdir(path):
                found.append(path)
    return found
