# -*- coding: UTF-8 -*-
"""极速模式：确定只点一次，提交绝不重复。"""
import json
import time
import xml.etree.ElementTree as ET
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from damai_appium.config import Config
from damai_appium.damai_app_v2 import ConfirmationError, DamaiBot
from damai_appium import submit_journal


def make_bot(commit=True):
    bot = DamaiBot.__new__(DamaiBot)
    bot.config = SimpleNamespace(
        device_name="test-device",
        keyword="test-show",
        city="",
        date="",
        price="480元",
        users=["测试观演人"],
        ticket_count=2,
        sell_start_time="2026-12-02T20:00:00+08:00",
        confirm_point="950,2562",
        submit_point="941,2563",
        if_commit_order=commit,
        submit_settle_seconds=0,
    )
    bot._started_at = time.perf_counter()
    bot._submit_attempted = False
    bot._state_dir = None
    bot._submit_intent = None
    bot._buy_bar_point = Mock(return_value=(764, 2557))
    bot._tap_buy_bar_until_next_page = Mock(return_value="NcovSkuActivity")
    bot._wait_drawn = Mock()
    bot._mark = Mock()
    bot._adb_tap = Mock()
    bot._confirm_snapshot = Mock(return_value=None)
    bot._confirm_button_still_visible = Mock(return_value=True)
    bot._foreground_activity = Mock(return_value="cn.damai/.trade.order.DmOrderActivity")
    bot._order_page_ready = Mock(return_value=True)
    return bot


def tapped(bot):
    return [call.args for call in bot._adb_tap.call_args_list]


def test_foreground_activity_tolerates_none_stdout():
    """adb 输出意外为 None 时不能把 None 送进正则。"""
    bot = DamaiBot.__new__(DamaiBot)
    bot._adb = Mock(return_value=SimpleNamespace(stdout=None))

    assert bot._foreground_activity() == ""


def test_adb_size_tolerates_none_stdout():
    bot = DamaiBot.__new__(DamaiBot)
    bot._adb = Mock(return_value=SimpleNamespace(stdout=None))

    assert bot._adb_size() == (1080, 2412)


def test_extract_xml_tolerates_none_output():
    assert DamaiBot._extract_xml(None) == ""


def test_normal_path_clicks_confirm_and_submit_once():
    bot = make_bot()
    bot._wait_any_activity = Mock(return_value="DmOrderActivity")
    bot._wait_activity_gone = Mock(return_value=True)

    assert bot._run_fast() is True

    assert tapped(bot) == [(950, 2562), (941, 2563)]
    assert bot._submit_verified is True


def test_confirm_retries_once_when_first_tap_lost():
    """预约模式：首次确定没反应时补点一次，但不做 OCR 选票档。"""
    bot = make_bot()
    bot._wait_any_activity = Mock(side_effect=["", "DmOrderActivity"])
    bot._foreground_activity = Mock(return_value="cn.damai/.sku.NcovSkuActivity")
    bot._wait_activity_gone = Mock(return_value=True)

    bot._run_fast()

    assert tapped(bot) == [(950, 2562), (950, 2562), (941, 2563)]


def test_confirm_does_not_retry_when_order_page_already_visible():
    """超时时确认页已经出现，只是 Activity 轮询没赶上：绝不能再点一次确定。"""
    bot = make_bot()
    bot._wait_any_activity = Mock(return_value="")
    bot._foreground_activity = Mock(return_value="cn.damai/.DmOrderActivity")
    bot._wait_activity_gone = Mock(return_value=True)

    bot._run_fast()

    assert tapped(bot) == [(950, 2562), (941, 2563)]


def test_confirm_does_not_tap_during_page_transition():
    """topResumedActivity 为空/切换中时只等，不补点确定。"""
    bot = make_bot()
    bot._wait_any_activity = Mock(side_effect=["", "DmOrderActivity"])
    bot._foreground_activity = Mock(return_value="")
    bot._wait_activity_gone = Mock(return_value=True)

    bot._run_fast()

    assert tapped(bot) == [(950, 2562), (941, 2563)]
    assert bot._wait_any_activity.call_count == 2


