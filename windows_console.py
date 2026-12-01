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
    from System.Drawing import Color, Font, FontStyle, Point, Size
    from System.Windows.Forms import (
        Application,
        BorderStyle,
        Button,
        CheckBox,
        ComboBox,
        ComboBoxStyle,
        Cursors,
        DateTimePicker,
        DateTimePickerFormat,
        DialogResult,
        DockStyle,
        FlatStyle,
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

    def ui_font(size, bold=False):
        style = FontStyle.Bold if bold else FontStyle.Regular
        for name in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Microsoft Sans Serif"):
            try:
                return Font(name, size, style)
            except Exception:
                continue
        raise RuntimeError("系统里没有可用的界面字体")

    font = ui_font(9)
    title_font = ui_font(16, bold=True)
    PAPER = Color.FromArgb(245, 245, 247)
    WHITE = Color.White
    INK = Color.FromArgb(29, 29, 31)
    MUTED = Color.FromArgb(110, 110, 115)
    SOFT = Color.FromArgb(134, 134, 139)
    LINE = Color.FromArgb(210, 210, 215)
    BLUE = Color.FromArgb(0, 113, 227)
    BLUE_HOVER = Color.FromArgb(0, 119, 237)
    RED_DARK = Color.FromArgb(215, 0, 21)
    STOP_BG = Color.FromArgb(255, 241, 240)
    STOP_HOVER = Color.FromArgb(255, 229, 227)
    GREEN = Color.FromArgb(52, 199, 89)
    NO_BORDER = getattr(BorderStyle, "None")

    # 必须在创建控件之前调用，否则按钮仍是经典灰色立体样式。
    try:
        Application.EnableVisualStyles()
        Application.SetCompatibleTextRenderingDefault(False)
    except Exception:
        pass

    form = Form()
    form.Text = "大麦安卓抢票"
    form.Font = font
    form.BackColor = PAPER
    form.ForeColor = INK
    form.ClientSize = Size(1120, 760)
    form.MinimumSize = Size(1020, 700)
    form.StartPosition = FormStartPosition.CenterScreen
    form.FormBorderStyle = FormBorderStyle.Sizable

    split = SplitContainer()
    # 先给出足够的宽度再设分隔条。默认宽度大约 150，直接写 680 会抛异常。
    split.Size = Size(1080, 720)
    split.SplitterDistance = 680
    split.SplitterWidth = 12
    split.BackColor = PAPER
    split.BorderStyle = NO_BORDER
    split.Dock = DockStyle.Fill
    split.Panel1MinSize = 460
    split.Panel2MinSize = 340
    form.Controls.Add(split)
    left = split.Panel1
    right = split.Panel2
    left.BackColor = WHITE
    right.BackColor = WHITE

    def add_label(parent, text, caption_font=None, color=INK):
        label = Label()
        label.Text = text
        label.AutoSize = True
        label.Font = caption_font or font
        label.ForeColor = color
        label.BackColor = WHITE
        parent.Controls.Add(label)
        return label

    def style_input(box):
        box.BorderStyle = BorderStyle.FixedSingle
        box.BackColor = FIELD
        box.ForeColor = INK

    def add_textbox(parent):
        box = TextBox()
        style_input(box)
        parent.Controls.Add(box)
        return box

    heading = add_label(left, "安卓配置", title_font, INK)
    server_label = add_label(left, "Appium 服务地址", color=MUTED)
    server_box = add_textbox(left)
    device_caption = add_label(left, "连接", color=SOFT)
    device_label = add_label(left, "设备名", color=MUTED)
    version_label = add_label(left, "Android 版本", color=MUTED)
    count_label = add_label(left, "购票数量", color=MUTED)
    device_box = ComboBox()
    device_box.DropDownStyle = ComboBoxStyle.DropDown
    device_box.FlatStyle = FlatStyle.Flat
    device_box.BackColor = FIELD
    device_box.ForeColor = INK
    left.Controls.Add(device_box)
    version_box = add_textbox(left)
    count_box = NumericUpDown()
    count_box.BorderStyle = BorderStyle.FixedSingle
    count_box.BackColor = FIELD
    count_box.ForeColor = INK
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
    left.Controls.Add(count_box)

    ticket_caption = add_label(left, "票档", color=SOFT)
    price_label = add_label(left, "票档单价", color=MUTED)
    price_box = add_textbox(left)
    total_label = add_label(left, "预计总价  未填单价", color=MUTED)
    time_label = add_label(left, "抢购时间（北京时间）", color=MUTED)
    time_box = DateTimePicker()
    time_box.Format = DateTimePickerFormat.Custom
    time_box.CustomFormat = "yyyy-MM-dd HH:mm:ss"
    time_box.ShowUpDown = True
    time_box.Font = font
    left.Controls.Add(time_box)

    commit_box = CheckBox()
    commit_box.Text = "自动提交"
    commit_box.AutoSize = True
    commit_box.BackColor = WHITE
    commit_box.ForeColor = INK
    fast_box = CheckBox()
    fast_box.Text = "极速模式"
    fast_box.AutoSize = True
    fast_box.Checked = True
    fast_box.BackColor = WHITE
    fast_box.ForeColor = INK
    left.Controls.Add(commit_box)
    left.Controls.Add(fast_box)

    point_caption = add_label(left, "坐标", color=SOFT)
    buy_label = add_label(left, "立即购票", color=MUTED)
    confirm_label = add_label(left, "确定", color=MUTED)
    submit_label = add_label(left, "立即提交", color=MUTED)
    buy_box = add_textbox(left)
    confirm_box = add_textbox(left)
    submit_box = add_textbox(left)

    def make_button(parent, text, kind):
        button = Button()
        button.Text = text
        button.Font = ui_font(9 if kind == "outline" else 10, bold=(kind == "primary"))
        button.FlatStyle = FlatStyle.Flat
        button.UseVisualStyleBackColor = False
        button.Cursor = Cursors.Hand
        button.FlatAppearance.BorderColor = LINE
        button.FlatAppearance.BorderSize = 1 if kind == "outline" else 0
        palette = {
            "primary": (BLUE, Color.White, BLUE_HOVER, Color.FromArgb(210, 210, 215), Color.White),
            "stop": (STOP_BG, RED_DARK, STOP_HOVER, FIELD, SOFT),
            "outline": (WHITE, INK, FIELD, FIELD, SOFT),
        }
        back, fore, hover, disabled_back, disabled_fore = palette[kind]

        def paint(_sender, _args):
            enabled = bool(button.Enabled)
            button.BackColor = back if enabled else disabled_back
            button.ForeColor = fore if enabled else disabled_fore
            button.FlatAppearance.MouseOverBackColor = hover if enabled else disabled_back
            button.FlatAppearance.MouseDownBackColor = hover if enabled else disabled_back

        button.EnabledChanged += paint
        paint(None, None)
        parent.Controls.Add(button)
        return button

    save_button = make_button(left, "保存配置", "outline")
    calibrate_button = make_button(left, "采集当前页坐标", "outline")
    negative_button = make_button(left, "采集已预约模板", "outline")
    hint_label = add_label(left, "请先在手机大麦 App 中登录并完成预约，停在目标详情页。", color=MUTED)
    hint_label.AutoSize = False

    status_dot = add_label(right, "●", color=GREEN)
    status_label = add_label(right, "就绪", title_font, INK)
    message_label = add_label(right, "连接手机后即可开始", color=MUTED)
    message_label.AutoSize = False

    start_button = make_button(right, "开始安卓抢票", "primary")
    stop_button = make_button(right, "停止任务", "stop")
    stop_button.Enabled = False
    refresh_button = make_button(right, "重新检测设备", "outline")
    check_button = make_button(right, "检查安卓环境", "outline")
    sync_button = make_button(right, "对时检查", "outline")
    network_button = make_button(right, "网络测试", "outline")
    performance_button = make_button(right, "设备性能测试", "outline")
    prewarm_button = make_button(right, "预热票档页", "outline")

    timing_caption = add_label(right, "本次耗时", color=SOFT)
    timing_box = TextBox()
    timing_box.Multiline = True
    timing_box.ReadOnly = True
    timing_box.ScrollBars = ScrollBars.Vertical
    timing_box.BorderStyle = BorderStyle.FixedSingle
    timing_box.BackColor = FIELD
    timing_box.ForeColor = INK
    right.Controls.Add(timing_box)

    log_caption = add_label(right, "运行日志", color=SOFT)
    log_box = TextBox()
    log_box.Multiline = True
    log_box.ReadOnly = True
    log_box.ScrollBars = ScrollBars.Vertical
    log_box.BorderStyle = BorderStyle.FixedSingle
    log_box.BackColor = FIELD
    log_box.ForeColor = INK
    try:
        log_box.Font = Font("Consolas", 9)
    except Exception:
        log_box.Font = font
    right.Controls.Add(log_box)

    layout_guard = {"busy": False}

    def layout_left(_sender=None, _args=None):
        if layout_guard["busy"]:
            return
        width = left.ClientSize.Width
        if width < 320:
            return
        layout_guard["busy"] = True
        try:
            margin = 28
            inner = width - margin * 2
            gap = 14
            y = 22
            heading.Location = Point(margin, y)
            y = 64
            if server_box.Visible:
                server_label.Visible = True
                server_label.Location = Point(margin, y)
                y += 22
                server_box.Location = Point(margin, y)
                server_box.Width = inner
                y += 42
            else:
                server_label.Visible = False
            device_caption.Location = Point(margin, y)
            y += 24
            count_w = 88
            version_w = 128
            device_w = max(120, inner - count_w - version_w - gap * 2)
            version_x = margin + device_w + gap
            count_x = version_x + version_w + gap
            device_label.Location = Point(margin, y)
            version_label.Location = Point(version_x, y)
            count_label.Location = Point(count_x, y)
            y += 22
            device_box.Location = Point(margin, y)
            device_box.Width = device_w
            version_box.Location = Point(version_x, y)
            version_box.Width = version_w
            count_box.Location = Point(count_x, y)
            count_box.Width = count_w
            y += 46
            ticket_caption.Location = Point(margin, y)
            y += 24
            price_label.Location = Point(margin, y)
            y += 22
            price_box.Location = Point(margin, y)
            price_box.Width = 180
            total_label.Location = Point(margin + 196, y + 4)
            y += 46
            time_label.Location = Point(margin, y)
            y += 22
            time_box.Location = Point(margin, y)
            time_box.Width = min(280, inner)
            y += 46
            commit_box.Location = Point(margin, y)
            fast_box.Location = Point(margin + 148, y)
            y += 42
            point_caption.Location = Point(margin, y)
            y += 24
            col = max(80, (inner - gap * 2) // 3)
            buy_x = margin
            confirm_x = margin + col + gap
            submit_x = margin + (col + gap) * 2
            buy_label.Location = Point(buy_x, y)
            confirm_label.Location = Point(confirm_x, y)
            submit_label.Location = Point(submit_x, y)
            y += 22
            buy_box.Location = Point(buy_x, y)
            buy_box.Width = col
            confirm_box.Location = Point(confirm_x, y)
            confirm_box.Width = col
            submit_box.Location = Point(submit_x, y)
            submit_box.Width = col
            y += 48
            button_w = max(96, (inner - gap * 2) // 3)
            save_button.Location = Point(margin, y)
            save_button.Size = Size(button_w, 36)
            calibrate_button.Location = Point(margin + button_w + gap, y)
            calibrate_button.Size = Size(button_w, 36)
            negative_button.Location = Point(margin + (button_w + gap) * 2, y)
            negative_button.Size = Size(button_w, 36)
            y += 52
            hint_label.Location = Point(margin, y)
            hint_label.Size = Size(inner, 40)
        finally:
            layout_guard["busy"] = False

    def layout_right(_sender=None, _args=None):
        if layout_guard["busy"]:
            return
        width = right.ClientSize.Width
        height = right.ClientSize.Height
        if width < 260 or height < 240:
            return
        layout_guard["busy"] = True
        try:
            margin = 28
            inner = width - margin * 2
            gap = 10
            y = 24
            status_dot.Location = Point(margin, y + 6)
            status_label.Location = Point(margin + 20, y)
            y += 36
            message_label.Location = Point(margin, y)
            message_label.Size = Size(inner, 32)
            y += 40
            start_button.Location = Point(margin, y)
            start_button.Size = Size(inner, 44)
            y += 54
            stop_button.Location = Point(margin, y)
            stop_button.Size = Size(inner, 36)
            y += 52
            col = max(80, (inner - gap) // 2)
            grid = (
                (refresh_button, check_button),
                (sync_button, network_button),
                (performance_button, prewarm_button),
            )
            for row, pair in enumerate(grid):
                for column, button in enumerate(pair):
                    button.Location = Point(margin + column * (col + gap), y + row * 42)
                    button.Size = Size(col, 34)
            y += 42 * 3 + 8
            timing_caption.Location = Point(margin, y)
            y += 22
            timing_box.Location = Point(margin, y)
            timing_box.Size = Size(inner, 72)
            y += 84
            log_caption.Location = Point(margin, y)
            y += 22
            log_box.Location = Point(margin, y)
            log_box.Size = Size(inner, max(120, height - y - margin))
        finally:
            layout_guard["busy"] = False

    layout_left()
    layout_right()
    left.Resize += layout_left
    right.Resize += layout_right

    state = {"config": {}, "closed": False, "busy": False}

    def ui(action):
        if state["closed"] or form.IsDisposed:
            return
        form.BeginInvoke(action)

    def set_message(text, error=False):
        message_label.Text = text
        message_label.ForeColor = RED_DARK if error else MUTED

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
        server_label.Visible = not managed
        layout_left()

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
        phase_text = PHASE_LABELS.get(phase, phase)
        status_label.Text = phase_text
        if phase == "error":
            status_dot.ForeColor = RED_DARK
        elif phase in ACTIVE_PHASES:
            status_dot.ForeColor = GREEN
        else:
            status_dot.ForeColor = SOFT
        message = status.get("message") or ""
        if message == phase_text:
            message = ""
        set_message(message or "连接手机后即可开始", error=phase == "error")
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
