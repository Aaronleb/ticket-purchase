# -*- coding: UTF-8 -*-
"""tools/analyze_timing.py 的日志解析与分位数汇总。"""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "analyze_timing", ROOT / "tools" / "analyze_timing.py"
)
assert SPEC and SPEC.loader
analyze_timing = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(analyze_timing)


def timing_line(total_ms, release_to_submit_ms, over_budget=()):
    payload = {
        "flow": "fast",
        "flow_label": "极速模式",
        "total_ms": total_ms,
        "key_path_ms": {
            "release_to_buy_tap_ms": 50,
            "buy_tap_to_confirm_page_ms": 900,
            "confirm_page_to_submit_tap_ms": 300,
            "submit_tap_to_result_ms": 100,
            "release_to_submit_ms": release_to_submit_ms,
        },
        "over_budget": list(over_budget),
    }
    return "[耗时] 点击立即提交：1.00 秒\n[TIMING] " + json.dumps(payload) + "\n"


def test_parse_records_ignores_noise_and_bad_json():
    records = analyze_timing.parse_records(
        [
            "普通日志\n",
            "[TIMING] not-json\n",
            timing_line(1500, 1300),
        ]
    )

    assert len(records) == 1
    assert records[0]["total_ms"] == 1500


def test_summarize_percentiles_and_over_budget():
    records = [
        {"total_ms": 1000, "key_path_ms": {"release_to_submit_ms": 800}},
        {"total_ms": 2000, "key_path_ms": {"release_to_submit_ms": 1800}},
        {
            "total_ms": 3000,
            "key_path_ms": {"release_to_submit_ms": 2800},
            "over_budget": ["buy_tap_to_confirm_page_ms"],
        },
    ]

    summary = analyze_timing.summarize(records)

    assert summary["runs"] == 3
    assert summary["over_budget_runs"] == 1
    assert summary["release_to_submit_ms"]["p50_ms"] == 1800
    assert summary["release_to_submit_ms"]["p95_ms"] == 2800
    assert summary["release_to_submit_ms"]["max_ms"] == 2800
    assert summary["total_ms"]["p50_ms"] == 2000


def test_cli_json_reads_file(tmp_path, capsys):
    log = tmp_path / "run.log"
    log.write_text(timing_line(1500, 1300), encoding="utf-8")

    code = analyze_timing.main([str(log), "--json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["runs"] == 1
    assert payload["records"][0]["total_ms"] == 1500