def test_submit_is_clicked_once_even_when_order_page_stays():
    """提交后页面不离开也不能补点，否则就是重复提交。"""
    bot = make_bot()
    bot._wait_any_activity = Mock(return_value="DmOrderActivity")
    bot._wait_activity_gone = Mock(return_value=False)
    bot._inspect_confirm_failure = Mock(return_value=None)

    bot._run_fast()

    assert tapped(bot) == [(950, 2562), (941, 2563)]
    assert bot._submit_attempted is True
    assert bot._submit_verified is False


def test_submit_failure_saves_evidence_and_reports_dialog(tmp_path, monkeypatch, capsys):
    """提交没生效时保存截图/控件树，并把浮层里的大麦提示翻译成原因。"""
    xml = ET.fromstring(
        """
        <hierarchy>
          <node text="请选择实名观演人" />
          <node text="确定" />
        </hierarchy>
        """
    )
    monkeypatch.setattr(
        "damai_appium.damai_app_v2._PROJECT_ROOT", tmp_path
    )
    bot = make_bot()
    bot._wait_any_activity = Mock(return_value="DmOrderActivity")
    bot._wait_activity_gone = Mock(return_value=False)
    bot._ui_dump = Mock(return_value=xml)
    bot._screenshot = Mock()

    page = bot._inspect_confirm_failure()

    assert page is None
    bot._screenshot.assert_called_once()
    assert bot._screenshot.call_args.args[0].endswith(".png")
    assert list((tmp_path / ".runtime").glob("submit-fail-*.xml"))
    out = capsys.readouterr().out
    assert "请选择实名观演人" in out
    assert "观演人" in out


def test_submit_disabled_only_clicks_confirm():
    bot = make_bot(commit=False)
    bot._wait_any_activity = Mock(return_value="DmOrderActivity")

    bot._run_fast()

    assert tapped(bot) == [(950, 2562)]


def test_dry_run_stops_at_confirm_page_without_submit():
    """演练模式即使配置开了自动提交，也只能点“确定”，绝不点“立即提交”。"""
    bot = make_bot(commit=True)
    bot.config.dry_run = True
    bot._wait_any_activity = Mock(return_value="DmOrderActivity")

    assert bot._run_fast() is True

    assert tapped(bot) == [(950, 2562)]
    assert bot._submit_attempted is False


class FakeWatcher:
    """只实现 Bot 用到的事件接口，验证事件优先、dumpsys 兜底。"""

    def __init__(self, displayed=(), started=()):
        self.displayed = set(displayed)
        self.started = set(started)

    def wait_any_displayed(self, markers, timeout, since=None):
        for marker in markers:
            if marker in self.displayed:
                return marker
        return ""

    def wait_displayed(self, marker, timeout, since=None):
        return marker in self.displayed

    def seen_displayed(self, marker, since=None):
        return marker in self.displayed

    def wait_any_started(self, markers, timeout, since=None):
        for marker in markers:
            if marker in self.started:
                return marker
        return ""


def test_wait_any_activity_uses_event_without_dumpsys():
    bot = DamaiBot.__new__(DamaiBot)
    bot._activity_watch = FakeWatcher(displayed={"DmOrderActivity"})
    bot._foreground_activity = Mock(side_effect=AssertionError("不应再轮询"))

    assert bot._wait_any_activity(
        ("DmOrderActivity",), time.perf_counter() + 1.0
    ) == "DmOrderActivity"


def test_wait_any_activity_falls_back_to_one_dumpsys():
    bot = DamaiBot.__new__(DamaiBot)
    bot._activity_watch = FakeWatcher()
    bot._foreground_activity = Mock(return_value="cn.damai/.DmOrderActivity")

    assert bot._wait_any_activity(
        ("DmOrderActivity",), time.perf_counter() + 0.01
    ) == "DmOrderActivity"
    assert bot._foreground_activity.call_count == 1


def test_wait_drawn_uses_event_signal():
    bot = DamaiBot.__new__(DamaiBot)
    bot._activity_watch = FakeWatcher(displayed={"DmOrderActivity"})
    bot._activity_drawn = Mock(side_effect=AssertionError("不应再 dumpsys"))

    assert bot._wait_drawn("DmOrderActivity", "确认页") is True


