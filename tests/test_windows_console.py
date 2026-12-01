import windows_console


def test_parse_timing_line_reads_json_after_prefix():
    payload = windows_console.parse_timing_line('[TIMING] {"flow": "fast", "total_ms": 1200, "stages": []}')
    assert payload["flow"] == "fast"
    assert payload["total_ms"] == 1200


def test_parse_timing_line_ignores_other_logs():
    assert windows_console.parse_timing_line("普通日志") is None
    assert windows_console.parse_timing_line("[TIMING] {") is None


def test_format_timing_lists_stages():
    text = windows_console.format_timing(
        {
            "flow": "fast",
            "total_ms": 1500,
            "stages": [{"label": "票档页", "ms": 600}],
        }
    )
    assert "极速模式" in text
    assert "1.50 秒" in text
    assert "票档页" in text


def test_format_check_report_marks_failures():
    text = windows_console.format_check_report(
        {
            "ok": False,
            "checks": [
                {"ok": True, "label": "ADB", "message": "已找到"},
                {"ok": False, "label": "设备", "message": "未连接"},
            ],
        }
    )
    assert text.startswith("环境检查未通过")
    assert "失败  设备: 未连接" in text
