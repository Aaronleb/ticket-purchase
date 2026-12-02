# -*- coding: UTF-8 -*-
"""设备画像与坐标有效性校验。

大麦安卓链路是“按坐标点击”的，换机、换分辨率、换导航栏都会让坐标失效。
这里在开抢前把设备信息读出来，并拒绝明显越界的坐标；比开售后盲点安全。
"""
from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class DeviceProfile:
    serial: str
    model: str = ""
    android: str = ""
    sdk: str = ""
    width: int = 0
    height: int = 0
    damai_version: str = ""
    errors: tuple[str, ...] = field(default_factory=tuple)

    @property
    def screen(self) -> tuple[int, int]:
        return self.width, self.height

    def to_dict(self) -> dict:
        return asdict(self)

    def summary(self) -> str:
        screen = f"{self.width}x{self.height}" if self.width and self.height else "未知分辨率"
        parts = [
            self.model or "未知机型",
            f"Android {self.android}" if self.android else "Android 版本未知",
            screen,
        ]
        if self.damai_version:
            parts.append(f"大麦 {self.damai_version}")
        return " / ".join(parts)


def _run(adb: str, serial: str, *args: str, timeout: float = 8.0) -> str:
    try:
        result = subprocess.run(
            [adb, "-s", serial, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout or ""


def _parse_size(output: str) -> tuple[int, int]:
    match = re.search(r"(?:Physical size|Override size):\s*(\d+)x(\d+)", output)
    if not match:
        match = re.search(r"(\d+)x(\d+)", output)
    if not match:
        return 0, 0
    return int(match.group(1)), int(match.group(2))


def _parse_version(output: str) -> str:
    match = re.search(r"versionName=([^\s]+)", output)
    return match.group(1) if match else ""


def detect(serial: str, adb: str | None = None) -> DeviceProfile:
    """读取设备型号、Android 版本、物理分辨率和安装的大麦版本。"""
    serial = (serial or "").strip()
    if not serial:
        return DeviceProfile(serial="", errors=("设备名为空",))
    executable = adb or shutil.which("adb") or "adb"
    if not shutil.which(executable) and not Path(executable).is_file():
        return DeviceProfile(serial=serial, errors=("未找到 adb",))

    errors: list[str] = []
    width, height = _parse_size(_run(executable, serial, "shell", "wm", "size"))
    if not width or not height:
        errors.append("读取屏幕分辨率失败")
    model = _run(executable, serial, "shell", "getprop", "ro.product.model").strip()
    android = _run(executable, serial, "shell", "getprop", "ro.build.version.release").strip()
    sdk = _run(executable, serial, "shell", "getprop", "ro.build.version.sdk").strip()
    damai_version = _parse_version(
        _run(executable, serial, "shell", "dumpsys", "package", "cn.damai")
    )
    if not damai_version:
        errors.append("读取大麦版本失败（可能未安装）")
    return DeviceProfile(
        serial=serial,
        model=model,
        android=android,
        sdk=sdk,
        width=width,
        height=height,
        damai_version=damai_version,
        errors=tuple(errors),
    )


def parse_point(value: str) -> tuple[int, int] | None:
    match = re.match(r"^\s*(\d+)\s*[,x]\s*(\d+)\s*$", value or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def validate_points(profile: DeviceProfile, points: dict[str, str]) -> list[str]:
    """校验配置里的坐标是否落在当前屏幕内；空坐标跳过。"""
    if not profile.width or not profile.height:
        return []
    errors = []
    for name, value in points.items():
        if not str(value or "").strip():
            continue
        parsed = parse_point(str(value))
        if parsed is None:
            errors.append(f"{name} 格式应为 x,y：{value}")
            continue
        x, y = parsed
        if not (0 <= x < profile.width and 0 <= y < profile.height):
            errors.append(
                f"{name}={value} 超出当前屏幕 {profile.width}x{profile.height}，"
                "请重新校准"
            )
    return errors
