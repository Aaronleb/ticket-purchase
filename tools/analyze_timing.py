#!/usr/bin/env python3
# -*- coding: UTF-8 -*-
"""汇总大麦安卓日志里的 [TIMING] 行，输出关键路径的分位数和超预算次数。

用法：
    python tools/analyze_timing.py .runtime/web-console.log
    cat run.log | python tools/analyze_timing.py
    python tools/analyze_timing.py run.log --json

只读取日志文本，不连接设备，也不修改订单。
"""
from __future__ import annotations

import argparse
import json
import sys


PREFIX = "[TIMING] "
KEY_NAMES = (
    ("release_to_buy_tap_ms", "放行→底栏"),
    ("buy_tap_to_confirm_page_ms", "底栏→确认页"),
    ("confirm_page_to_submit_tap_ms", "确认页→提交"),
    ("submit_tap_to_result_ms", "提交→结果"),
    ("release_to_submit_ms", "放行→提交"),
)


def parse_records(lines) -> list[dict]:
    records = []
    for line in lines:
        index = line.find(PREFIX)
        if index < 0:
            continue
        try:
            payload = json.loads(line[index + len(PREFIX) :].strip())
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            records.append(payload)
    return records


def _percentile(values: list[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * ratio)))
    return float(ordered[index])


def summarize(records: list[dict]) -> dict:
    values = {name: [] for name, _ in KEY_NAMES}
    totals = []
    for record in records:
        totals.append(float(record.get("total_ms") or 0))
        key_path = record.get("key_path_ms") or {}
        for name, _ in KEY_NAMES:
            value = key_path.get(name)
            if value is not None:
                values[name].append(float(value))
    summary = {}
    for name, label in KEY_NAMES:
        items = values[name]
        summary[name] = {
            "label": label,
            "samples": len(items),
            "p50_ms": round(_percentile(items, 0.50)),
            "p95_ms": round(_percentile(items, 0.95)),
            "max_ms": round(max(items)) if items else 0,
        }
    summary["total_ms"] = {
        "label": "总耗时",
        "samples": len(totals),
        "p50_ms": round(_percentile(totals, 0.50)),
        "p95_ms": round(_percentile(totals, 0.95)),
        "max_ms": round(max(totals)) if totals else 0,
    }
    summary["runs"] = len(records)
    summary["over_budget_runs"] = sum(
        1 for record in records if record.get("over_budget")
    )
    return summary


def print_report(records: list[dict], summary: dict) -> None:
    if not records:
        print("没有找到 [TIMING] 记录。")
        return
    print(f"共 {summary['runs']} 次运行，超预算 {summary['over_budget_runs']} 次\n")
    print("最近一次关键路径：")
    latest = records[-1]
    key_path = latest.get("key_path_ms") or {}
    for name, label in KEY_NAMES:
        value = key_path.get(name)
        if value is not None:
            print(f"  {label}: {value} ms")
    print(f"  总耗时: {latest.get('total_ms', 0)} ms")
    if latest.get("over_budget"):
        print("  超预算: " + "、".join(latest["over_budget"]))
    print("\n分位数：")
    print("  阶段               样本   p50      p95      max")
    for name in [name for name, _ in KEY_NAMES] + ["total_ms"]:
        item = summary[name]
        print(
            f"  {item['label']:<16} {item['samples']:>4} "
            f"{item['p50_ms']:>7} {item['p95_ms']:>8} {item['max_ms']:>8}"
        )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="汇总日志中的 [TIMING] 记录")
    parser.add_argument("log", nargs="?", help="日志文件；省略时读 stdin")
    parser.add_argument("--json", action="store_true", help="只输出 JSON 汇总")
    arguments = parser.parse_args(argv)

    if arguments.log:
        with open(arguments.log, "r", encoding="utf-8", errors="replace") as handle:
            records = parse_records(handle)
    else:
        records = parse_records(sys.stdin)
    summary = summarize(records)
    if arguments.json:
        print(json.dumps({"summary": summary, "records": records}, ensure_ascii=False, indent=2))
    else:
        print_report(records, summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
