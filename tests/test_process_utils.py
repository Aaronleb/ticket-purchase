import subprocess
from unittest.mock import MagicMock, patch

import process_utils


def test_background_popen_kwargs_uses_posix_process_group():
    with patch("process_utils.os.name", "posix"):
        assert process_utils.background_popen_kwargs() == {"start_new_session": True}


def test_no_window_kwargs_is_empty_off_windows():
    with patch("process_utils.os.name", "posix"):
        assert process_utils.no_window_kwargs() == {}


def test_no_window_kwargs_hides_windows_console():
    with patch("process_utils.os.name", "nt"):
        options = process_utils.no_window_kwargs()
    assert options["creationflags"] & getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    if hasattr(subprocess, "STARTUPINFO"):
        assert options["startupinfo"].wShowWindow == subprocess.SW_HIDE


def test_background_popen_kwargs_hides_windows_console():
    with patch("process_utils.os.name", "nt"):
        options = process_utils.background_popen_kwargs()
    assert "start_new_session" not in options
    assert options["creationflags"] & getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    assert options["creationflags"] & getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def test_terminate_process_tree_uses_windows_taskkill():
    proc = MagicMock()
    proc.pid = 123
    proc.poll.return_value = None
    with (
        patch("process_utils.os.name", "nt"),
        patch("process_utils.subprocess.run") as run,
    ):
        process_utils.terminate_process_tree(proc)
    assert run.call_args.args[0][:2] == ["taskkill", "/PID"]
    assert run.call_args.args[0][2:] == ["123", "/T", "/F"]
    proc.wait.assert_called_once_with(timeout=4)


def test_terminate_process_tree_uses_posix_process_group():
    proc = MagicMock()
    proc.pid = 123
    proc.poll.return_value = None
    with (
        patch("process_utils.os.name", "posix"),
        patch("process_utils.os.getpgid", return_value=123, create=True),
        patch("process_utils.os.killpg", create=True) as killpg,
    ):
        process_utils.terminate_process_tree(proc)
    killpg.assert_called_once_with(123, process_utils.signal.SIGTERM)
    proc.wait.assert_called_once_with(timeout=4)


def test_unblock_downloaded_binaries_skips_non_windows(tmp_path):
    with patch("process_utils.os.name", "posix"):
        assert process_utils.unblock_downloaded_binaries([tmp_path]) == 0


def test_unblock_downloaded_binaries_clears_dll_zone_identifier(tmp_path):
    dll = tmp_path / "Python.Runtime.dll"
    dll.write_bytes(b"MZ")
    (tmp_path / "readme.txt").write_text("skip", encoding="utf-8")
    removed = []

    def fake_remove(path):
        removed.append(path)

    with (
        patch("process_utils.os.name", "nt"),
        patch("process_utils.os.remove", side_effect=fake_remove),
    ):
        assert process_utils.unblock_downloaded_binaries([tmp_path]) == 1
    assert removed == [str(dll) + ":Zone.Identifier"]
