# -*- coding: UTF-8 -*-
"""跨进程提交意图日志：阻塞重复提交、人工归档、原子落盘。"""
import json

import pytest

from damai_appium import submit_journal


def test_begin_submit_writes_active_intent(tmp_path):
    intent = submit_journal.begin_submit(
        "device-1", {"keyword": "测试演出", "ticket_count": 2}, tmp_path
    )

    assert intent["state"] == "active"
    assert intent["intent_id"]
    loaded = submit_journal.load_active_intent("device-1", tmp_path)
    assert loaded["intent_id"] == intent["intent_id"]
    assert loaded["target"]["keyword"] == "测试演出"


def test_second_begin_is_blocked_until_acknowledged(tmp_path):
    first = submit_journal.begin_submit("device-1", {}, tmp_path)

    with pytest.raises(submit_journal.SubmitIntentActive):
        submit_journal.begin_submit("device-1", {}, tmp_path)

    submit_journal.acknowledge(
        "device-1", first["intent_id"], "confirmed-no-order", tmp_path
    )
    second = submit_journal.begin_submit("device-1", {}, tmp_path)
    assert second["intent_id"] != first["intent_id"]


def test_acknowledge_requires_matching_intent_id(tmp_path):
    intent = submit_journal.begin_submit("device-1", {}, tmp_path)

    with pytest.raises(submit_journal.SubmitJournalError):
        submit_journal.acknowledge(
            "device-1", "wrong-id", "paid", tmp_path
        )
    assert submit_journal.load_active_intent("device-1", tmp_path)


def test_acknowledge_appends_history_and_clears_active(tmp_path):
    intent = submit_journal.begin_submit("device-1", {}, tmp_path)
    acknowledged = submit_journal.acknowledge(
        "device-1", intent["intent_id"], "paid", tmp_path, note="订单已支付"
    )

    assert acknowledged["state"] == "acknowledged"
    assert submit_journal.load_active_intent("device-1", tmp_path) is None
    history = submit_journal.history_path(tmp_path).read_text(encoding="utf-8")
    record = json.loads(history.strip())
    assert record["resolution"] == "paid"
    assert record["note"] == "订单已支付"


def test_mark_submit_attempted_increments_and_keeps_active(tmp_path):
    intent = submit_journal.begin_submit("device-1", {}, tmp_path)
    updated = submit_journal.mark_submit_attempted(intent, tmp_path)

    assert updated["attempts"] == 1
    assert updated["submit_attempted_at"]
    assert submit_journal.load_active_intent("device-1", tmp_path)["attempts"] == 1


def test_cli_status_returns_nonzero_without_intent(tmp_path, capsys):
    code = submit_journal.main(
        ["--state-dir", str(tmp_path), "status", "--device", "device-1"]
    )

    assert code == 1
    assert "没有未归档的提交意图" in capsys.readouterr().out


def test_cli_acknowledge(tmp_path):
    intent = submit_journal.begin_submit("device-1", {}, tmp_path)

    code = submit_journal.main(
        [
            "--state-dir",
            str(tmp_path),
            "acknowledge",
            "--device",
            "device-1",
            "--intent-id",
            intent["intent_id"],
            "--resolution",
            "cancelled",
        ]
    )

    assert code == 0
    assert submit_journal.load_active_intent("device-1", tmp_path) is None