def test_buy_bar_uses_start_event():
    bot = DamaiBot.__new__(DamaiBot)
    bot._activity_watch = FakeWatcher(started={"NcovSkuActivity"})
    bot._foreground_activity = Mock(side_effect=AssertionError("不应再轮询"))
    bot._adb_tap = Mock()
    bot._mark = Mock()

    assert bot._tap_buy_bar_until_next_page((100, 200)) == "NcovSkuActivity"
    assert bot._adb_tap.call_count == 1


def test_extract_xml_strips_uiautomator_noise():
    raw = (
        "UI hierchary dumped to: /dev/tty\n"
        "<?xml version='1.0'?><hierarchy></hierarchy>\n"
    )

    assert DamaiBot._extract_xml(raw) == (
        "<?xml version='1.0'?><hierarchy></hierarchy>"
    )


def test_ui_dump_uses_single_dev_tty_round_trip():
    bot = DamaiBot.__new__(DamaiBot)
    calls = []

    def fake_adb(*args, **kwargs):
        calls.append(args)
        return SimpleNamespace(
            stdout="<?xml version='1.0'?><hierarchy><node/></hierarchy>"
        )

    bot._adb = fake_adb

    root = bot._ui_dump()

    assert root is not None
    assert calls == [
        ("shell", "uiautomator", "dump", "--compressed", "/dev/tty")
    ]


def test_adb_size_is_cached():
    bot = DamaiBot.__new__(DamaiBot)
    bot._adb = Mock(return_value=SimpleNamespace(stdout="Physical size: 1220x2712"))

    assert bot._adb_size() == (1220, 2712)
    assert bot._adb_size() == (1220, 2712)
    assert bot._adb.call_count == 1


def test_config_dry_run_forces_commit_off():
    config = Config("http://127.0.0.1:4723", True, dry_run=True)
    assert config.dry_run is True
    assert config.if_commit_order is False


def test_config_run_now_implies_dry_run():
    config = Config("http://127.0.0.1:4723", True, run_now=True)
    assert config.run_now is True
    assert config.dry_run is True
    assert config.if_commit_order is False


def test_prepare_buy_point_detects_presale_page():
    bot = DamaiBot.__new__(DamaiBot)
    bot.config = SimpleNamespace(buy_point="", keyword="测试演出")
    bot._buy_point = None
    bot._presale_detected = False
    bot._adb_size = Mock(return_value=(1220, 2712))
    bot._foreground_activity = Mock(return_value="cn.damai/.homepage.MainActivity")
    bot._ui_dump = Mock(
        return_value=ET.fromstring(
            """
            <hierarchy>
              <node resource-id="cn.damai:id/info_v2_title_tv1"
                    text="北京·2026测试演出巡演" />
              <node resource-id="cn.damai:id/tour_city_name_state_desc"
                    text="预约" />
              <node resource-id="cn.damai:id/project_item_bottom_want_to_see_fl"
                    text="想看" />
            </hierarchy>
            """
        )
    )
    bot._locate_buy_point_by_ocr = Mock(return_value=None)

    bot._prepare_buy_point()

    assert bot._presale_detected is True
    assert bot._buy_point is None


def test_prepare_buy_point_trusts_project_detail_activity_without_markers():
    bot = DamaiBot.__new__(DamaiBot)
    bot.config = SimpleNamespace(buy_point="", keyword="测试演出")
    bot._buy_point = None
    bot._presale_detected = False
    bot._adb_size = Mock(return_value=(1220, 2712))
    bot._foreground_activity = Mock(
        return_value="cn.damai/.trade.newtradeorder.ui.projectdetail.ProjectDetailActivity"
    )
    bot._ui_dump = Mock(
        return_value=ET.fromstring(
            "<hierarchy><node text='测试演出'/></hierarchy>"
        )
    )
    bot._locate_buy_point_by_ocr = Mock(return_value=(765, 2556))

    bot._prepare_buy_point()

    assert bot._buy_point == (765, 2556)
    assert bot._presale_detected is False


