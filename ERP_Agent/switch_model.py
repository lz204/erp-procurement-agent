"""模型切换工具（替代被 cmd 转义破坏的 .bat）

用法：
    python switch_model.py prod    切回 qwen-plus / qwen-turbo
    python switch_model.py flash   切到 qwen-flash-character（评测省钱）
    python switch_model.py status  查看当前配置
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ENV = Path(__file__).parent / ".env"

PROD = {
    "LLM_MODEL": "qwen-plus",
}
FLASH = {
    "LLM_MODEL": "qwen-flash-character-2026-02-26",
}

ROLES = ("EXECUTOR", "REVIEWER", "PLANNER", "EXTRACTOR", "SUMMARIZER")


def _set_env(key: str, value: str, text: str) -> str:
    """设置或追加一个环境变量（已存在则替换）。"""
    pattern = rf"^{re.escape(key)}=.*$"
    if re.search(pattern, text, flags=re.M):
        return re.sub(pattern, f"{key}={value}", text, flags=re.M)
    return text.rstrip() + f"\n{key}={value}\n"


def _drop_routes(text: str) -> str:
    """移除所有 LLM_ROUTE_* 覆盖行及其说明注释。"""
    text = re.sub(r"^LLM_ROUTE_\w+=.*\n?", "", text, flags=re.M)
    text = re.sub(r"^# 评测用.*\n?", "", text, flags=re.M)
    return text


def switch(mode: str) -> None:
    text = ENV.read_text(encoding="utf-8")

    if mode == "prod":
        # 移除所有路由覆盖，回到默认路由表（plus / turbo）
        text = _drop_routes(text)
        text = _set_env("LLM_MODEL", PROD["LLM_MODEL"], text)
        print("[切换] 生产模式 -> qwen-plus（默认路由表）")

    elif mode == "flash":
        text = _drop_routes(text)
        text = _set_env("LLM_MODEL", FLASH["LLM_MODEL"], text)
        text = text.rstrip() + "\n\n# 评测用（flash 更便宜，支持 function calling）\n"
        for role in ROLES:
            text += f"LLM_ROUTE_{role}={FLASH['LLM_MODEL']}\n"
        print(f"[切换] 评测模式 -> {FLASH['LLM_MODEL']}")

    else:
        print(f"未知模式: {mode}")
        sys.exit(1)

    ENV.write_text(text, encoding="utf-8")


def status() -> None:
    text = ENV.read_text(encoding="utf-8")
    print("\n=== .env 中的模型配置 ===")
    for line in text.splitlines():
        if line.startswith(("LLM_MODEL=", "LLM_ROUTE_")):
            print(f"  {line}")

    sys.path.insert(0, str(Path(__file__).parent))
    from dotenv import load_dotenv
    load_dotenv(override=True)
    from src.agent.llm_routes import describe_routes
    print()
    print(describe_routes())


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else "status"
    if arg in ("prod", "flash"):
        switch(arg)
        status()
    else:
        status()
