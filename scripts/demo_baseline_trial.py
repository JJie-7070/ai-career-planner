# -*- coding: utf-8 -*-
"""基线试用演示：用通用大模型直接做职业规划（现成方案试用记录）。

定位：一次性答辩素材（PPT 第 3 页"现成方案痛点"与第 7 页"对比评测基线"），
不属于正式开发范围。与 demo_min_verify.py 的结构化输出形成对比。
"""

import json
import os
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "outputs" / "min_verify"
API_URL = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-flash"

PROMPT = (
    "我是一名计算机专业的大三学生，学过一些Java和数据库，做过课程设计，"
    "但不知道毕业后该做什么方向的工作。请给我做一份职业规划。"
)


def main() -> None:
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    if not api_key:
        raise SystemExit("未设置 DEEPSEEK_API_KEY 环境变量")
    print("[1] 以通用问答方式向 DeepSeek 请求职业规划（模拟学生直接使用现成 AI 工具）...")
    resp = requests.post(
        API_URL,
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": MODEL,
            "messages": [{"role": "user", "content": PROMPT}],
            "temperature": 0.7,
        },
        timeout=120,
    )
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_file = OUT_DIR / "baseline_trial.json"
    out_file.write_text(
        json.dumps({"试用对象": "通用大模型直接问答（DeepSeek chat，未接岗位数据）",
                    "提问": PROMPT, "回答": content}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[2] 回答已保存到 {out_file.relative_to(ROOT)}\n")
    print(content)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