def test_prepare_buy_point_uses_ocr_for_canvas_bottom_bar():
    bot = DamaiBot.__new__(DamaiBot)
    bot.config = SimpleNamespace(buy_point="", keyword="测试演出")
    bot._buy_point = None
    bot._presale_detected = False
    bot._adb_size = Mock(return_value=(1220, 2712))
    bot._foreground_activity = Mock(return_value="cn.damai/.homepage.MainActivity")
    bot._ui_dump = Mock(
        return_value=ET.fromstring(
            """
            <hierarchy>
              <node resource-id="cn.damai:id/info_v2_title_tv1"
                    text="北京·2026测试演出巡演" />
              <node resource-id="cn.damai:id/project_item_bottom_want_to_see_fl"
                    text="想看" />
            </hierarchy>
            """
        )
    )
    bot._locate_buy_point_by_ocr = Mock(return_value=(765, 2556))

    bot._prepare_buy_point()

    assert bot._buy_point == (765, 2556)
    assert bot._presale_detected is False


def test_run_now_skips_sale_wait_and_runs_immediately():
    bot = DamaiBot.__new__(DamaiBot)
    bot.config = SimpleNamespace(
        device_name="test-device",
        run_now=True,
        dry_run=True,
        fast_mode=True,
        sell_start_time="2026-11-16T13:52:21+08:00",
    )
    bot._purchase_attempted = False
    bot._activity_watch = None
    bot._buy_point = (765, 2556)
    bot._presale_detected = False
    bot._foreground_activity = Mock(
        return_value="cn.damai/.trade.newtradeorder.ui.projectdetail.ProjectDetailActivity"
    )
    bot._prepare_buy_point = Mock()
    bot._start_activity_watch = Mock()
    bot._check_device_profile = Mock()
    bot._align_clock_with_phone = Mock(
        side_effect=AssertionError("立即演练不应对时")
    )
    bot._wait_for_sale_with_flip_watch = Mock(
        side_effect=AssertionError("立即演练不应等待")
    )
    bot._wait_for_sale = Mock(side_effect=AssertionError("立即演练不应等待"))
    bot._run_fast = Mock(return_value=True)
    bot._print_timing_summary = Mock()
    bot._stop_activity_watch = Mock()

    assert bot.run_ticket_grabbing() is True

    bot._run_fast.assert_called_once_with()
    bot._wait_for_sale_with_flip_watch.assert_not_called()
    bot._wait_for_sale.assert_not_called()


def test_timing_summary_emits_stage_table_and_json(capsys):
    bot = DamaiBot.__new__(DamaiBot)
    bot._timings = [
        ("点击底栏完成", 0.02),
        ("票档页可点", 0.45),
        ("点击确定", 0.47),
        ("确认页可点", 1.85),
        ("点击立即提交", 1.88),
    ]
    bot._flow = "normal"
    bot._submit_attempted = True

    bot._print_timing_summary()

    out = capsys.readouterr().out
    assert "耗时评估（普通模式）" in out
    line = next(
        line for line in out.splitlines() if line.startswith("[TIMING] ")
    )
    payload = json.loads(line[len("[TIMING] "):])
    assert payload["flow"] == "normal"
    assert payload["submitted"] is True
    assert payload["total_ms"] == 1880
    assert payload["stages"][1] == {"label": "票档页可点", "ms": 430}


def test_run_fast_waits_for_sku_confirm_before_tap():
    """票档页首帧后先做模板感知，再点确定。"""
    bot = make_bot()
    bot._wait_any_activity = Mock(return_value="DmOrderActivity")
    bot._wait_activity_gone = Mock(return_value=True)
    bot._wait_sku_confirm_ready = Mock(return_value=True)

    assert bot._run_fast() is True

    bot._wait_sku_confirm_ready.assert_called_once_with((950, 2562))
    assert tapped(bot) == [(950, 2562), (941, 2563)]


def test_wait_sku_confirm_returns_false_without_stream():
    bot = make_bot()
    bot._flip_stream = None

    assert bot._wait_sku_confirm_ready((950, 2562)) is False


def test_wait_sku_confirm_hit_marks_template_hit(mocker):
    bot = make_bot()
    bot._flip_stream = object()
    bot._adb_size = Mock(return_value=(1220, 2712))
    bot.config.flip_template_dir = ""
    mocker.patch("flip_watch.watch_sku_confirm", return_value=True)

    assert bot._wait_sku_confirm_ready((950, 2562)) is True
    bot._mark.assert_any_call("票档页模板命中")


