"""集中读取邮件业务配置，供提示词与草稿生成共用。"""

from __future__ import annotations

import os


def promotion_contact_settings() -> dict[str, str]:
    """读取推广邮件联系方式；未配置时提供仅供测试的演示值。"""
    return {
        "phone": os.getenv("SUPPLY_CONTACT_PHONE", "123-456").strip(),
        "website": os.getenv(
            "SUPPLY_OFFICIAL_WEBSITE", "https://supply-agent.example.com"
        ).strip(),
    }
