# -*- coding: UTF-8 -*-
"""安卓原生预约快路配置。"""
import json
import os


DEFAULT_BUTTON_TEXTS = ("立即购票", "立即购买")


class Config:
    def __init__(
        self,
        server_url,
        if_commit_order,
        device_name="emulator-5554",
        platform_version="16",
        ticket_count=1,
        sell_start_time="",
        price="",
        auto_select=True,
        users=None,
        keyword="",
        fast_mode=True,
        confirm_point="",
        submit_point="",
        buy_point="",
        flip_template_dir="",
        button_texts=None,
        verify_confirm=False,
        dry_run=False,
        run_now=False,
    ):
        self.server_url = server_url
        # 立即演练跳过倒计时，但仍然是演练，必须强制不提交
        self.run_now = bool(run_now)
        self.dry_run = bool(dry_run) or self.run_now
        self.if_commit_order = bool(if_commit_order) and not self.dry_run
        self.device_name = device_name
        self.platform_version = platform_version
        self.ticket_count = ticket_count
        self.sell_start_time = sell_start_time
        self.price = price
        # 进页面只管提交：False 时不选票档、不勾观演人，直接点“确定/立即提交”
        self.auto_select = auto_select
        # 观演人姓名：自动勾选时按它匹配
        self.users = [u for u in (users or []) if isinstance(u, str) and u.strip()]
        self.keyword = (keyword or "").strip()
        self.fast_mode = fast_mode
        self.confirm_point = (confirm_point or "").strip()
        self.submit_point = (submit_point or "").strip()
        self.buy_point = (buy_point or "").strip()
        self.flip_template_dir = (flip_template_dir or "").strip()
        # 模板命中后还要 OCR 确认是这些文案；空列表表示关闭文字校验
        self.button_texts = tuple(
            text.strip()
            for text in (button_texts if button_texts is not None else DEFAULT_BUTTON_TEXTS)
            if isinstance(text, str) and text.strip()
        )
        # 极速模式是否在提交前 dump 确认页校验金额/人数；会增加 0.5~3 秒
        self.verify_confirm = bool(verify_confirm)

    @staticmethod
    def load_config():
        from pathlib import Path

        config_path = Path("config.jsonc")
        if not config_path.exists():
            config_path = Path("config.example.jsonc")
        if not config_path.exists():
            raise FileNotFoundError(
                "未找到 config.jsonc；请先从 config.example.jsonc 复制一份："
                "cp damai_appium/config.example.jsonc damai_appium/config.jsonc"
            )
        with config_path.open("r", encoding="utf-8") as config_file:
            config = json.load(config_file)
        return Config(
            config["server_url"],
            config["if_commit_order"],
            config.get("device_name", "emulator-5554"),
            config.get("platform_version", "16"),
            config.get("ticket_count", 1),
            config.get("sell_start_time", ""),
            config.get("price", ""),
            config.get("auto_select", True),
            config.get("users") or [],
            config.get("keyword", ""),
            config.get("fast_mode", True),
            config.get("confirm_point", ""),
            config.get("submit_point", ""),
            config.get("buy_point", ""),
            config.get("flip_template_dir", ""),
            config.get("button_texts"),
            config.get("verify_confirm", False),
            dry_run=(
                os.environ.get("DAMAI_DRY_RUN") == "1"
                or bool(config.get("dry_run"))
            ),
            run_now=(
                os.environ.get("DAMAI_RUN_NOW") == "1"
                or bool(config.get("run_now"))
            ),
        )
