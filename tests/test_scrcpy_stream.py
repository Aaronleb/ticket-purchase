import hashlib
import struct
import types

import numpy as np
import pytest

from scrcpy_stream import (
    SERVER_SHA256,
    ScrcpyError,
    ScrcpyStream,
    default_server_path,
)


def test_low_delay_decoder_uses_one_thread():
    pytest.importorskip("av")
    from av.codec.context import CodecContext, Flags

    from scrcpy_stream import configure_low_delay

    codec = CodecContext.create("h264", "r")
    configure_low_delay(codec)

    assert codec.thread_count == 1
    assert int(codec.flags) & int(Flags.low_delay)


def test_bundled_server_matches_official_checksum():
    path = default_server_path()
    assert path.is_file()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == SERVER_SHA256


def test_read_latest_drains_socket_and_returns_newest_frame():
    class FakeFrame:
        def __init__(self, value):
            self.value = value

        def to_ndarray(self, format):
            assert format == "bgr24"
            return np.full((2, 3, 3), self.value, dtype=np.uint8)

    class FakeCodec:
        def parse(self, raw):
            return [raw]

        def decode(self, packet):
            return [FakeFrame(packet[0])]

    class FakeSocket:
        def __init__(self):
            self.chunks = [b"\x01", b"\x02", BlockingIOError()]

        def recv(self, _size):
            item = self.chunks.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    stream = ScrcpyStream("fake")
    stream._alive = True
    stream._codec = FakeCodec()
    stream._video = FakeSocket()

    frame = stream.read_latest()

    assert int(frame[0, 0, 0]) == 2
    assert stream.resolution == (3, 2)


def test_stop_closes_all_resources():
    class Closable:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    stream = ScrcpyStream("fake")
    resources = [Closable(), Closable(), Closable()]
    stream._control, stream._video, stream._server = resources
    stream._alive = True

    stream.stop()

    assert all(resource.closed for resource in resources)
    assert stream._alive is False
    assert stream._control is stream._video is stream._server is None


def test_start_retries_when_connection_drops_before_handshake(monkeypatch):
    calls = []

    class FlakyStream(ScrcpyStream):
        def _open_device(self, adb):
            return object()

        def _kill_device_server(self):
            pass

        def _start_once(self, network, codec_context):
            calls.append(1)
            if len(calls) < 3:
                raise ScrcpyError("Scrcpy 连接已断开")
            self._alive = True

    monkeypatch.setattr("scrcpy_stream.time.sleep", lambda *_: None)

    stream = FlakyStream("fake")
    stream.start()

    assert len(calls) == 3
    assert stream._alive is True


def test_start_reports_server_output_after_last_attempt(monkeypatch):
    class BrokenStream(ScrcpyStream):
        def _open_device(self, adb):
            return object()

        def _kill_device_server(self):
            pass

        def _start_once(self, network, codec_context):
            raise ScrcpyError("Scrcpy 连接已断开")

        def _server_output(self, timeout=0.2):
            return "[server] ERROR: Aborted"

    monkeypatch.setattr("scrcpy_stream.time.sleep", lambda *_: None)

    stream = BrokenStream("fake")
    with pytest.raises(ScrcpyError) as excinfo:
        stream.start()

    message = str(excinfo.value)
    assert "已重试 2 次" in message
    assert "Aborted" in message


def test_handshake_consumes_codec_meta_and_reads_resolution():
    name = b"24090RA29C".ljust(64, b"\x00")
    meta = struct.pack(">III", 0x68323634, 720, 1600)

    class FakeSocket:
        def __init__(self, data):
            self.data = data

        def recv(self, size):
            chunk, self.data = self.data[:size], self.data[size:]
            return chunk

    class FakeDevice:
        def create_connection(self, network, address):
            return object()

    network = types.SimpleNamespace(LOCAL_ABSTRACT="localabstract")
    stream = ScrcpyStream("fake")
    stream._device = FakeDevice()
    stream._video = FakeSocket(b"\x00" + name + meta)

    stream._read_handshake(network)

    assert stream.device_name == "24090RA29C"
    assert stream.resolution == (720, 1600)
    assert stream._video.data == b""
