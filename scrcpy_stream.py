from __future__ import annotations

import socket
import struct
import sys
import time
from pathlib import Path

SCRCPY_VERSION = "3.3.2"
SERVER_SHA256 = "2ee5ca0863ef440f5b7c75856bb475c5283d0a8359cb370b1c161314fd29dfd9"
REMOTE_SERVER = "/data/local/tmp/damai-scrcpy-server-v3.3.2.jar"
SERVER_CLASS = "com.genymobile.scrcpy.Server"


class ScrcpyError(RuntimeError):
    pass


def configure_low_delay(codec) -> None:
    """单线程低延迟解码，避免为了重排序多攒一帧（大约一个帧间隔）。"""
    from av.codec.context import Flags

    codec.thread_count = 1
    codec.flags |= Flags.low_delay


def default_server_path() -> Path:
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        candidate = Path(bundle) / "resources" / f"scrcpy-server-v{SCRCPY_VERSION}"
        if candidate.is_file():
            return candidate
    return Path(__file__).resolve().parent / "resources" / f"scrcpy-server-v{SCRCPY_VERSION}"


class ScrcpyStream:
    # 上一次 server 退出后 abstract socket 可能短暂残留：新 server 绑定失败时
    # 客户端会连上正在关闭的旧 socket，表现为“连接已断开”。重试可稳定恢复。
    START_ATTEMPTS = 3
    START_RETRY_DELAY = 0.15

    def __init__(
        self,
        serial: str,
        *,
        server_path: Path | None = None,
        # 保持原生分辨率和码率以稳定模板匹配；30fps 把开售瞬间的帧间隔从
        # 66ms 压到 33ms，代价是编码/解码 CPU 翻倍
        max_size: int = 1600,
        max_fps: int = 30,
        bitrate: int = 8_000_000,
        startup_timeout: float = 5.0,
    ):
        self.serial = serial
        self.server_path = server_path or default_server_path()
        self.max_size = max_size
        self.max_fps = max_fps
        self.bitrate = bitrate
        self.startup_timeout = startup_timeout
        self.resolution = None
        self.device_name = ""
        self._device = None
        self._server = None
        self._video = None
        self._control = None
        self._codec = None
        self._alive = False

    def start(self) -> None:
        if self._alive:
            return
        if not self.server_path.is_file():
            raise ScrcpyError(f"未找到 Scrcpy server：{self.server_path}")
        try:
            from adbutils import Network, adb
            from av.codec import CodecContext
        except ImportError as exc:
            raise ScrcpyError(f"Scrcpy 运行依赖缺失：{exc}") from exc

        try:
            self._device = self._open_device(adb)
        except Exception as exc:
            raise ScrcpyError(
                f"Scrcpy 设备不可用：{type(exc).__name__}: {exc}"
            ) from exc
        last_error = None
        last_output = ""
        for attempt in range(1, self.START_ATTEMPTS + 1):
            try:
                self._start_once(Network, CodecContext)
                return
            except ScrcpyError as exc:
                last_error = exc
                # 只在最后一次读取 server 输出，避免拖慢重试
                if attempt >= self.START_ATTEMPTS:
                    last_output = self._server_output()
                self._reset_transport()
                if attempt >= self.START_ATTEMPTS:
                    break
                # 旧 server 可能还占着 abstract socket，重试前清掉它
                self._kill_device_server()
                time.sleep(self.START_RETRY_DELAY)
        detail = f"；server 输出：{last_output}" if last_output else ""
        raise ScrcpyError(
            f"{last_error}（已重试 {self.START_ATTEMPTS - 1} 次）{detail}"
        ) from last_error

    def _open_device(self, adb):
        return adb.device(serial=self.serial)

    def _start_once(self, network, codec_context) -> None:
        # 每次启动前清掉残留进程，避免新旧 server 抢同一个 abstract socket
        self._kill_device_server()
        try:
            configure_low_delay(self._codec)
        except Exception:
            # 解码参数失败时仍用默认解码器，不能因此放弃整路视频
            pass
        try:
            self._device.sync.push(str(self.server_path), REMOTE_SERVER)
            self._codec = codec_context.create("h264", "r")
            self._server = self._device.shell(
                [
                    f"CLASSPATH={REMOTE_SERVER}",
                    "app_process",
                    "/",
                    SERVER_CLASS,
                    SCRCPY_VERSION,
                    "log_level=warn",
                    f"max_size={self.max_size}",
                    f"max_fps={self.max_fps}",
                    f"video_bit_rate={self.bitrate}",
                    "tunnel_forward=true",
                    "send_device_meta=true",
                    "send_codec_meta=true",
                    "send_frame_meta=false",
                    "control=true",
                    "audio=false",
                    "show_touches=false",
                    "stay_awake=true",
                    "power_off_on_close=false",
                    "clipboard_autosync=false",
                ],
                stream=True,
            )
            self._video = self._connect_video(network)
            self._video.settimeout(self.startup_timeout)
            self._read_handshake(network)
            self._video.setblocking(False)
            self._alive = True
        except ScrcpyError:
            raise
        except Exception as exc:
            raise ScrcpyError(f"Scrcpy 启动失败：{type(exc).__name__}: {exc}") from exc

    def _connect_video(self, network):
        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            try:
                return self._device.create_connection(network.LOCAL_ABSTRACT, "scrcpy")
            except Exception:
                time.sleep(0.05)
        raise ScrcpyError("Scrcpy server 启动超时")

    def _read_handshake(self, network) -> None:
        if self._recv_exact(1) != b"\x00":
            raise ScrcpyError("Scrcpy 握手失败")
        self._control = self._device.create_connection(network.LOCAL_ABSTRACT, "scrcpy")
        raw_name = self._recv_exact(64)
        self.device_name = raw_name.decode("utf-8", errors="replace").rstrip("\x00")
        # Scrcpy（2.x / 3.x 协议一致）：设备名之后是 12 字节 codec meta
        # （codec id + 宽 + 高）。只读 4 字节会把宽高当垃圾值，
        # 并把剩余 8 字节喂给 H.264 解析器。
        _codec_id, width, height = struct.unpack(">III", self._recv_exact(12))
        if width and height:
            self.resolution = (width, height)

    def _kill_device_server(self) -> None:
        if self._device is None:
            return
        try:
            # 按类名匹配，兼容版本升级后残留的旧 server
            self._device.shell(
                f"pkill -f {SERVER_CLASS} >/dev/null 2>&1 || true",
                timeout=2,
            )
        except Exception:
            pass

    def _server_output(self, timeout: float = 0.2) -> str:
        server = self._server
        if server is None:
            return ""
        try:
            server.conn.settimeout(timeout)
        except Exception:
            return ""
        chunks = []
        try:
            while True:
                chunk = server.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
        except Exception:
            pass
        return b"".join(chunks).decode("utf-8", errors="replace").strip()

    def _reset_transport(self) -> None:
        self._alive = False
        self._codec = None
        for resource in (self._control, self._video, self._server):
            if resource is None:
                continue
            try:
                resource.close()
            except Exception:
                pass
        self._control = None
        self._video = None
        self._server = None

    def _recv_exact(self, size: int) -> bytes:
        chunks = []
        left = size
        deadline = time.monotonic() + self.startup_timeout
        while left:
            if time.monotonic() >= deadline:
                raise ScrcpyError("Scrcpy 握手读取超时")
            try:
                chunk = self._video.recv(left)
            except (BlockingIOError, socket.timeout):
                time.sleep(0.01)
                continue
            if not chunk:
                raise ScrcpyError("Scrcpy 连接已断开")
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks)

    def read_latest(self):
        if not self._alive:
            return None
        from av.error import InvalidDataError

        latest = None
        while True:
            try:
                raw = self._video.recv(0x40000)
            except (BlockingIOError, socket.timeout):
                break
            except InvalidDataError:
                continue
            if not raw:
                self.stop()
                raise ScrcpyError("Scrcpy 视频流已断开")
            try:
                packets = self._codec.parse(raw)
                for packet in packets:
                    # 一个包里可能有多帧；只把最后一帧转成图像，丢掉已经过期的帧
                    pending = None
                    for frame in self._codec.decode(packet):
                        pending = frame
                    if pending is not None:
                        latest = pending.to_ndarray(format="bgr24")
            except InvalidDataError:
                continue
        if latest is not None:
            self.resolution = (latest.shape[1], latest.shape[0])
        return latest

    def stop(self) -> None:
        self._reset_transport()