def test_wait_sku_confirm_timeout_marks_fallback(mocker):
    bot = make_bot()
    bot._flip_stream = object()
    bot._adb_size = Mock(return_value=(1220, 2712))
    bot.config.flip_template_dir = ""
    mocker.patch("flip_watch.watch_sku_confirm", return_value=False)

    assert bot._wait_sku_confirm_ready((950, 2562)) is False
    bot._mark.assert_any_call("票档页兜底点击")


def test_wait_sku_confirm_stream_error_does_not_block(mocker):
    bot = make_bot()
    bot._flip_stream = object()
    bot._adb_size = Mock(return_value=(1220, 2712))
    mocker.patch("flip_watch.watch_sku_confirm", side_effect=RuntimeError("流断开"))

    assert bot._wait_sku_confirm_ready((950, 2562)) is False


def test_expected_total_uses_unit_times_count(capsys):
    bot = make_bot()
    bot.config.price = "1299元"
    bot.config.ticket_count = 2

    bot._print_expected_total()

    output = capsys.readouterr().out
    assert "2598" in output
    assert "1299" in output


def test_close_flip_stream_is_idempotent():
    bot = make_bot()
    bot._flip_stream = Mock()

    bot._close_flip_stream()
    bot._close_flip_stream()

    assert bot._flip_stream is None


def test_run_fast_uses_submit_template_when_ready():
    """确认页首帧后命中「立即提交」模板，立刻点击，跳过固定 0.4 秒。"""
    bot = make_bot()
    bot._wait_any_activity = Mock(return_value="DmOrderActivity")
    bot._wait_activity_gone = Mock(return_value=True)
    bot._wait_submit_ready = Mock(return_value=(True, 0.08))

    assert bot._run_fast() is True

    assert tapped(bot) == [(950, 2562), (941, 2563)]
    bot._wait_submit_ready.assert_called_once_with(0)


def test_stream_template_hit_skips_drawn_wait(mocker):
    """有视频流时，按钮模板命中就点，不再先空等首帧事件。"""
    bot = make_bot()
    bot._flip_stream = object()
    bot._adb_size = Mock(return_value=(1220, 2712))
    bot.config.flip_template_dir = ""
    bot._activity_watch = FakeWatcher()
    bot._activity_drawn = Mock(return_value=False)
    bot._wait_any_activity = Mock(return_value="DmOrderActivity")
    bot._wait_activity_gone = Mock(return_value=True)
    mocker.patch("flip_watch.watch_sku_confirm", return_value=True)

    def submit_watch(*_args, **kwargs):
        armed = kwargs.get("armed")
        deadline = time.monotonic() + 0.5
        while armed is not None and not armed.is_set():
            if time.monotonic() > deadline:
                return False
            time.sleep(0.002)
        return True

    mocker.patch("flip_watch.watch_submit_ready", side_effect=submit_watch)
    started = time.perf_counter()

    assert bot._run_fast() is True

    assert time.perf_counter() - started < 0.8
    bot._wait_drawn.assert_not_called()
    bot._wait_sku_confirm_ready = getattr(bot, "_wait_sku_confirm_ready", None)
    bot._mark.assert_any_call("票档页模板命中")
    bot._mark.assert_any_call("确认页模板命中")
    assert tapped(bot) == [(950, 2562), (941, 2563)]


def test_stream_template_miss_still_taps_after_budget(mocker):
    bot = make_bot()
    bot.config.submit_settle_seconds = 0.02
    bot._flip_stream = object()
    bot._adb_size = Mock(return_value=(1220, 2712))
    bot.config.flip_template_dir = ""
    bot._activity_watch = FakeWatcher(
        displayed={"NcovSkuActivity", "DmOrderActivity"}
    )
    bot._wait_any_activity = Mock(return_value="DmOrderActivity")
    bot._wait_activity_gone = Mock(return_value=True)
    mocker.patch("damai_appium.damai_app_v2.SKU_CONFIRM_WAIT", 0.02)
    mocker.patch("flip_watch.watch_sku_confirm", return_value=False)
    mocker.patch("flip_watch.watch_submit_ready", return_value=False)
    started = time.perf_counter()

    assert bot._run_fast() is True

    assert time.perf_counter() - started < 0.5
    bot._wait_drawn.assert_not_called()
    bot._mark.assert_any_call("票档页兜底点击")
    bot._mark.assert_any_call("确认页稳定")
    assert tapped(bot) == [(950, 2562), (941, 2563)]


