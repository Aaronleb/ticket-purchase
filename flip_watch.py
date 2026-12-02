# -*- coding: UTF-8 -*-
"""Canvas 自绘底栏的实时模板感知。

Scrcpy 持续视频帧只保留最新帧并裁剪购买栏；区域未变化时不执行匹配，
变化后只接受“立即预订／立即购票／立即购买”正面模板命中。极速模式不调用
OCR，也不把像素变化、“已预约”或未知画面当作放行信号；传入 expected_texts
时会在模板命中后 OCR 一次，拒绝“立即预订”等未授权文案。开售时刻之后如果
模板全部未命中，而底栏相对开售前发生了稳定的大幅翻转，则自动补采当前帧
为新模板并立即放行；落盘在后台线程，不占用点击路径。文件末尾的 u2 OCR
实现仅保留给旧调用方，不参与极速模式。
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


FLIP_KEYWORDS = ("立即预订", "立即购票", "立即购买")
# 裁剪屏幕底部条带感知翻转（底栏固定在底部区域）
BOTTOM_STRIP_RATIO = 0.82
# 每轮之间的间隔
POLL_GAP = 0.15
# OCR 单轮超时
OCR_TIMEOUT = 15.0

_DEFAULT_OCR_TOOL = Path(__file__).resolve().parent / "tools" / "damai_ocr"


class FlipWatchError(RuntimeError):
    """u2 agent 不可用，无法启用翻转感知。"""


def _spawn_daemon(ocr_tool: Path):
    """启动 OCR 常驻进程，返回 (进程, 首行) 或失败时 None。"""
    try:
        proc = subprocess.Popen(
            [sys.executable, str(ocr_tool), "--daemon"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        first = proc.stdout.readline().strip()
        if proc.poll() is not None or first != "READY":
            proc.kill()
            return None
        return proc
    except OSError:
        return None


class _DaemonOcr:
    """复用常驻 OCR 进程；进程死掉则退回一次性调用。"""

    _proc = None
    _tool = None

    @classmethod
    def texts(cls, crop_path: str, ocr_tool: Path) -> list[str]:
        if getattr(sys, "frozen", False):
            # 打包后不能再启动 tools/damai_ocr 子进程，改用进程内识别
            return _oneshot_texts(crop_path, ocr_tool)
        if cls._tool != ocr_tool:
            cls._proc = None  # 工具路径变了，旧进程不用了
            cls._tool = ocr_tool
        lines = cls._ask_daemon(crop_path, ocr_tool)
        if lines is None:
            return _oneshot_texts(crop_path, ocr_tool)
        return lines

    @classmethod
    def _ask_daemon(cls, crop_path: str, ocr_tool: Path):
        if cls._proc is None:
            cls._proc = _spawn_daemon(ocr_tool)
        proc = cls._proc
        if proc is None:
            return None
        try:
            proc.stdin.write(crop_path + "\n")
            proc.stdin.flush()
            lines = []
            while True:
                line = proc.stdout.readline()
                if not line:  # 进程退出
                    cls._proc = None
                    return None
                line = line.strip()
                if line == "===END===":
                    return lines
                if line.startswith("ERROR\t"):
                    continue
                lines.append(line)
        except (OSError, ValueError):
            cls._proc = None
            return None


def _oneshot_texts(crop_path: str, ocr_tool: Path) -> list[str]:
    if getattr(sys, "frozen", False):
        import ocr_tool

        return [text for _x, _y, _score, text in ocr_tool.recognize(crop_path)]
    try:
        result = subprocess.run(
            [sys.executable, str(ocr_tool), crop_path],
            capture_output=True, text=True, timeout=OCR_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return [
        parts[3]
        for line in result.stdout.splitlines()
        if len(parts := line.split("\t")) == 4
    ]


STRIP_STABLE_RATIO = 0.88  # 与按钮坐标区（约 0.945 屏高）对齐，留余量
STABLE_THRESHOLD = 5.0  # 相邻两帧底栏平均像素差（0~255）低于此值算稳定
STABLE_ROUNDS = 2  # 连续几轮稳定才认为渲染完成


def make_strip_stable_waiter(device: str):
    """连接设备端 u2 agent，返回 (名称, wait)。

    wait(timeout_seconds) -> bool：轮询截图比对底栏区域，连续 STABLE_ROUNDS
    轮像素基本不变返回 True（渲染完成，可盲点坐标）；超时返回 False。
    截图异常（agent 掉线）抛 FlipWatchError。
    """
    try:
        import uiautomator2 as u2
    except ImportError as exc:
        raise FlipWatchError(f"uiautomator2 未安装：{exc}") from exc
    try:
        d = u2.connect(device)
        d.info  # 探活
    except Exception as exc:
        raise FlipWatchError(
            f"无法连接设备端 u2 agent（{type(exc).__name__}: {exc}）；"
            "手机连上后执行 .venv/bin/python -m uiautomator2 init 安装"
        ) from exc

    from PIL import ImageChops, ImageStat

    def _strip():
        image = d.screenshot()
        top = int(image.height * STRIP_STABLE_RATIO)
        return image.crop((0, top, image.width, image.height)).convert("L")

    def wait(timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        prev = None
        stable = 0
        while time.monotonic() < deadline:
            try:
                cur = _strip()
            except Exception as exc:
                raise FlipWatchError(
                    f"u2 截图失败（{type(exc).__name__}: {exc}）"
                ) from exc
            if prev is not None:
                diff = ImageChops.difference(cur, prev)
                mean = sum(ImageStat.Stat(diff).mean) / len(diff.getbands())
                stable = stable + 1 if mean <= STABLE_THRESHOLD else 0
                if stable >= STABLE_ROUNDS:
                    return True
            prev = cur
        return False

    return "u2 底栏渲染稳定检测", wait


SCRCPY_DIFF_THRESHOLD = 4.0
SCRCPY_TEMPLATE_THRESHOLD = 0.86
# 半分辨率最高分低于此值时，全分辨率也不可能过 0.86，用来丢掉明显不匹配的尺度。
# 实测同一按钮半分辨率与全分辨率分数差在 0.02 以内。
TEMPLATE_HALF_REJECT = 0.70
# 1.0 优先：模板来自同一路画面时几乎就是原始尺寸，命中可以少做后面 7 次匹配
TEMPLATE_SCALES = (1.0, 0.8, 1.25, 0.67, 1.5, 0.59, 2.0, 0.5)
SCRCPY_TEMPLATE_DIR = Path(__file__).resolve().parent / "resources" / "flip-templates"

# 票档页「确定」按钮的固定区域模板。底部栏左侧价格块宽度会随金额变化，
# 只裁右侧固定的按钮框，价格从 480 变成 1280 也不影响模板。
SKU_CONFIRM_PREFIX = "sku-confirm"
SUBMIT_TEMPLATE_PREFIX = "sku-submit"
# 采集模板时的裁剪半宽/半高（相对屏幕），只含按钮本体
SKU_TEMPLATE_HALF_WIDTH = 0.19
SKU_TEMPLATE_HALF_HEIGHT = 0.030
# 运行时在该区域里搜模板，比模板本身略大，保证模板能被完整包含
SKU_SEARCH_HALF_WIDTH = 0.22
SKU_SEARCH_HALF_HEIGHT = 0.05

# 可购买状态的底栏通常是有颜色的（大麦是橙红渐变），但部分页面“已预约”
# 底栏也是橙色，所以着色只作辅助判断，不能单独放行。
# 灰度模板只能证明“文字还在”，开售前后文字相同，所以再加一道着色判断：
# 只有按钮中心这块区域被着色（饱和度高）时才认为按钮真的翻转了。
ENABLED_PATCH_HALF_W = 0.10  # 相对屏宽的取样半宽
ENABLED_PATCH_HALF_H = 0.02  # 相对屏高的取样半高
ENABLED_MIN_SATURATION = 90  # HSV 饱和度阈值（0~255）
ENABLED_PATCH_RATIO = 0.35  # 取样区里高饱和像素的最低占比

# 模板全部未命中时的自动补采：开售时刻之后，底栏相对开售前发生稳定的大幅
# 变化才放行，并把这一帧保存为新模板。补采落盘放在后台线程，不占点击路径。
AUTO_CAPTURE_DIFF_THRESHOLD = 7.0  # 与开售前底栏的最小灰度差
AUTO_CAPTURE_STABLE_DIFF = 2.0  # 连续两帧之间允许的抖动
AUTO_TEMPLATE_KEEP = 4  # 最多保留几份自动补采模板


def _scrcpy_crop(frame, focus_point=None, screen_size=None):
    height, width = frame.shape[:2]
    if focus_point and screen_size and all(screen_size):
        scale_x = width / screen_size[0]
        scale_y = height / screen_size[1]
        center_x = int(focus_point[0] * scale_x)
        center_y = int(focus_point[1] * scale_y)
        half_width = max(120, int(width * 0.24))
        left = max(0, center_x - half_width)
        right = min(width, center_x + half_width)
        top = max(0, center_y - int(height * 0.075))
        bottom = min(height, center_y + int(height * 0.04))
        if right > left and bottom > top:
            return frame[top:bottom, left:right]
    top = int(height * BOTTOM_STRIP_RATIO)
    return frame[top:, :]


def _small_gray(crop, cv2):
    return cv2.resize(
        cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY),
        (160, 64),
        interpolation=cv2.INTER_AREA,
    )


def _button_is_enabled(frame, focus_point, screen_size, cv2):
    """按钮中心区域是否已着色（大麦可购买态是橙红，未开售是灰暗色）。

    没有按钮坐标时退回模板判断，不做额外拦截。
    """
    if not focus_point or not screen_size or not all(screen_size):
        return True
    height, width = frame.shape[:2]
    center_x = int(focus_point[0] * width / screen_size[0])
    center_y = int(focus_point[1] * height / screen_size[1])
    half_width = max(30, int(width * ENABLED_PATCH_HALF_W))
    half_height = max(20, int(height * ENABLED_PATCH_HALF_H))
    left = max(0, center_x - half_width)
    right = min(width, center_x + half_width)
    top = max(0, center_y - half_height)
    bottom = min(height, center_y + half_height)
    patch = frame[top:bottom, left:right]
    if patch.size == 0:
        return False
    saturation = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)[:, :, 1]
    return float((saturation >= ENABLED_MIN_SATURATION).mean()) >= ENABLED_PATCH_RATIO


def _buy_button_crop(frame, focus_point, screen_size, cv2):
    """按校准模板的比例裁出按钮灰度图；没有坐标时返回 None。"""
    if not focus_point or not screen_size or not all(screen_size):
        return None
    height, width = frame.shape[:2]
    center_x = int(focus_point[0] * width / screen_size[0])
    center_y = int(focus_point[1] * height / screen_size[1])
    half_width = max(60, int(width * 0.18))
    half_height = max(20, int(height * 0.035))
    left = max(0, center_x - half_width)
    right = min(width, center_x + half_width)
    top = max(0, center_y - half_height)
    bottom = min(height, center_y + half_height)
    if right <= left or bottom <= top:
        return None
    return cv2.cvtColor(frame[top:bottom, left:right], cv2.COLOR_BGR2GRAY)


def _save_auto_template_async(image, directory, cv2):
    """后台落盘自动补采的模板，避免阻塞放行后的第一次点击。"""

    def _write():
        try:
            directory.mkdir(parents=True, exist_ok=True)
            destination = directory / f"auto-{int(time.time() * 1000)}.png"
            _imwrite_png(cv2, destination, image)
            existing = sorted(
                directory.glob("auto-*.png"),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
            for stale in existing[AUTO_TEMPLATE_KEEP:]:
                stale.unlink(missing_ok=True)
        except Exception:
            # 补采只是为下次运行留模板，失败不能影响本次放行
            pass

    threading.Thread(target=_write, daemon=True).start()


def _save_live_template_async(image, directory, cv2):
    """保存开售态「立即购买」按钮模板（只存一次），下次开抢匹配更快。"""

    def _write():
        try:
            directory.mkdir(parents=True, exist_ok=True)
            destination = directory / "buy-live.png"
            if destination.exists():
                return
            _imwrite_png(cv2, destination, image)
            print(f"已保存开售态底栏模板：{destination.name}")
        except Exception:
            # 模板只是下次提速，失败不影响本次放行
            pass

    threading.Thread(target=_write, daemon=True).start()


NEGATIVE_TEMPLATE_PREFIX = "negative-"
# 自动补采/开售瞬间落盘的模板没有经过文字校验，可能把“立即预订”等状态
# 当成“立即购票”存下来；默认不把它们当作放行依据，只保留作现场取证。
UNVERIFIED_TEMPLATE_PREFIXES = ("auto-",)
UNVERIFIED_TEMPLATE_STEMS = {"buy-live"}


def _is_verified_buy_template(path: Path) -> bool:
    stem = path.stem
    if stem.startswith(NEGATIVE_TEMPLATE_PREFIX) or stem.startswith("sku-"):
        return False
    if stem.startswith(UNVERIFIED_TEMPLATE_PREFIXES) or stem in UNVERIFIED_TEMPLATE_STEMS:
        return False
    return True


def _imread_gray(cv2, path):
    """读灰度模板；用字节流绕过 OpenCV 在 Windows 中文路径下的打开失败。"""
    import numpy as np

    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    if not data:
        return None
    return cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)


def _imwrite_png(cv2, path, image) -> bool:
    """写 PNG；同样走字节流，避免 Windows 中文用户名导致 cv2.imwrite 静默失败。"""
    ok, buffer = cv2.imencode(".png", image)
    if not ok:
        return False
    Path(path).write_bytes(buffer.tobytes())
    return True


def buy_template_dir(template_dir=None) -> Path:
    """底栏模板目录：优先使用校准目录，未配置时用随包资源目录。"""
    return Path(template_dir) if template_dir else SCRCPY_TEMPLATE_DIR


def has_buy_templates(template_dir=None) -> bool:
    """启动前快速检查底栏正面模板是否存在且是有效 PNG（不加载 OpenCV）。"""
    directory = buy_template_dir(template_dir)
    if not directory.is_dir():
        return False
    for path in directory.glob("*.png"):
        if not _is_verified_buy_template(path):
            continue
        try:
            with path.open("rb") as handle:
                if handle.read(8) == b"\x89PNG\r\n\x1a\n":
                    return True
        except OSError:
            continue
    return False


# 同一批文件在一次开抢里会被底栏、票档、确认页重复加载；缓存解码结果，
# 关键路径上不再读盘。
_TEMPLATE_LOAD_CACHE = {}
_TEMPLATE_PREPARE_CACHE = {}


def _load_gray_templates(cv2, paths):
    key = tuple(
        (str(path), path.stat().st_mtime_ns) for path in paths
    )
    cached = _TEMPLATE_LOAD_CACHE.get(key)
    if cached is not None:
        return cached
    templates = []
    for path in paths:
        image = _imread_gray(cv2, path)
        if image is not None and image.size:
            templates.append((path.stem, image))
    _TEMPLATE_LOAD_CACHE[key] = templates
    return templates


def _load_scrcpy_templates(cv2, template_dir=None):
    """正面模板：只加载详情页底栏模板，排除负向与票档页「确定」模板。"""
    directory = buy_template_dir(template_dir)
    if not directory.is_dir():
        return []
    paths = [
        path
        for path in sorted(directory.glob("*.png"))
        if _is_verified_buy_template(path)
    ]
    return _load_gray_templates(cv2, paths)


def _load_named_templates(cv2, prefix, template_dir=None):
    directory = buy_template_dir(template_dir)
    if not directory.is_dir():
        return []
    return _load_gray_templates(cv2, sorted(directory.glob(f"{prefix}*.png")))


def _load_sku_confirm_templates(cv2, template_dir=None):
    """票档页「确定」按钮模板：只加载 sku-confirm 前缀。"""
    return _load_named_templates(cv2, SKU_CONFIRM_PREFIX, template_dir)


def _load_submit_templates(cv2, template_dir=None):
    """确认页「立即提交」按钮模板：只加载 sku-submit 前缀。"""
    return _load_named_templates(cv2, SUBMIT_TEMPLATE_PREFIX, template_dir)


def _load_scrcpy_negatives(cv2, template_dir=None):
    """负向模板：命中“已预约/未开售”时拒绝放行。"""
    directory = buy_template_dir(template_dir)
    if not directory.is_dir():
        return []
    return _load_gray_templates(
        cv2, sorted(directory.glob(f"{NEGATIVE_TEMPLATE_PREFIX}*.png"))
    )


def _prepare_templates(templates, cv2):
    """把每个尺度的全分辨率/半分辨率模板提前算好，匹配循环里只做 matchTemplate。"""
    key = tuple(id(image) for _name, image in templates)
    cached = _TEMPLATE_PREPARE_CACHE.get(key)
    if cached is not None:
        return cached
    prepared = []
    for name, image in templates:
        variants = []
        for scale in TEMPLATE_SCALES:
            width = max(1, int(image.shape[1] * scale))
            height = max(1, int(image.shape[0] * scale))
            full = (
                image
                if scale == 1.0
                else cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA)
            )
            half = cv2.resize(
                full,
                (max(1, full.shape[1] // 2), max(1, full.shape[0] // 2)),
                interpolation=cv2.INTER_AREA,
            )
            variants.append((scale, full, half))
        prepared.append((name, variants))
    if len(_TEMPLATE_PREPARE_CACHE) > 12:
        _TEMPLATE_PREPARE_CACHE.clear()
    _TEMPLATE_PREPARE_CACHE[key] = prepared
    return prepared


def _template_score(gray, templ, cv2):
    if (
        templ.size == 0
        or templ.shape[0] > gray.shape[0]
        or templ.shape[1] > gray.shape[1]
    ):
        return -1.0
    return float(cv2.matchTemplate(gray, templ, cv2.TM_CCOEFF_NORMED).max())


def _note_score(stats, score, name, scale):
    if stats is None or score < 0 or score <= stats.get("score", -1.0):
        return
    stats.update({"score": score, "template": name, "scale": scale})


def button_text_allowed(text, expected_texts) -> bool:
    """OCR 文本是否命中允许的按钮文案；空文本一律拒绝。"""
    normalized = "".join(str(text or "").split())
    if not normalized:
        return False
    expected = [str(item).strip() for item in (expected_texts or ()) if str(item).strip()]
    if not expected:
        return True
    return any(item in normalized for item in expected)


def _warm_up_ocr():
    """后台预热 OCR，避免首次识别在放行关键路径上加载模型。"""
    try:
        import ocr_tool

        ocr_tool.warmup()
    except Exception:  # noqa: BLE001 - 预热失败不影响主流程
        pass


def _read_button_text(crop, ocr_reader=None) -> str:
    """读取底栏按钮文字；OCR 不可用时返回空串，由调用方按失败处理。"""
    if ocr_reader is not None:
        try:
            return str(ocr_reader(crop) or "")
        except Exception:  # noqa: BLE001 - 自定义 OCR 失败只返回空
            return ""
    try:
        import ocr_tool

        rows = ocr_tool.recognize_array(crop)
    except Exception:  # noqa: BLE001 - OCR 缺失时拒绝放行，不盲点
        return ""
    return "".join(row[3] for row in rows)


def _scrcpy_template_hit(crop, templates, cv2, stats=None):
    """先试原始尺寸；其余尺度用半分辨率淘汰，只对还有希望的尺度做全分辨率确认。"""
    if not templates:
        return False
    prepared = _prepare_templates(templates, cv2)
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    for name, variants in prepared:
        full = next((item[1] for item in variants if item[0] == 1.0), None)
        if full is None:
            continue
        score = _template_score(gray, full, cv2)
        _note_score(stats, score, name, 1.0)
        if score >= SCRCPY_TEMPLATE_THRESHOLD:
            return True
    half_gray = cv2.resize(
        gray,
        (max(1, gray.shape[1] // 2), max(1, gray.shape[0] // 2)),
        interpolation=cv2.INTER_AREA,
    )
    candidates = []
    for name, variants in prepared:
        for scale, full, half in variants:
            if scale == 1.0:
                continue
            score = _template_score(half_gray, half, cv2)
            if score >= TEMPLATE_HALF_REJECT:
                candidates.append((score, name, scale, full))
    candidates.sort(reverse=True)
    for _half_score, name, scale, full in candidates:
        score = _template_score(gray, full, cv2)
        _note_score(stats, score, name, scale)
        if score >= SCRCPY_TEMPLATE_THRESHOLD:
            return True
    return False


def _sku_search_crop(frame, focus_point, screen_size, cv2):
    """裁票档页底部「确定」按钮附近区域，完全不含左侧价格块。"""
    if not focus_point or not screen_size or not all(screen_size):
        return None
    height, width = frame.shape[:2]
    center_x = int(focus_point[0] * width / screen_size[0])
    center_y = int(focus_point[1] * height / screen_size[1])
    half_width = max(60, int(width * SKU_SEARCH_HALF_WIDTH))
    half_height = max(20, int(height * SKU_SEARCH_HALF_HEIGHT))
    left = max(0, center_x - half_width)
    right = min(width, center_x + half_width)
    top = max(0, center_y - half_height)
    bottom = min(height, center_y + half_height)
    if right <= left or bottom <= top:
        return None
    return frame[top:bottom, left:right]


def _watch_fixed_button(
    stream,
    focus_point,
    screen_size,
    timeout: float,
    templates,
    armed=None,
    stop=None,
) -> bool:
    """固定按钮区域是否已出现且可用；超时返回 False。

    armed 未置位时只抽干视频帧、不匹配，避免把上一页的按钮认成这一页。
    stop 置位后立刻返回，方便调用方在点击前收回视频流。
    """
    import cv2

    if not templates:
        return False
    _prepare_templates(templates, cv2)
    deadline = time.monotonic() + max(timeout, 0.0)
    while time.monotonic() < deadline:
        if stop is not None and stop.is_set():
            return False
        frame = stream.read_latest()
        if frame is None:
            time.sleep(0.002)
            continue
        if armed is not None and not armed.is_set():
            continue
        crop = _sku_search_crop(frame, focus_point, screen_size, cv2)
        if crop is None:
            continue
        if _scrcpy_template_hit(crop, templates, cv2) and _button_is_enabled(
            frame, focus_point, screen_size, cv2
        ):
            return True
    return False


def watch_sku_confirm(
    stream,
    focus_point,
    screen_size,
    timeout: float,
    template_dir=None,
    armed=None,
    stop=None,
) -> bool:
    """票档页「确定」按钮是否已出现且可用；模板缺失时立即返回 False。"""
    import cv2

    return _watch_fixed_button(
        stream,
        focus_point,
        screen_size,
        timeout,
        _load_sku_confirm_templates(cv2, template_dir),
        armed=armed,
        stop=stop,
    )


def watch_submit_ready(
    stream,
    focus_point,
    screen_size,
    timeout: float,
    template_dir=None,
    armed=None,
    stop=None,
) -> bool:
    """确认页「立即提交」按钮是否已出现且可用；模板缺失时立即返回 False。"""
    import cv2

    return _watch_fixed_button(
        stream,
        focus_point,
        screen_size,
        timeout,
        _load_submit_templates(cv2, template_dir),
        armed=armed,
        stop=stop,
    )


def preload_button_templates(template_dir=None):
    """开售前把底栏/确定/提交模板解码并缩好，避免第一帧命中时才读盘。"""
    import cv2

    groups = (
        _load_scrcpy_templates(cv2, template_dir),
        _load_scrcpy_negatives(cv2, template_dir),
        _load_sku_confirm_templates(cv2, template_dir),
        _load_submit_templates(cv2, template_dir),
    )
    for templates in groups:
        if templates:
            _prepare_templates(templates, cv2)


def make_scrcpy_watcher(
    device: str,
    focus_point=None,
    screen_size=None,
    template_dir=None,
    keep_alive: bool = False,
    expected_texts=None,
    ocr_reader=None,
):
    """接收 Scrcpy 最新帧；模板命中且按钮文字匹配时放行。

    ``expected_texts`` 非空时，模板命中后必须 OCR 确认按钮文字属于允许列表；
    这是为了区分“立即购票/立即购买”和“立即预订”这类灰度模板无法区分的状态。
    """
    try:
        import cv2
        from scrcpy_stream import ScrcpyError, ScrcpyStream
    except ImportError as exc:
        raise FlipWatchError(f"Scrcpy 运行依赖不可用：{exc}") from exc

    template_root = Path(template_dir) if template_dir else SCRCPY_TEMPLATE_DIR
    preload_button_templates(template_dir)
    templates = _load_scrcpy_templates(cv2, template_dir)
    negatives = _load_scrcpy_negatives(cv2, template_dir)
    if not templates:
        raise FlipWatchError(
            f"未找到可购买按钮模板：{template_root}；请先校准可购买详情页"
        )
    expected = tuple(
        str(item).strip() for item in (expected_texts or ()) if str(item).strip()
    )
    if expected and ocr_reader is None:
        # 开售前预热：首次 OCR 要加载模型，冷启动会直接吃掉放行后的几百毫秒
        threading.Thread(
            target=_warm_up_ocr, name="ocr-warmup", daemon=True
        ).start()

    stream = ScrcpyStream(device)
    try:
        stream.start()
    except (ScrcpyError, OSError) as exc:
        stream.stop()
        raise FlipWatchError(str(exc)) from exc

    def watch(remaining: float, post_sale_timeout: float = 0.0) -> bool:
        started = time.monotonic()
        target_at = started + max(remaining, 0.0)
        deadline = target_at + max(post_sale_timeout, 0.0)
        previous = None
        baseline = None
        last_change_at = None
        dim_warned = False
        negative_warned = False
        text_warned = False
        last_text_check_at = 0.0
        best_after_target = -1.0
        best_after_scale = None
        # 没有按钮坐标时无法确认翻转区域，不启用自动补采放行
        auto_capture = bool(focus_point and screen_size and all(screen_size))
        try:
            while True:
                now = time.monotonic()
                if now >= deadline:
                    if best_after_target >= 0:
                        print(
                            f"底栏模板最高分 {best_after_target:.3f}"
                            f"（阈值 {SCRCPY_TEMPLATE_THRESHOLD}，"
                            f"scale={best_after_scale}），未放行"
                        )
                    return False
                frame = stream.read_latest()
                if frame is None:
                    time.sleep(0.005)
                    continue
                crop = _scrcpy_crop(frame, focus_point, screen_size)
                small = _small_gray(crop, cv2)
                frame_diff = (
                    0.0
                    if previous is None
                    else float(cv2.absdiff(small, previous).mean())
                )
                changed = previous is None or frame_diff >= SCRCPY_DIFF_THRESHOLD
                if baseline is None or (
                    now < target_at and frame_diff <= AUTO_CAPTURE_STABLE_DIFF
                ):
                    # 基线取开售前最后一个稳定画面，避免开售前的页面刷新影响判断
                    baseline = small
                previous = small
                if changed:
                    last_change_at = now
                if changed and negatives and _scrcpy_template_hit(
                    crop, negatives, cv2
                ):
                    if not negative_warned:
                        print(
                            "模板命中，但底栏是“已预约/未开售”，"
                            "继续等待翻转为“立即购买/立即购票”"
                        )
                        negative_warned = True
                    continue
                stats = {}
                hit = changed and _scrcpy_template_hit(
                    crop, templates, cv2, stats=stats
                )
                if changed and now >= target_at and stats.get("score", -1) > best_after_target:
                    best_after_target = stats["score"]
                    best_after_scale = stats.get("scale")
                if hit:
                    if not _button_is_enabled(frame, focus_point, screen_size, cv2):
                        if not dim_warned:
                            print("模板命中，但底栏仍是灰暗色（未开售/已预约），继续等待翻转")
                            dim_warned = True
                        continue
                    if expected:
                        text = _read_button_text(crop, ocr_reader)
                        if not button_text_allowed(text, expected):
                            if not text_warned:
                                print(
                                    f"模板命中，但 OCR 文本「{text or '空'}」不在允许列表 "
                                    f"{list(expected)}，继续等待"
                                )
                                text_warned = True
                            continue
                    if now >= target_at:
                        print(
                            f"底栏模板命中：score={stats.get('score', 0):.3f} "
                            f"scale={stats.get('scale')}，"
                            f"开售后 {(now - target_at) * 1000:.0f} 毫秒"
                        )
                        live_image = _buy_button_crop(
                            frame, focus_point, screen_size, cv2
                        )
                        if auto_capture and live_image is not None:
                            _save_live_template_async(
                                live_image, template_root, cv2
                            )
                    return True
                if (
                    not auto_capture
                    or now < target_at
                    or last_change_at is None
                    or last_change_at < target_at
                ):
                    continue
                if not _button_is_enabled(frame, focus_point, screen_size, cv2):
                    continue
                if expected:
                    if now - last_text_check_at < 0.25:
                        continue
                    last_text_check_at = now
                    text = _read_button_text(crop, ocr_reader)
                    if not button_text_allowed(text, expected):
                        continue
                delta = float(cv2.absdiff(small, baseline).mean())
                if (
                    delta < AUTO_CAPTURE_DIFF_THRESHOLD
                    or frame_diff > AUTO_CAPTURE_STABLE_DIFF
                ):
                    continue
                template_image = _buy_button_crop(
                    frame, focus_point, screen_size, cv2
                )
                if template_image is not None:
                    _save_auto_template_async(template_image, template_root, cv2)
                print(
                    "模板未命中，开售后底栏已稳定翻转："
                    "自动补采当前按钮为模板并立即放行"
                )
                return True
            return False
        except Exception as exc:
            if isinstance(exc, FlipWatchError):
                raise
            raise FlipWatchError(
                f"Scrcpy 视频感知失败（{type(exc).__name__}: {exc}）"
            ) from exc
        finally:
            if not keep_alive:
                stream.stop()

    # 保持视频流存活时，把句柄交给调用方，由抢票流程在提交/超时/异常时统一关闭
    watch.stream = stream
    watch.close = stream.stop
    return "Scrcpy 实时帧+按钮模板+文字校验", watch


def make_flip_watcher(device: str, ocr_tool=None):
    """连接设备端 u2 agent，返回 (名称, watch)。

    watch(remaining_seconds) -> bool：在 remaining 秒内一旦底栏条带
    OCR 命中可购买文案返回 True，超时返回 False。
    截图异常（agent 掉线）抛 FlipWatchError，由调用方计数退回。
    """
    try:
        import uiautomator2 as u2
    except ImportError as exc:
        raise FlipWatchError(f"uiautomator2 未安装：{exc}") from exc
    try:
        d = u2.connect(device)
        d.info  # 探活：agent 不在会在这里抛异常
    except Exception as exc:
        raise FlipWatchError(
            f"无法连接设备端 u2 agent（{type(exc).__name__}: {exc}）；"
            "手机连上后执行 .venv/bin/python -m uiautomator2 init 安装"
        ) from exc

    tool = Path(ocr_tool) if ocr_tool else _DEFAULT_OCR_TOOL
    tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    crop_path = tmp.name
    tmp.close()

    def watch(remaining: float) -> bool:
        deadline = time.monotonic() + remaining
        while True:
            left = deadline - time.monotonic()
            if left <= 0.05:
                return False
            try:
                image = d.screenshot()
            except Exception as exc:
                raise FlipWatchError(
                    f"u2 截图失败（{type(exc).__name__}: {exc}）"
                ) from exc
            strip_top = int(image.height * BOTTOM_STRIP_RATIO)
            image.crop((0, strip_top, image.width, image.height)).save(
                crop_path
            )
            texts = _DaemonOcr.texts(crop_path, tool)
            if any(keyword in text for keyword in FLIP_KEYWORDS
                   for text in texts):
                return True
            gap = min(POLL_GAP, left)
            if gap > 0:
                time.sleep(gap)

    return "u2 截图+底栏 OCR", watch
