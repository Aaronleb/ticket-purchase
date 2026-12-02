# -*- coding: UTF-8 -*-
"""跨进程提交意图日志。

抢票最危险的状态不是“没抢到”，而是“点击已经发出，但进程不知道结果”：
崩溃、断电、adb 超时、用户手动关窗，都可能让下一次运行再次提交。

这里用一份原子落盘的 active intent 记录“本设备已经准备提交/已经提交”：

- 提交前先写 intent 并 fsync，再点击；
- 只要 intent 还是 active，本设备后续运行一律禁止自动提交，只能核验订单；
- 用户在大麦 App 确认“已支付 / 已取消 / 确无订单”后，用 CLI 归档并清除。

状态目录默认在用户数据目录，不写仓库；可用 ``DAMAI_STATE_DIR`` 覆盖。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import uuid
from datetime import datetime
from pathlib import Path


SCHEMA_VERSION = 1
RESOLUTIONS = ("paid", "cancelled", "confirmed-no-order")
STATE_ENV = "DAMAI_STATE_DIR"


class SubmitJournalError(RuntimeError):
    pass


class SubmitIntentActive(SubmitJournalError):
    """本设备已有未归档的提交意图，禁止再次提交。"""


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def default_state_dir() -> Path:
    override = os.environ.get(STATE_ENV)
    if override:
        return Path(override).expanduser().resolve()
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "DamaiAndroid" / "state"
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        return (Path(base) if base else home / "AppData" / "Local") / "DamaiAndroid" / "state"
    return home / ".local" / "state" / "damai"


def _device_key(device: str) -> str:
    value = (device or "").strip()
    if not value:
        raise SubmitJournalError("设备名为空，无法定位提交日志")
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def intent_dir(state_dir: Path | str | None = None) -> Path:
    return Path(state_dir or default_state_dir()) / "submit-intents"


def active_path(device: str, state_dir: Path | str | None = None) -> Path:
    return intent_dir(state_dir) / f"{_device_key(device)}.json"


def history_path(state_dir: Path | str | None = None) -> Path:
    return intent_dir(state_dir) / "history.jsonl"


def _sanitize_target(target: dict | None) -> dict:
    if not isinstance(target, dict):
        return {}
    allowed = (
        "device_name",
        "keyword",
        "city",
        "date",
        "price",
        "ticket_count",
        "users",
        "sell_start_time",
    )
    payload = {}
    for key in allowed:
        value = target.get(key)
        if value in (None, "", [], 0):
            continue
        payload[key] = value
    return payload


def _atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.stem}-", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        # 目录项也 fsync，避免掉电后只留下旧文件或空目录
        try:
            directory_fd = os.open(path.parent, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _read_json(path: Path) -> dict | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        raise SubmitJournalError(f"读取提交日志失败：{path}：{exc}") from exc
    if not isinstance(payload, dict):
        raise SubmitJournalError(f"提交日志格式不正确：{path}")
    return payload


def load_active_intent(
    device: str, state_dir: Path | str | None = None
) -> dict | None:
    """返回本设备的 active intent；没有或已归档时返回 None。"""
    payload = _read_json(active_path(device, state_dir))
    if not payload:
        return None
    if payload.get("state") != "active":
        return None
    if payload.get("device") not in (None, device):
        # 理论上一个文件只对应一台设备；出现不一致时宁可拦住，不自动放行
        return payload
    return payload


def begin_submit(
    device: str,
    target: dict | None = None,
    state_dir: Path | str | None = None,
) -> dict:
    """在真正点击提交前写入 active intent；已存在时拒绝。"""
    existing = load_active_intent(device, state_dir)
    if existing:
        raise SubmitIntentActive(
            f"设备 {device} 已有未归档的提交意图：{existing.get('intent_id')}"
        )
    payload = {
        "schema_version": SCHEMA_VERSION,
        "intent_id": str(uuid.uuid4()),
        "device": device,
        "state": "active",
        "created_at": _now(),
        "submit_attempted_at": None,
        "attempts": 0,
        "target": _sanitize_target(target),
        "last_error": None,
    }
    _atomic_write(active_path(device, state_dir), payload)
    return payload


def mark_submit_attempted(
    intent: dict,
    state_dir: Path | str | None = None,
    error: str | None = None,
) -> dict:
    """记录“点击已发出”。失败时不删除 active，下一次仍会被拦住。"""
    device = str(intent.get("device") or "")
    path = active_path(device, state_dir)
    current = _read_json(path)
    if not current:
        raise SubmitJournalError("提交意图已不存在，无法记录提交动作")
    if current.get("intent_id") != intent.get("intent_id"):
        raise SubmitJournalError("提交意图已被替换，拒绝记录提交动作")
    current["submit_attempted_at"] = _now()
    current["attempts"] = int(current.get("attempts") or 0) + 1
    if error:
        current["last_error"] = str(error)
    _atomic_write(path, current)
    return current


def acknowledge(
    device: str,
    intent_id: str,
    resolution: str,
    state_dir: Path | str | None = None,
    note: str | None = None,
) -> dict:
    """人工确认订单状态后归档 active intent。"""
    if resolution not in RESOLUTIONS:
        raise SubmitJournalError(
            f"resolution 必须是 {', '.join(RESOLUTIONS)} 之一"
        )
    path = active_path(device, state_dir)
    current = _read_json(path)
    if not current:
        raise SubmitJournalError(f"设备 {device} 没有未归档的提交意图")
    if current.get("intent_id") != intent_id:
        raise SubmitJournalError("intent_id 不匹配，拒绝归档")
    current["state"] = "acknowledged"
    current["resolution"] = resolution
    current["acknowledged_at"] = _now()
    if note:
        current["note"] = str(note)

    history = history_path(state_dir)
    history.parent.mkdir(parents=True, exist_ok=True)
    with history.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(current, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    path.unlink(missing_ok=True)
    return current


def describe(intent: dict | None) -> str:
    if not intent:
        return "没有未归档的提交意图"
    target = intent.get("target") or {}
    parts = [
        f"intent_id={intent.get('intent_id')}",
        f"device={intent.get('device')}",
        f"created_at={intent.get('created_at')}",
    ]
    if intent.get("submit_attempted_at"):
        parts.append(f"submit_attempted_at={intent.get('submit_attempted_at')}")
    if target:
        parts.append("target=" + json.dumps(target, ensure_ascii=False))
    return "；".join(parts)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m damai_appium.submit_journal",
        description="查看/归档大麦安卓端的跨进程提交意图",
    )
    parser.add_argument(
        "--state-dir",
        default=None,
        help=f"状态目录；默认 {default_state_dir()}，也可用 {STATE_ENV} 覆盖",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    status = subparsers.add_parser("status", help="查看本设备 active intent")
    status.add_argument("--device", required=True, help="adb 设备序列号")

    ack = subparsers.add_parser("acknowledge", help="确认订单状态后归档")
    ack.add_argument("--device", required=True, help="adb 设备序列号")
    ack.add_argument("--intent-id", required=True, help="status 显示的完整 UUID")
    ack.add_argument("--resolution", required=True, choices=RESOLUTIONS)
    ack.add_argument("--note", default=None, help="可选备注")
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    state_dir = Path(arguments.state_dir).expanduser() if arguments.state_dir else None
    try:
        if arguments.command == "status":
            intent = load_active_intent(arguments.device, state_dir)
            print(describe(intent))
            if intent:
                print(json.dumps(intent, ensure_ascii=False, indent=2))
            return 0 if intent else 1
        if arguments.command == "acknowledge":
            intent = acknowledge(
                arguments.device,
                arguments.intent_id,
                arguments.resolution,
                state_dir,
                arguments.note,
            )
            print("已归档：" + describe(intent))
            return 0
    except SubmitJournalError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
