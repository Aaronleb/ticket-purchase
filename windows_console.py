# -*- coding: utf-8 -*-
"""Windows 原生控制台。

使用系统 WinForms 控件，直接调用现有的配置和抢票接口。
不打开浏览器，也不打包 WebView2。
"""
from __future__ import annotations

import json
import logging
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


def begin_ui_invoke(form, action) -> None:
    from System import Action

    form.BeginInvoke(Action(action))


def sale_time_text(value) -> str:
    """DateTimePicker 的值转成配置使用的本地时间字符串。"""
    text = str(value.ToString("yyyy-MM-ddTHH:mm:ss"))
    return text


def layout_config_positions(card_width: int, card_height: int, server_visible: bool) -> dict:
    """配置卡片的控件坐标。小屏笔记本也要把坐标和保存按钮留在卡片里。"""
    pad = 24
    inner = max(240, card_width - pad * 2)
    gap = 12
    field_h = 36
    label_h = 18
    col = max(72, (inner - gap * 2) // 3)
    xs = (pad, pad + col + gap, pad + (col + gap) * 2)
    positions = {}
    y = 18
    positions["heading"] = (pad, y)
    y = 52
    if server_visible:
        positions["server_label"] = (pad, y)
        y += label_h + 4
        positions["server_well"] = (pad, y, inner, field_h)
        y += field_h + 12
    positions["device_label"] = (xs[0], y)
    positions["version_label"] = (xs[1], y)
    positions["count_label"] = (xs[2], y)
    y += label_h + 4
    positions["device_well"] = (xs[0], y, col, field_h)
    positions["version_well"] = (xs[1], y, col, field_h)
    positions["count_well"] = (xs[2], y, col, field_h)
    y += field_h + 10
    positions["price_label"] = (xs[0], y)
    positions["total_caption"] = (xs[1], y)
    positions["time_label"] = (xs[2], y)
    y += label_h + 4
    positions["price_well"] = (xs[0], y, col, field_h)
    positions["total_well"] = (xs[1], y, col, field_h)
    positions["time_well"] = (xs[2], y, col, field_h)
    y += field_h + 12
    positions["option_bar"] = (pad, y, inner, 40)
    y += 40 + 12
    positions["point_caption"] = (pad, y)
    y += 20
    positions["buy_label"] = (xs[0], y)
    positions["confirm_label"] = (xs[1], y)
    positions["submit_label"] = (xs[2], y)
    y += label_h + 4
    positions["buy_well"] = (xs[0], y, col, field_h)
    positions["confirm_well"] = (xs[1], y, col, field_h)
    positions["submit_well"] = (xs[2], y, col, field_h)
    y += field_h + 10
    positions["save_button"] = (pad, y, inner, 36)
    y += 48
    half = (inner - gap) // 2
    positions["calibrate_button"] = (pad, y, half, 36)
    positions["negative_button"] = (pad + half + gap, y, half, 36)
    y += 36
    positions["content_bottom"] = y
    hint_top = max(y + 16, card_height - 48)
    positions["hint_line"] = (pad, hint_top, inner, 1)
    positions["hint_label"] = (pad, hint_top + 8, inner, 28)
    positions["fits"] = y + 8 <= card_height - 8
    return positions


def run_native_console(application, *, start=True) -> dict | None:
    from process_utils import unblock_downloaded_binaries

    unblock_downloaded_binaries()
    import clr

    clr.AddReference("System.Windows.Forms")
    clr.AddReference("System.Drawing")
    from System import DateTime, Decimal

    # Python.NET 3 不会把 int 隐式转成枚举或 Decimal，浮点数也不会再截成整数。
    # 枚举用枚举成员；NumericUpDown 的值用 Decimal，读回来用 Decimal.ToInt32。
    from System.Drawing import Color, Font, FontStyle, Point, Region, Size
    from System.Drawing.Drawing2D import GraphicsPath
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
        Panel,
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

    font = ui_font(10)
    heading_font = ui_font(22, bold=True)
    status_font = ui_font(18, bold=True)
    input_font = ui_font(11)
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
    FIELD = Color.FromArgb(245, 245, 247)
    NIGHT = Color.FromArgb(11, 11, 13)
    NIGHT_TEXT = Color.FromArgb(209, 209, 214)
    NIGHT_MUTED = Color.FromArgb(174, 174, 178)
    NO_BORDER = getattr(BorderStyle, "None")

    def rounded_region(width, height, radius):
        radius = int(min(radius, width // 2, height // 2))
        diameter = radius * 2
        path = GraphicsPath()
        path.AddArc(0, 0, diameter, diameter, 180.0, 90.0)
        path.AddArc(width - diameter, 0, diameter, diameter, 270.0, 90.0)
        path.AddArc(width - diameter, height - diameter, diameter, diameter, 0.0, 90.0)
        path.AddArc(0, height - diameter, diameter, diameter, 90.0, 90.0)
        path.CloseFigure()
        region = Region(path)
        path.Dispose()
        return region

    def clip_round(control, radius):
        width = control.Width
        height = control.Height
        if width < 8 or height < 8:
            return
        old = control.Region
        control.Region = rounded_region(width, height, radius)
        if old is not None:
            old.Dispose()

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
    # 1366×768 扣掉任务栏后工作区大约高 728。外框再占约 40，客户区按 660 才能整窗落进去。
    client_w, client_h = 1240, 660
    try:
        from System.Windows.Forms import Screen

        area = Screen.PrimaryScreen.WorkingArea
        client_w = min(1240, max(1024, int(area.Width) - 48))
        client_h = min(700, max(620, int(area.Height) - 68))
    except Exception:
        pass
    form.ClientSize = Size(client_w, client_h)
    form.MinimumSize = Size(1024, 640)
    form.StartPosition = FormStartPosition.CenterScreen
    form.FormBorderStyle = FormBorderStyle.Sizable

    split = SplitContainer()
    # 先给出足够的宽度再设分隔条。默认宽度大约 150，直接写固定值会抛异常。
    split.Size = Size(max(1000, client_w - 20), max(620, client_h - 20))
    split.SplitterWidth = 12
    split.BackColor = PAPER
    split.BorderStyle = NO_BORDER
    split.Dock = DockStyle.Fill
    split.Panel1MinSize = 560
    split.Panel2MinSize = 320
    split.SplitterDistance = max(560, split.Width - 340)
    form.Controls.Add(split)
    left = split.Panel1
    right = split.Panel2
    left.BackColor = PAPER
    right.BackColor = PAPER

    config_card = Panel()
    config_card.BackColor = WHITE
    left.Controls.Add(config_card)
    action_card = Panel()
    action_card.BackColor = WHITE
    right.Controls.Add(action_card)
    timing_card = Panel()
    timing_card.BackColor = FIELD
    action_card.Controls.Add(timing_card)
    log_card = Panel()
    log_card.BackColor = NIGHT
    right.Controls.Add(log_card)
    log_head = Panel()
    log_head.BackColor = Color.FromArgb(22, 22, 24)
    log_card.Controls.Add(log_head)
    option_bar = Panel()
    option_bar.BackColor = FIELD
    config_card.Controls.Add(option_bar)
    hint_line = Panel()
    hint_line.BackColor = LINE
    hint_line.Height = 1
    config_card.Controls.Add(hint_line)

    def add_label(parent, text, caption_font=None, color=INK, back=WHITE):
        label = Label()
        label.Text = text
        label.AutoSize = True
        label.Font = caption_font or font
        label.ForeColor = color
        label.BackColor = back
        parent.Controls.Add(label)
        return label

    def add_well(parent):
        well = Panel()
        well.Height = 44
        well.BackColor = FIELD
        box = TextBox()
        box.BorderStyle = NO_BORDER
        box.BackColor = FIELD
        box.ForeColor = INK
        box.Font = input_font
        well.Controls.Add(box)
        parent.Controls.Add(well)
        return well, box

    heading = add_label(config_card, "安卓配置", heading_font, INK)
    server_label = add_label(config_card, "Appium 服务地址", color=MUTED)
    server_well, server_box = add_well(config_card)
    device_caption = add_label(config_card, "连接", color=SOFT)
    device_caption.Visible = False
    device_label = add_label(config_card, "设备名", color=MUTED)
    version_label = add_label(config_card, "Android 版本", color=MUTED)
    count_label = add_label(config_card, "购票数量", color=MUTED)
    device_well = Panel()
    device_well.BackColor = FIELD
    config_card.Controls.Add(device_well)
    device_box = ComboBox()
    device_box.DropDownStyle = ComboBoxStyle.DropDown
    device_box.FlatStyle = FlatStyle.Flat
    device_box.BackColor = FIELD
    device_box.ForeColor = INK
    device_box.Font = input_font
    device_well.Controls.Add(device_box)
    version_well, version_box = add_well(config_card)
    count_well = Panel()
    count_well.BackColor = FIELD
    config_card.Controls.Add(count_well)
    count_box = NumericUpDown()
    count_box.BorderStyle = NO_BORDER
    count_box.BackColor = FIELD
    count_box.ForeColor = INK
    count_box.Font = input_font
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
    count_well.Controls.Add(count_box)

    ticket_caption = add_label(config_card, "票档", color=SOFT)
    ticket_caption.Visible = False
    price_label = add_label(config_card, "票档单价", color=MUTED)
    price_well, price_box = add_well(config_card)
    total_caption = add_label(config_card, "预计总价", color=MUTED)
    total_well = Panel()
    total_well.BackColor = FIELD
    config_card.Controls.Add(total_well)
    total_label = add_label(total_well, "未填单价", color=SOFT, back=FIELD)
    time_label = add_label(config_card, "抢购时间（北京时间）", color=MUTED)
    time_well = Panel()
    time_well.BackColor = FIELD
    config_card.Controls.Add(time_well)
    time_box = DateTimePicker()
    time_box.Format = DateTimePickerFormat.Custom
    time_box.CustomFormat = "yyyy-MM-dd HH:mm:ss"
    time_box.ShowUpDown = True
    time_box.Font = input_font
    time_box.CalendarFont = input_font
    time_well.Controls.Add(time_box)

    commit_box = CheckBox()
    commit_box.Text = "自动提交"
    commit_box.AutoSize = True
    commit_box.BackColor = FIELD
    commit_box.ForeColor = INK
    commit_box.Font = font
    fast_box = CheckBox()
    fast_box.Text = "极速模式"
    fast_box.AutoSize = True
    fast_box.Checked = True
    fast_box.BackColor = FIELD
    fast_box.ForeColor = INK
    fast_box.Font = font
    option_bar.Controls.Add(commit_box)
    option_bar.Controls.Add(fast_box)

    point_caption = add_label(config_card, "坐标", color=SOFT)
    buy_label = add_label(config_card, "立即购票", color=MUTED)
    confirm_label = add_label(config_card, "确定", color=MUTED)
    submit_label = add_label(config_card, "立即提交", color=MUTED)
    buy_well, buy_box = add_well(config_card)
    confirm_well, confirm_box = add_well(config_card)
    submit_well, submit_box = add_well(config_card)

    button_kinds = {}

    def make_button(parent, text, kind):
        button = Button()
        button.Text = text
        button.Font = ui_font(13 if kind == "primary" else 10, bold=(kind == "primary"))
        button.FlatStyle = FlatStyle.Flat
        button.UseVisualStyleBackColor = False
        button.Cursor = Cursors.Hand
        button.FlatAppearance.BorderColor = LINE
        button.FlatAppearance.BorderSize = 1 if kind == "outline" else 0
        palette = {
            "primary": (BLUE, Color.White, BLUE_HOVER, Color.FromArgb(210, 210, 215), Color.White),
            "stop": (STOP_BG, RED_DARK, STOP_HOVER, Color.FromArgb(233, 233, 238), SOFT),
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
        button_kinds[button] = kind
        parent.Controls.Add(button)
        return button

    save_button = make_button(config_card, "保存配置", "outline")
    calibrate_button = make_button(config_card, "自动采集坐标", "outline")
    negative_button = make_button(config_card, "采集已预约模板", "outline")
    hint_label = add_label(
        config_card,
        "请先在手机大麦 App 中登录并完成预约，停在目标详情页。",
        color=MUTED,
    )
    hint_label.AutoSize = False

    status_dot = add_label(action_card, "●", color=GREEN, back=WHITE)
    status_label = add_label(action_card, "就绪", status_font, INK, WHITE)
    message_label = add_label(action_card, "连接手机后即可开始", color=MUTED, back=WHITE)
    message_label.AutoSize = False

    start_button = make_button(action_card, "开始安卓抢票", "primary")
    stop_button = make_button(action_card, "停止任务", "stop")
    stop_button.Enabled = False
    refresh_button = make_button(action_card, "重新检测设备", "outline")
    check_button = make_button(action_card, "检查安卓环境", "outline")
    sync_button = make_button(action_card, "对时检查", "outline")
    network_button = make_button(action_card, "网络测试", "outline")
    performance_button = make_button(action_card, "设备性能测试", "outline")
    prewarm_button = make_button(action_card, "预热票档页", "outline")

    timing_caption = add_label(action_card, "本次耗时", color=SOFT, back=WHITE)
    timing_box = TextBox()
    timing_box.Multiline = True
    timing_box.ReadOnly = True
    timing_box.ScrollBars = ScrollBars.Vertical
    timing_box.BorderStyle = NO_BORDER
    timing_box.BackColor = FIELD
    timing_box.ForeColor = INK
    timing_box.Font = font
    timing_card.Controls.Add(timing_box)
    timing_empty = add_label(timing_card, "开抢后显示各阶段耗时", color=SOFT, back=FIELD)

    log_caption = add_label(log_head, "运行日志", color=NIGHT_MUTED, back=Color.FromArgb(22, 22, 24))
    log_box = TextBox()
    log_box.Multiline = True
    log_box.ReadOnly = True
    log_box.ScrollBars = ScrollBars.Vertical
    log_box.BorderStyle = NO_BORDER
    log_box.BackColor = NIGHT
    log_box.ForeColor = NIGHT_TEXT
    try:
        log_box.Font = Font("Consolas", 10)
    except Exception:
        log_box.Font = font
    log_card.Controls.Add(log_box)
    log_empty = add_label(log_card, "日志会写在这里", color=NIGHT_MUTED, back=NIGHT)

    layout_guard = {"busy": False}

    def place_well(well, box, x, y, width, height):
        well.Visible = True
        well.Location = Point(x, y)
        well.Size = Size(width, height)
        box.Location = Point(10, max(6, (height - 22) // 2))
        box.Width = max(24, width - 20)
        clip_round(well, 10)

    def place_host(well, control, x, y, width, height, inset_x, inset_y, control_h):
        well.Visible = True
        well.Location = Point(x, y)
        well.Size = Size(width, height)
        control.Location = Point(inset_x, inset_y)
        control.Size = Size(max(40, width - inset_x * 2), control_h)
        clip_round(well, 10)

    def round_button(button):
        kind = button_kinds.get(button)
        radius = button.Height // 2 if kind in ("primary", "stop") else 12
        clip_round(button, radius)

    def layout_left(_sender=None, _args=None):
        if layout_guard["busy"]:
            return
        width = left.ClientSize.Width
        height = left.ClientSize.Height
        if width < 360 or height < 240:
            return
        layout_guard["busy"] = True
        try:
            margin = 12
            card_w = width - margin * 2
            card_h = height - margin * 2
            config_card.Location = Point(margin, margin)
            config_card.Size = Size(card_w, card_h)
            spots = layout_config_positions(card_w, card_h, bool(server_box.Visible))

            def put_label(label, key):
                x, y = spots[key]
                label.Location = Point(x, y)

            def put_well(well, box, key):
                x, y, w, h = spots[key]
                place_well(well, box, x, y, w, h)

            def put_host(well, control, key, inset_x, inset_y, control_h):
                x, y, w, h = spots[key]
                place_host(well, control, x, y, w, h, inset_x, inset_y, control_h)

            put_label(heading, "heading")
            server_label.Visible = bool(server_box.Visible)
            server_well.Visible = bool(server_box.Visible)
            if server_box.Visible:
                put_label(server_label, "server_label")
                put_well(server_well, server_box, "server_well")
            put_label(device_label, "device_label")
            put_label(version_label, "version_label")
            put_label(count_label, "count_label")
            put_host(device_well, device_box, "device_well", 8, 6, 24)
            put_well(version_well, version_box, "version_well")
            put_host(count_well, count_box, "count_well", 8, 4, 24)
            put_label(price_label, "price_label")
            put_label(total_caption, "total_caption")
            put_label(time_label, "time_label")
            put_well(price_well, price_box, "price_well")
            tx, ty, tw, th = spots["total_well"]
            total_well.Location = Point(tx, ty)
            total_well.Size = Size(tw, th)
            total_label.Location = Point(12, 8)
            clip_round(total_well, 10)
            put_host(time_well, time_box, "time_well", 8, 4, 28)
            ox, oy, ow, oh = spots["option_bar"]
            option_bar.Location = Point(ox, oy)
            option_bar.Size = Size(ow, oh)
            commit_box.Location = Point(14, 10)
            fast_box.Location = Point(max(150, ow // 2), 10)
            clip_round(option_bar, 12)
            put_label(point_caption, "point_caption")
            put_label(buy_label, "buy_label")
            put_label(confirm_label, "confirm_label")
            put_label(submit_label, "submit_label")
            put_well(buy_well, buy_box, "buy_well")
            put_well(confirm_well, confirm_box, "confirm_well")
            put_well(submit_well, submit_box, "submit_well")
            for button, key in (
                (save_button, "save_button"),
                (calibrate_button, "calibrate_button"),
                (negative_button, "negative_button"),
            ):
                x, y, w, h = spots[key]
                button.Location = Point(x, y)
                button.Size = Size(w, h)
                round_button(button)
            hx, hy, hw, hh = spots["hint_line"]
            hint_line.Location = Point(hx, hy)
            hint_line.Size = Size(hw, hh)
            lx, ly, lw, lh = spots["hint_label"]
            hint_label.Location = Point(lx, ly)
            hint_label.Size = Size(lw, lh)
            if spots["fits"]:
                config_card.AutoScroll = False
            else:
                config_card.AutoScroll = True
                config_card.AutoScrollMinSize = Size(0, spots["content_bottom"] + 72)
            clip_round(config_card, 18)
        finally:
            layout_guard["busy"] = False

    def layout_right(_sender=None, _args=None):
        if layout_guard["busy"]:
            return
        width = right.ClientSize.Width
        height = right.ClientSize.Height
        if width < 280 or height < 280:
            return
        layout_guard["busy"] = True
        try:
            margin = 16
            card_w = width - margin * 2
            pad = 22
            inner = card_w - pad * 2
            gap = 10
            y = 22
            status_dot.Location = Point(pad, y + 6)
            status_label.Location = Point(pad + 22, y)
            y += 40
            message_label.Location = Point(pad, y)
            message_label.Size = Size(inner, 24)
            y += 34
            start_button.Location = Point(pad, y)
            start_button.Size = Size(inner, 52)
            round_button(start_button)
            y += 62
            stop_button.Location = Point(pad, y)
            stop_button.Size = Size(inner, 40)
            round_button(stop_button)
            y += 52
            col = max(96, (inner - gap) // 2)
            grid = (
                (refresh_button, check_button),
                (sync_button, network_button),
                (performance_button, prewarm_button),
            )
            for row, pair in enumerate(grid):
                for column, button in enumerate(pair):
                    button.Location = Point(pad + column * (col + gap), y + row * 48)
                    button.Size = Size(col, 40)
                    round_button(button)
            y += 48 * 3 + 6
            timing_caption.Location = Point(pad, y)
            y += 24
            timing_card.Location = Point(pad, y)
            timing_card.Size = Size(inner, 72)
            timing_box.Location = Point(14, 8)
            timing_box.Size = Size(max(40, inner - 28), 56)
            timing_empty.Location = Point(14, 26)
            clip_round(timing_card, 14)
            y += 72 + 22
            action_card.Location = Point(margin, margin)
            action_card.Size = Size(card_w, y)
            clip_round(action_card, 22)
            log_top = margin + y + 12
            log_h = max(72, height - log_top - margin)
            log_card.Location = Point(margin, log_top)
            log_card.Size = Size(card_w, log_h)
            log_head.Location = Point(0, 0)
            log_head.Size = Size(card_w, 46)
            log_caption.Location = Point(18, 13)
            log_box.Location = Point(16, 58)
            log_box.Size = Size(max(40, card_w - 32), max(70, log_h - 74))
            log_empty.Location = Point(18, 62)
            clip_round(log_card, 18)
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
        begin_ui_invoke(form, action)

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
        server_well.Visible = not managed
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
            total_label.Text = f"¥{shown}"
            total_label.ForeColor = INK
        else:
            total_label.Text = "未填单价"
            total_label.ForeColor = SOFT

    def append_log(entry):
        log_empty.Visible = False
        line = f"{entry.get('time', '')}  {entry.get('text', '')}\r\n"
        log_box.AppendText(line)
        timing = parse_timing_line(entry.get("text") or "")
        if timing:
            timing_empty.Visible = False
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
                def complete():
                    try:
                        done(result)
                    except Exception:
                        logging.exception("界面回调执行失败")

                try:
                    ui(complete)
                except Exception:
                    logging.exception("无法更新界面")
            finally:
                state["busy"] = False

        threading.Thread(target=runner, daemon=True).start()

    def save_config(_sender, _args):
        config = current_config()

        def work():
            return application.android_store.save(config)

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
        config = current_config()

        def work():
            application.android_store.save(config)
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

    def show_config_report(title, operation):
        config = current_config()
        show_report(title, lambda: operation(config))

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
        answer = MessageBox.Show(
            "程序将从当前可购买详情页自动进入票档页和确认页，采集三个按钮坐标。"
            "期间请勿操作手机；程序绝不会点击「立即提交」。是否继续？",
            "自动采集坐标",
            MessageBoxButtons.YesNo,
            MessageBoxIcon.Information,
        )
        if answer != DialogResult.Yes:
            return
        config = current_config()
        set_message("正在自动跳转并采集坐标，请勿操作手机…")

        def done(result):
            fill_config(result.get("config") or {})
            points = "\n".join(
                f"{item.get('page')}「{item.get('button')}」：{item.get('point')}"
                for item in result.get("results") or []
            )
            warning = result.get("warning") or ""
            append_log(
                {
                    "time": "",
                    "text": f"{result.get('message') or '坐标采集完成'}\n{points}\n{warning}",
                }
            )
            set_message("坐标自动采集完成，未提交订单")

        background(lambda: application.calibrate_android(config), done)

    def calibrate_negative(_sender, _args):
        config = current_config()

        def done(result):
            fill_config(result.get("config") or {})
            set_message(f"已保存负向模板 {result.get('template_path') or ''}")

        background(lambda: application.calibrate_negative(config), done)

    save_button.Click += save_config
    refresh_button.Click += refresh_devices
    check_button.Click += check_environment
    network_button.Click += lambda sender, args: show_config_report(
        "网络测试", application.network_test_android
    )
    performance_button.Click += lambda sender, args: show_config_report(
        "设备性能测试", application.performance_test_android
    )
    prewarm_button.Click += lambda sender, args: show_config_report(
        "预热票档页", application.prewarm_android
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