def test_direct_order_page_matches_submit_while_waiting_for_frame(mocker):
    """底栏直接进入确认页时，提交按钮模板和首帧等待同时进行。"""
    bot = make_bot()
    bot._tap_buy_bar_until_next_page = Mock(return_value="DmOrderActivity")
    bot._flip_stream = object()
    bot._adb_size = Mock(return_value=(1220, 2712))
    bot.config.flip_template_dir = ""
    bot.config.submit_settle_seconds = 0.05
    bot._activity_watch = FakeWatcher(displayed={"DmOrderActivity"})
    bot._wait_activity_gone = Mock(return_value=True)
    mocker.patch("flip_watch.watch_submit_ready", return_value=True)

    assert bot._run_fast() is True

    bot._wait_drawn.assert_not_called()
    bot._mark.assert_any_call("确认页模板命中")
    assert tapped(bot) == [(941, 2563)]


def test_run_fast_falls_back_to_settle_when_template_misses():
    bot = make_bot()
    bot._wait_any_activity = Mock(return_value="DmOrderActivity")
    bot._wait_activity_gone = Mock(return_value=True)
    bot._wait_submit_ready = Mock(return_value=(False, 0.10))

    assert bot._run_fast() is True

    assert tapped(bot) == [(950, 2562), (941, 2563)]
    bot._mark.assert_any_call("确认页稳定")


def test_wait_confirm_ready_reads_in_background():
    bot = make_bot()
    page = {"amount": 1080.0, "selected": 1, "submit": (940, 2563)}
    bot._confirm_snapshot = Mock(return_value=page)

    found, waited, mode = bot._wait_confirm_ready(0.5)

    assert found == page
    assert mode == "read"
    assert waited >= 0


def test_wait_confirm_ready_timeout_does_not_block():
    bot = make_bot()
    bot._confirm_snapshot = Mock(
        side_effect=lambda direct=False: time.sleep(0.3) or None
    )
    started = time.perf_counter()

    found, _waited, mode = bot._wait_confirm_ready(0.05)

    assert found is None
    assert mode == "timeout"
    assert time.perf_counter() - started < 0.2


def test_report_confirm_page_warns_on_amount_and_viewers(capsys):
    bot = make_bot()
    bot.config.ticket_count = 2
    bot.config.price = "1299"

    bot._report_confirm_page(
        {"amount": 1080.0, "selected": 1, "submit": (940, 2563)}, 0.18
    )

    output = capsys.readouterr().out
    assert "不一致" in output
    assert "观演人 1" in output


# ---------- 点击状态守卫 / 跨进程提交意图 ----------

DETAIL = "cn.damai/.trade.newtradeorder.ui.projectdetail.ProjectDetailActivity"
SKU = "cn.damai/.trade.newtradeorder.ui.projectdetail.sku.NcovSkuActivity"


def test_buy_bar_retry_does_not_tap_after_page_changed():
    """页面已翻到票档页但首轮感知丢失时，重试前必须停止点击。"""
    bot = DamaiBot.__new__(DamaiBot)
    bot._adb_tap = Mock()
    bot._mark = Mock()
    bot._wait_started = Mock(return_value="")
    bot._foreground_activity = Mock(side_effect=[DETAIL, SKU])

    assert bot._tap_buy_bar_until_next_page((765, 2556)) == "NcovSkuActivity"
    assert bot._adb_tap.call_count == 1


def test_buy_bar_retry_stops_on_unknown_page():
    bot = DamaiBot.__new__(DamaiBot)
    bot._adb_tap = Mock()
    bot._mark = Mock()
    bot._wait_started = Mock(return_value="")
    bot._foreground_activity = Mock(side_effect=[DETAIL, "com.damai/.HomeActivity"])

    with pytest.raises(TimeoutError):
        bot._tap_buy_bar_until_next_page((765, 2556))
    assert bot._adb_tap.call_count == 1


def test_confirm_retry_is_skipped_when_button_not_visible(tmp_path):
    """确认页与「确定」坐标几乎重合，状态不确定时绝不再点一次。"""
    bot = make_bot()
    bot._state_dir = tmp_path
    bot._confirm_button_still_visible = Mock(return_value=False)
    bot._wait_any_activity = Mock(side_effect=["", ""])
    bot._foreground_activity = Mock(return_value=SKU)

    with pytest.raises(RuntimeError):
        bot._run_fast()

    assert tapped(bot) == [(950, 2562)]


