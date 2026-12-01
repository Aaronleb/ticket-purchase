# -*- coding: utf-8 -*-
"""Windows 原生控制台。

使用系统 WinForms 控件，直接调用现有的配置和抢票接口。
不打开浏览器，也不打包 WebView2。
"""
from __future__ import annotations

import json
import queue
import threading
from datetime import datetime

from config_store import ConfigError
from process_manager import TaskBusy, TaskError, TaskNotRunning


PHASE_LABELS = {
    "idle": "就绪",
    "grabbing": "抢票运行中",
    "stopping": "正在停止",
    "stopped": "已停止",
    "error": "需要处理",
}
ACTIVE_PHASES = {"checking", "grabbing", "stopping"}
TIMING_PREFIX = "[TIMING] "


def parse_timing_line(text: str) -> dict | None:
    if not text or not text.startswith(TIMING_PREFIX):
        return None
    try:
        payload = json.loads(text[len(TIMING_PREFIX):])
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def format_timing(data: dict) -> str:
    stages = data.get("stages") or []
    if not stages:
        return ""
    if data.get("run_now"):
        scope = "立即演练 · 到确认页"
    elif data.get("dry_run"):
        scope = "演练 · 到确认页"
    elif data.get("submitted") and data.get("submit_verified") is False:
        scope = "提交未确认"
    elif data.get("submitted") is False:
        scope = "到确认页"
    else:
        scope = "合计"
    flow = data.get("flow_label") or ("极速模式" if data.get("flow") == "fast" else "普通模式")
    seconds = float(data.get("total_ms") or 0) / 1000
    lines = [f"{flow} · {scope} {seconds:.2f} 秒"]
    for stage in stages:
        name = stage.get("label") or stage.get("name") or "阶段"
        ms = stage.get("ms")
        if isinstance(ms, (int, float)):
            lines.append(f"  {name}  {ms / 1000:.3f} 秒")
        else:
            lines.append(f"  {name}")
    return "\n".join(lines)


def format_check_report(report: dict) -> str:
    lines = []
    for check in report.get("checks") or []:
        mark = "通过" if check.get("ok") else "失败"
        lines.append(f"{mark}  {check.get('label')}: {check.get('message')}")
    if not lines:
        return "没有检查项"
    head = "环境检查通过" if report.get("ok") else "环境检查未通过"
    return head + "\n" + "\n".join(lines)


def format_diagnostic(report: dict) -> str:
    if not isinstance(report, dict):
        return str(report)
    lines = []
    message = report.get("message") or report.get("summary")
    if message:
        lines.append(str(message))
    for key, value in report.items():
        if key in {"message", "summary", "ok"}:
            continue
        if isinstance(value, (dict, list)):
            continue
        lines.append(f"{key}: {value}")
    return "\n".join(lines) or json.dumps(report, ensure_ascii=False)


def sale_time_text(value) -> str:
    """DateTimePicker 的值转成配置使用的本地时间字符串。"""
    text = str(value.ToString("yyyy-MM-ddTHH:mm:ss"))
    return text


