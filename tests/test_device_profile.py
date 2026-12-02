# -*- coding: UTF-8 -*-
"""设备画像与坐标越界校验。"""
from damai_appium.device_profile import (
    DeviceProfile,
    parse_point,
    validate_points,
)


def profile(width=1220, height=2712):
    return DeviceProfile(
        serial="device-1",
        model="Test Phone",
        android="16",
        width=width,
        height=height,
        damai_version="9.0.0",
    )


def test_parse_point_accepts_comma_and_x():
    assert parse_point("765,2556") == (765, 2556)
    assert parse_point("765x2556") == (765, 2556)
    assert parse_point("") is None
    assert parse_point("abc") is None


def test_valid_points_pass():
    errors = validate_points(
        profile(),
        {
            "buy_point": "765,2556",
            "confirm_point": "950,2562",
            "submit_point": "941,2563",
            "empty": "",
        },
    )

    assert errors == []


def test_out_of_bounds_point_is_rejected():
    errors = validate_points(
        profile(),
        {"submit_point": "941,9999"},
    )

    assert len(errors) == 1
    assert "submit_point" in errors[0]
    assert "1220x2712" in errors[0]


def test_bad_point_format_is_rejected():
    errors = validate_points(profile(), {"buy_point": "not-a-point"})

    assert len(errors) == 1
    assert "格式" in errors[0]


def test_unknown_screen_skips_validation():
    errors = validate_points(
        DeviceProfile(serial="device-1"),
        {"buy_point": "9999,9999"},
    )

    assert errors == []
