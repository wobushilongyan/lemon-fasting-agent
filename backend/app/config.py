"""全局配置：统一从环境变量读取，避免密钥硬编码。"""
from __future__ import annotations

import os
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- 文本大模型：DeepSeek（OpenAI 兼容协议）---
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    # 常规档案走 deepseek-chat，复杂档案（多禁忌/夜班）升级 deepseek-reasoner
    llm_model: str = "deepseek-chat"
    llm_strong_model: str = "deepseek-reasoner"
    llm_timeout: float = 90.0
    # api = 真实调用；stub = 离线确定性桩（仅用于无网络/单元测试）
    llm_mode: str = "auto"

    # --- 生成链路参数（可用率治理）---
    max_retry: int = 2              # 校验失败回环次数上限，超过降级营养师模板
    plan_days: int = 7
    meals_per_day: int = 3

    # --- 存储：MySQL 8.0（数据独立服务） ---
    mysql_host: str = "127.0.0.1"
    mysql_port: int = 3306
    mysql_user: str = "root"
    mysql_password: str = ""
    mysql_db: str = "lemon_fasting"

    @property
    def resolved_mode(self) -> str:
        if self.llm_mode != "auto":
            return self.llm_mode
        return "api" if self.deepseek_api_key else "stub"


@lru_cache
def get_settings() -> Settings:
    # 兼容只设置了环境变量、没有 .env 的情况
    if not os.environ.get("DEEPSEEK_API_KEY"):
        key = os.environ.get("DEEPSEEK_API_KEY", "")
        if key:
            os.environ["DEEPSEEK_API_KEY"] = key
    return Settings()