def run_native_console(application, *, start=True) -> dict | None:
    from process_utils import unblock_downloaded_binaries

    unblock_downloaded_binaries()
    import clr

    clr.AddReference("System.Windows.Forms")
    clr.AddReference("System.Drawing")
    from System import DateTime, Decimal

    # Python.NET 3 不会把 int 隐式转成枚举或 Decimal，浮点数也不会再截成整数。
    # 枚举用枚举成员；NumericUpDown 的值用 Decimal，读回来用 Decimal.ToInt32。
    from System.Drawing import Color, Font, Point, Size
    from System.Windows.Forms import (
        AnchorStyles,
        Application,
        Button,
        CheckBox,
        ComboBox,
        ComboBoxStyle,
        DateTimePicker,
        DateTimePickerFormat,
        DialogResult,
        DockStyle,
        Form,
        FormBorderStyle,
        FormStartPosition,
        Label,
        MessageBox,
        MessageBoxButtons,
        MessageBoxIcon,
        NumericUpDown,
        ScrollBars,
        SplitContainer,
        TextBox,
    )

    def ui_font(size):
        for name in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Microsoft Sans Serif"):
            try:
                return Font(name, size)
            except Exception:
                continue
        raise RuntimeError("系统里没有可用的界面字体")

    font = ui_font(9)
    title_font = ui_font(12)

    form = Form()
    form.Text = "大麦安卓抢票"
    form.Font = font
    form.ClientSize = Size(1080, 720)
    form.MinimumSize = Size(960, 680)
    form.StartPosition = FormStartPosition.CenterScreen
    form.FormBorderStyle = FormBorderStyle.Sizable

    split = SplitContainer()
    # 先给出足够的宽度再设分隔条。默认宽度大约 150，直接写 620 会抛异常。
    split.Size = Size(1040, 680)
    split.SplitterDistance = 620
    split.Dock = DockStyle.Fill
    form.Controls.Add(split)
    left = split.Panel1
    right = split.Panel2

    heading = Label()
    heading.Text = "安卓配置"
    heading.Font = title_font
    heading.Location = Point(16, 12)
    heading.AutoSize = True
    left.Controls.Add(heading)

    def labeled_box(caption, x, y, width=180):
        label = Label()
        label.Text = caption
        label.Location = Point(x, y)
        label.AutoSize = True
        box = TextBox()
        box.Location = Point(x, y + 20)
        box.Width = width
        left.Controls.Add(label)
        left.Controls.Add(box)
        return box

    server_box = labeled_box("Appium 服务地址", 16, 48, 560)
    device_box = ComboBox()
    device_label = Label()
    device_label.Text = "设备名"
    device_label.Location = Point(16, 100)
    device_label.AutoSize = True
    device_box.Location = Point(16, 120)
    device_box.Width = 260
    device_box.DropDownStyle = ComboBoxStyle.DropDown
    left.Controls.Add(device_label)
    left.Controls.Add(device_box)
    version_box = labeled_box("Android 版本", 300, 100, 120)
    count_label = Label()
    count_label.Text = "购票数量"
    count_label.Location = Point(440, 100)
    count_label.AutoSize = True
    count_box = NumericUpDown()
    count_box.Location = Point(440, 120)
    count_box.Width = 80
    count_box.Minimum = Decimal(1)
    count_box.Maximum = Decimal(6)
    count_box.Increment = Decimal(1)

    def set_ticket_count(value):
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = 1
        number = min(6, max(1, number))
        count_box.Value = Decimal(number)

    def read_ticket_count():
        value = count_box.Value
        if isinstance(value, int):
            return value
        return int(Decimal.ToInt32(value))

    set_ticket_count(1)
    left.Controls.Add(count_label)
    left.Controls.Add(count_box)

    price_box = labeled_box("票档单价", 16, 156, 140)
    total_label = Label()
    total_label.Text = "预计总价  未填单价"
    total_label.Location = Point(180, 178)
    total_label.AutoSize = True
    left.Controls.Add(total_label)

    time_label = Label()
    time_label.Text = "抢购时间（北京时间）"
    time_label.Location = Point(16, 214)
    time_label.AutoSize = True
    time_box = DateTimePicker()
    time_box.Location = Point(16, 236)
    time_box.Width = 220
    time_box.Format = DateTimePickerFormat.Custom
    time_box.CustomFormat = "yyyy-MM-dd HH:mm:ss"
    time_box.ShowUpDown = True
    left.Controls.Add(time_label)
    left.Controls.Add(time_box)

    commit_box = CheckBox()
    commit_box.Text = "自动提交"
    commit_box.Location = Point(16, 276)
    commit_box.AutoSize = True
    fast_box = CheckBox()
    fast_box.Text = "极速模式"
    fast_box.Location = Point(140, 276)
    fast_box.AutoSize = True
    fast_box.Checked = True
    left.Controls.Add(commit_box)
    left.Controls.Add(fast_box)

    buy_box = labeled_box("立即购票坐标", 16, 312, 160)
    confirm_box = labeled_box("确定坐标", 200, 312, 160)
    submit_box = labeled_box("立即提交坐标", 384, 312, 160)

    status_label = Label()
    status_label.Text = "就绪"
    status_label.Font = title_font
    status_label.Location = Point(16, 12)
    status_label.AutoSize = True
    message_label = Label()
    message_label.Text = "就绪"
    message_label.Location = Point(16, 40)
    message_label.Size = Size(400, 36)
    right.Controls.Add(status_label)
    right.Controls.Add(message_label)

    def make_button(parent, text, x, y, width=140):
        button = Button()
        button.Text = text
        button.Location = Point(x, y)
        button.Size = Size(width, 32)
        parent.Controls.Add(button)
        return button

    save_button = make_button(left, "保存配置", 16, 380, 120)
    calibrate_button = make_button(left, "采集当前页坐标", 150, 380, 150)
    negative_button = make_button(left, "采集已预约模板", 314, 380, 150)
    hint_label = Label()
    hint_label.Text = "请先在手机大麦 App 中登录并完成预约，停在目标详情页。"
    hint_label.Location = Point(16, 424)
    hint_label.Size = Size(560, 40)
    left.Controls.Add(hint_label)

    start_button = make_button(right, "开始安卓抢票", 16, 84, 180)
    stop_button = make_button(right, "停止任务", 210, 84, 120)
    refresh_button = make_button(right, "重新检测设备", 16, 128, 150)
    sync_button = make_button(right, "对时检查", 180, 128, 120)
    network_button = make_button(right, "网络测试", 16, 168, 150)
    performance_button = make_button(right, "设备性能测试", 180, 168, 150)
    prewarm_button = make_button(right, "预热票档页", 16, 208, 150)
    check_button = make_button(right, "检查安卓环境", 180, 208, 150)

    timing_box = TextBox()
    timing_box.Location = Point(16, 252)
    timing_box.Size = Size(400, 72)
    timing_box.Multiline = True
    timing_box.ReadOnly = True
    timing_box.ScrollBars = ScrollBars.Vertical
    timing_box.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right
    right.Controls.Add(timing_box)

    log_box = TextBox()
    log_box.Location = Point(16, 336)
    log_box.Size = Size(400, 340)
    log_box.Multiline = True
    log_box.ReadOnly = True
    log_box.ScrollBars = ScrollBars.Vertical
    log_box.Anchor = AnchorStyles.Top | AnchorStyles.Bottom | AnchorStyles.Left | AnchorStyles.Right
    log_box.Font = Font("Consolas", 9)
    right.Controls.Add(log_box)

    state = {"config": {}, "closed": False, "busy": False}

    def ui(action):
        if state["closed"] or form.IsDisposed:
            return
        form.BeginInvoke(action)

    def set_message(text, error=False):
        message_label.Text = text
        message_label.ForeColor = Color.DarkRed if error else Color.Black

    def current_config():
        payload = dict(state["config"])
        payload.update(
            {
                "server_url": server_box.Text.strip(),
                "device_name": device_box.Text.strip(),
                "platform_version": version_box.Text.strip(),
                "ticket_count": read_ticket_count(),
                "price": price_box.Text.strip(),
                "sell_start_time": sale_time_text(time_box.Value),
                "if_commit_order": bool(commit_box.Checked),
                "fast_mode": bool(fast_box.Checked),
                "buy_point": buy_box.Text.strip(),
                "confirm_point": confirm_box.Text.strip(),
                "submit_point": submit_box.Text.strip(),
            }
        )
        return payload

    def fill_config(config):
        state["config"] = dict(config or {})
        server_box.Text = config.get("server_url") or "http://127.0.0.1:4723"
        device_box.Text = config.get("device_name") or ""
        version_box.Text = config.get("platform_version") or ""
        set_ticket_count(config.get("ticket_count") or 1)
        price_box.Text = config.get("price") or ""
        commit_box.Checked = bool(config.get("if_commit_order"))
        fast_box.Checked = config.get("fast_mode") is not False
        buy_box.Text = config.get("buy_point") or ""
        confirm_box.Text = config.get("confirm_point") or ""
        submit_box.Text = config.get("submit_point") or ""
        raw = str(config.get("sell_start_time") or "")
        try:
            stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            time_box.Value = DateTime(stamp.year, stamp.month, stamp.day, stamp.hour, stamp.minute, stamp.second)
        except ValueError:
            pass
        update_total()
        managed = bool(application.status().get("managed_appium"))
        server_box.Visible = not managed

    def update_total(*_args):
        raw = price_box.Text.replace(",", "").strip()
        digits = "".join(ch if ch.isdigit() or ch == "." else " " for ch in raw).split()
        try:
            unit = float(digits[0]) if digits else 0
            count = read_ticket_count()
        except (TypeError, ValueError, IndexError):
            unit = 0
            count = 0
        if unit > 0 and count > 0:
            total = unit * count
            shown = str(int(total)) if total == int(total) else f"{total:.2f}"
            total_label.Text = f"预计总价  ¥{shown}"
        else:
            total_label.Text = "预计总价  未填单价"

    def append_log(entry):
        line = f"{entry.get('time', '')}  {entry.get('text', '')}\r\n"
        log_box.AppendText(line)
        timing = parse_timing_line(entry.get("text") or "")
        if timing:
            timing_box.Text = format_timing(timing)

    def apply_status(status):
        phase = status.get("phase") or "idle"
        status_label.Text = PHASE_LABELS.get(phase, phase)
        set_message(status.get("message") or "就绪", error=phase == "error")
        active = phase in ACTIVE_PHASES
        start_button.Enabled = not active
        stop_button.Enabled = phase == "grabbing"
        for button in (
            check_button,
            network_button,
            performance_button,
            prewarm_button,
            calibrate_button,
            negative_button,
        ):
            button.Enabled = not active
        runtime = status.get("runtime") or {}
        if runtime.get("state") == "ready":
            hint_label.Text = "内置 Appium 已就绪。在手机上登录并完成预约后即可开始。"
        elif runtime.get("state") == "error":
            hint_label.Text = runtime.get("message") or "内置 Appium 启动失败"

    def background(work, done):
        if state["busy"]:
            set_message("已有操作在进行", error=True)
            return

        state["busy"] = True

        def runner():
            try:
                result = work()
            except (ConfigError, TaskBusy, TaskNotRunning, TaskError) as exc:
                ui(lambda exc=exc: set_message(str(exc), error=True))
            except Exception as exc:  # noqa: BLE001 - 界面要显示具体失败原因
                ui(lambda exc=exc: set_message(f"{type(exc).__name__}: {exc}", error=True))
            else:
                ui(lambda result=result: done(result))
            finally:
                state["busy"] = False

        threading.Thread(target=runner, daemon=True).start()

    def save_config(_sender, _args):
        def work():
            return application.android_store.save(current_config())

        def done(saved):
            fill_config(saved)
            set_message("安卓配置已保存")

        background(work, done)

    def refresh_devices(_sender, _args):
        def done(report):
            device_box.Items.Clear()
            for device in report.get("devices") or []:
                if device.get("name"):
                    device_box.Items.Add(device["name"])
                    if device.get("online") and device.get("platform_version") and not version_box.Text.strip():
                        version_box.Text = str(device["platform_version"])
            set_message(report.get("message") or "设备列表已更新", error=not report.get("ok", True))

        background(application.list_android_devices, done)

    def check_environment(_sender, _args):
        def work():
            application.android_store.save(current_config())
            return application.check_android()

        def done(report):
            text = format_check_report(report)
            append_log({"time": "", "text": text})
            set_message("环境检查通过" if report.get("ok") else "环境检查未通过", error=not report.get("ok"))
            MessageBox.Show(text, "检查安卓环境", MessageBoxButtons.OK, MessageBoxIcon.Information)

        background(work, done)

    def show_report(title, work):
        def done(report):
            text = format_diagnostic(report)
            append_log({"time": "", "text": text})
            set_message(title + "完成")
            MessageBox.Show(text, title, MessageBoxButtons.OK, MessageBoxIcon.Information)

        background(work, done)

    def start_grab(_sender, _args):
        config = current_config()
        if config["if_commit_order"]:
            answer = MessageBox.Show(
                "自动提交只会点击一次。请确认观演人、场次和票档已经在手机上选好。",
                "确认自动提交订单？",
                MessageBoxButtons.YesNo,
                MessageBoxIcon.Warning,
            )
            if answer != DialogResult.Yes:
                return

        def done(status):
            apply_status(status)
            set_message("安卓抢票进程已启动")

        background(lambda: application.start_android(config), done)

    def stop_grab(_sender, _args):
        def done(status):
            apply_status(status)

        background(application.manager.stop, done)

    def calibrate(_sender, _args):
        def done(result):
            fill_config(result.get("config") or {})
            set_message(f"已采集「{result.get('button')}」坐标 {result.get('point')}")

        background(lambda: application.calibrate_android(current_config()), done)

    def calibrate_negative(_sender, _args):
        def done(result):
            fill_config(result.get("config") or {})
            set_message(f"已保存负向模板 {result.get('template_path') or ''}")

        background(lambda: application.calibrate_negative(current_config()), done)

    save_button.Click += save_config
    refresh_button.Click += refresh_devices
    check_button.Click += check_environment
    network_button.Click += lambda sender, args: show_report(
        "网络测试", lambda: application.network_test_android(current_config())
    )
    performance_button.Click += lambda sender, args: show_report(
        "设备性能测试", lambda: application.performance_test_android(current_config())
    )
    prewarm_button.Click += lambda sender, args: show_report(
        "预热票档页", lambda: application.prewarm_android(current_config())
    )
    sync_button.Click += lambda sender, args: show_report(
        "对时检查", application.time_sync_android
    )
    start_button.Click += start_grab
    stop_button.Click += stop_grab
    calibrate_button.Click += calibrate
    negative_button.Click += calibrate_negative
    price_box.TextChanged += update_total
    count_box.ValueChanged += update_total

    if not start:
        # 走窗口显示后的赋值再销毁。冒烟因此能碰到 Decimal、DateTime 和回读。
        try:
            fill_config(application.android_store.load())
            apply_status(application.status())
            for entry in application.manager.logs():
                append_log(entry)
            return current_config()
        finally:
            form.Dispose()

    def on_event(event):
        kind = event.get("type")
        if kind == "log":
            append_log(event.get("data") or {})
        elif kind == "status":
            apply_status(event.get("data") or {})

    channel = application.manager.subscribe()

    def pump():
        while not state["closed"]:
            try:
                event = channel.get(timeout=0.4)
            except queue.Empty:
                continue
            ui(lambda event=event: on_event(event))

    threading.Thread(target=pump, name="damai-native-logs", daemon=True).start()

    def on_shown(_sender, _args):
        try:
            fill_config(application.android_store.load())
            apply_status(application.status())
            for entry in application.manager.logs():
                append_log(entry)
        except ConfigError as exc:
            set_message(str(exc), error=True)
        refresh_devices(None, None)

    def on_close(_sender, _args):
        state["closed"] = True
        application.manager.unsubscribe(channel)

    form.Shown += on_shown
    form.FormClosed += on_close
    Application.Run(form)
