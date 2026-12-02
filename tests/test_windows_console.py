import sys
import threading

import pytest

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


def test_config_layout_fits_a_small_laptop():
    """1366×768 扣掉边框后，配置区大约 700×620，坐标和保存按钮仍在卡片内。"""
    hidden = windows_console.layout_config_positions(700, 620, server_visible=False)
    shown = windows_console.layout_config_positions(700, 620, server_visible=True)
    for spots in (hidden, shown):
        assert spots["fits"] is True
        for key in ("buy_well", "confirm_well", "submit_well", "save_button", "calibrate_button", "negative_button"):
            _x, y, _w, h = spots[key]
            assert y + h <= 620
        assert spots["buy_well"][1] < spots["save_button"][1]
        assert spots["save_button"][1] < spots["calibrate_button"][1]
        assert spots["calibrate_button"][1] == spots["negative_button"][1]
        assert spots["save_button"][2] > spots["calibrate_button"][2]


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


class _Store:
    def load(self):
        return {
            "server_url": "http://127.0.0.1:4723",
            "device_name": "phone",
            "platform_version": "14",
            "ticket_count": 2,
            "price": "1280",
            "sell_start_time": "2026-12-01T19:30:00",
            "if_commit_order": True,
            "fast_mode": True,
            "buy_point": "100,200",
            "confirm_point": "300,400",
            "submit_point": "500,600",
        }


class _Manager:
    def logs(self):
        return [
            {
                "time": "12:00:00",
                "text": '[TIMING] {"flow": "fast", "total_ms": 800, "stages": [{"label": "票档页", "ms": 200}]}',
            }
        ]


class _App:
    def __init__(self):
        self.android_store = _Store()
        self.manager = _Manager()

    def status(self):
        return {
            "phase": "idle",
            "message": "就绪",
            "managed_appium": True,
            "runtime": {"state": "ready"},
        }


@pytest.mark.skipif(sys.platform != "win32", reason="WinForms 只在 Windows 上构建")
def test_native_console_constructs_without_message_loop():
    """建好窗口并走一遍显示后的赋值，用来抓住 Python.NET 3 的类型转换错误。"""
    import ctypes

    # 主线程必须是 STA，否则 WinForms 创建控件会失败。要在加载 CLR 之前调用。
    ctypes.windll.ole32.CoInitializeEx(None, 2)
    saved = windows_console.run_native_console(_App(), start=False)
    assert saved["ticket_count"] == 2
    assert saved["price"] == "1280"
    assert saved["sell_start_time"] == "2026-12-01T19:30:00"
    assert saved["if_commit_order"] is True
    assert saved["fast_mode"] is True
    assert saved["device_name"] == "phone"


@pytest.mark.skipif(sys.platform != "win32", reason="WinForms 只在 Windows 上构建")
def test_background_result_can_be_dispatched_to_the_ui_thread():
    import ctypes

    ctypes.windll.ole32.CoInitializeEx(None, 2)
    from System.Windows.Forms import Application, Form

    form = Form()
    called = threading.Event()
    try:
        form.CreateControl()
        _ = form.Handle
        thread = threading.Thread(
            target=lambda: windows_console.begin_ui_invoke(form, called.set)
        )
        thread.start()
        thread.join(timeout=2)
        assert not thread.is_alive()
        for _ in range(20):
            Application.DoEvents()
            if called.wait(0.05):
                break
        assert called.is_set()
    finally:
        form.Dispose()
