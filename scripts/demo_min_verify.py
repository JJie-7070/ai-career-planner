# -*- coding: utf-8 -*-
"""最小验证演示：从 JD 采样数据取一条真实岗位，调用 DeepSeek 生成结构化岗位画像。

定位：一次性功能演示（用于开题答辩"最小技术验证"页素材），不属于正式开发范围。
输出：终端打印 + outputs/min_verify/job_portrait_demo.json
"""

import json
import os
import sys
from pathlib import Path

import pandas as pd
import requests
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
DATA_FILE = ROOT / "data" / "raw" / "基于AI的大学生职业规划智能体-JD采样数据.xls"
OUT_DIR = ROOT / "outputs" / "min_verify"
API_URL = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-flash"


class JobPortrait(BaseModel):
    """岗位画像结构（与正式开发的 7 维度一致）。"""

    岗位名称: str
    专业技能: list[str] = Field(description="岗位要求的核心专业技能，每项含技能名与要求说明")
    证书要求: list[str]
    创新能力: str
    学习能力: str
    抗压能力: str
    沟通能力: str
    实习能力: str
    画像依据: list[str] = Field(description="每条画像结论对应的岗位描述原文摘录，保证可解释")


def load_jd() -> dict:
    df = pd.read_excel(DATA_FILE)
    row = df[df["岗位名称"] == "前端开发"].iloc[0]
    return {
        "岗位名称": str(row["岗位名称"]),
        "工作地址": str(row["地址"]),
        "薪资范围": str(row["薪资范围"]),
        "所属行业": str(row["所属行业"]),
        "公司规模": str(row["公司规模"]),
        "岗位描述": str(row["岗位详情"]),
    }


def generate_portrait(jd: dict) -> JobPortrait:
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    if not api_key:
        raise SystemExit("未设置 DEEPSEEK_API_KEY 环境变量")

    prompt = (
        "你是岗位分析专家。请根据以下岗位 JD，生成结构化岗位画像，"
        "必须严格输出 JSON，字段为：岗位名称(字符串)、专业技能(字符串数组，每项格式为"
        "'技能名：要求说明')、证书要求(字符串数组)、创新能力(字符串)、学习能力(字符串)、"
        "抗压能力(字符串)、沟通能力(字符串)、实习能力(字符串)、画像依据(字符串数组，"
        "从岗位描述原文摘录关键句)。不要输出 JSON 以外的任何内容。\n\n"
        f"岗位名称：{jd['岗位名称']}\n"
        f"工作地址：{jd['工作地址']}\n"
        f"薪资范围：{jd['薪资范围']}\n"
        f"所属行业：{jd['所属行业']}\n"
        f"公司规模：{jd['公司规模']}\n"
        f"岗位描述：{jd['岗位描述']}"
    )

    resp = requests.post(
        API_URL,
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
        },
        timeout=120,
    )
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"]
    return JobPortrait.model_validate_json(content)


def main() -> None:
    jd = load_jd()
    print(f"[1] 已读取 JD：{jd['岗位名称']} @ {jd['工作地址']}（{jd['薪资范围']}）")
    print("[2] 调用 DeepSeek 生成结构化岗位画像 ...")
    portrait = generate_portrait(jd)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_file = OUT_DIR / "job_portrait_demo.json"
    out_file.write_text(
        json.dumps({"输入JD": jd, "岗位画像": portrait.model_dump()}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[3] 画像已生成并保存到 {out_file.relative_to(ROOT)}\n")
    print(json.dumps(portrait.model_dump(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