def test_active_intent_blocks_second_submit(tmp_path):
    bot = make_bot()
    bot._state_dir = tmp_path
    first = submit_journal.begin_submit("test-device", {}, tmp_path)
    bot._wait_any_activity = Mock(return_value="DmOrderActivity")

    assert bot._run_fast() is False
    assert (941, 2563) not in tapped(bot)
    assert submit_journal.load_active_intent("test-device", tmp_path)["intent_id"] == first["intent_id"]


def test_order_page_changed_blocks_submit(tmp_path):
    bot = make_bot()
    bot._state_dir = tmp_path
    bot._wait_any_activity = Mock(return_value="DmOrderActivity")
    bot._order_page_ready = Mock(return_value=False)

    assert bot._run_fast() is False
    assert (941, 2563) not in tapped(bot)
    assert submit_journal.load_active_intent("test-device", tmp_path) is None


def test_verify_confirm_rejects_wrong_amount(tmp_path):
    bot = make_bot()
    bot.config.verify_confirm = True
    bot._confirm_snapshot = Mock(return_value={"amount": 900, "selected": 2})

    with pytest.raises(ConfirmationError):
        bot._verify_fast_confirmation()


def test_verify_confirm_rejects_viewer_mismatch():
    bot = make_bot()
    bot.config.verify_confirm = True
    bot._confirm_snapshot = Mock(return_value={"amount": 960, "selected": 1})

    with pytest.raises(ConfirmationError):
        bot._verify_fast_confirmation()


def test_verify_confirm_accepts_correct_page():
    bot = make_bot()
    bot.config.verify_confirm = True
    bot._confirm_snapshot = Mock(return_value={"amount": 960, "selected": 2})

    bot._verify_fast_confirmation()


def test_verify_confirm_failure_blocks_submit(tmp_path):
    bot = make_bot()
    bot.config.verify_confirm = True
    bot._wait_any_activity = Mock(return_value="DmOrderActivity")
    bot._confirm_snapshot = Mock(return_value={"amount": 900, "selected": 2})

    with pytest.raises(ConfirmationError):
        bot._run_fast()

    assert tapped(bot) == [(950, 2562)]


def test_submit_records_intent_before_click(tmp_path):
    bot = make_bot()
    bot._state_dir = tmp_path
    bot._wait_any_activity = Mock(return_value="DmOrderActivity")
    bot._wait_activity_gone = Mock(return_value=True)

    assert bot._run_fast() is True

    active = submit_journal.load_active_intent("test-device", tmp_path)
    assert active is not None
    assert active["attempts"] == 1
    assert active["submit_attempted_at"]
    assert tapped(bot)[-1] == (941, 2563)


def test_timing_summary_reports_key_path(capsys):
    bot = DamaiBot.__new__(DamaiBot)
    bot._timings = [
        ("点击底栏完成", 0.050),
        ("票档页可点", 0.350),
        ("点击确定", 0.450),
        ("确认页可点", 1.200),
        ("点击立即提交", 1.550),
        ("提交结果", 1.750),
    ]
    bot._started_at = 0.0
    bot._flow = "fast"
    bot._submit_attempted = True
    bot._submit_verified = True
    bot._submit_intent = None
    bot._device_profile = None
    bot.config = SimpleNamespace(dry_run=False, run_now=False)

    bot._print_timing_summary()

    lines = capsys.readouterr().out.splitlines()
    payload = json.loads(
        next(line for line in lines if line.startswith("[TIMING] "))[
            len("[TIMING] ") :
        ]
    )
    key_path = payload["key_path_ms"]
    assert key_path["release_to_buy_tap_ms"] == 50
    assert key_path["buy_tap_to_confirm_page_ms"] == 1150
    assert key_path["confirm_page_to_submit_tap_ms"] == 350
    assert key_path["submit_tap_to_result_ms"] == 200
    assert key_path["release_to_submit_ms"] == 1550
    assert payload["total_ms"] == 1750
    assert payload["over_budget"] == []
    assert any(line.startswith("[关键路径] ") for line in lines)
