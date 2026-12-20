# -*- coding: utf-8 -*-
"""提交前轻量密钥扫描：只扫描工作区受版本控制的文本文件，不打印命中值。

用法：python scripts/scan_secrets.py
发现疑似凭据时以非零退出码返回，并输出文件:行号与类型（命中内容已打码）。
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 512 * 1024
SKIP_SUFFIXES = {
    ".db", ".sqlite", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf",
    ".docx", ".xlsx", ".pptx", ".zip", ".gz", ".7z", ".mp3", ".wav", ".mp4", ".woff", ".woff2",
}
ALLOW_NAMES = {".env.example"}
# 允许的占位值（测试与模板）
PLACEHOLDERS = {"test-key", "test_key", "dummy", "placeholder", "changeme", "your-key", "xxx"}

PATTERNS = [
    ("openai/deepseek style key", re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b")),
    ("authorization bearer", re.compile(r"Bearer\s+[A-Za-z0-9._\-]{20,}")),
    (
        "assigned secret literal",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret[_-]?key|access[_-]?key|auth[_-]?token|app[_-]?secret|password)"
            r"\s*[=:]\s*['\"]?([A-Za-z0-9_\-./+]{16,})['\"]?"
        ),
    ),
]


def _tracked_files() -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=str(ROOT),
            capture_output=True,
            check=True,
        ).stdout.decode("utf-8", errors="ignore")
        files = [ROOT / p for p in out.split("\0") if p]
        if files:
            return files
    except Exception:  # noqa: BLE001 非 Git 目录时退化为目录扫描
        pass
    files = []
    for path in ROOT.rglob("*"):
        if any(part in {".git", "node_modules", "dist", "__pycache__", "data", "outputs", "models", ".venv"} for part in path.parts):
            continue
        if path.is_file():
            files.append(path)
    return files


def scan() -> list[tuple[str, int, str]]:
    hits: list[tuple[str, int, str]] = []
    for path in _tracked_files():
        if not path.is_file() or path.suffix.lower() in SKIP_SUFFIXES:
            continue
        rel = path.relative_to(ROOT).as_posix()
        if rel == ".env.example" or path.name in ALLOW_NAMES:
            continue
        if rel.startswith((".git/", "web/dist/", "web/node_modules/")):
            continue
        try:
            if path.stat().st_size > MAX_BYTES:
                continue
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for idx, line in enumerate(text.splitlines(), start=1):
            for label, pattern in PATTERNS:
                for m in pattern.finditer(line):
                    value = (m.group(1) if m.lastindex else m.group(0)) or ""
                    if value.strip().lower() in PLACEHOLDERS or "***" in value:
                        continue
                    if "os.environ" in line or "getenv" in line:
                        continue
                    # 属性访问（如 authForm.password）不是凭据字面量
                    if re.fullmatch(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+", value):
                        continue
                    hits.append((rel, idx, label))
    return hits


def main() -> int:
    hits = scan()
    if not hits:
        print("[scan] 未发现疑似密钥（仅扫描受版本控制的文本文件）")
        return 0
    for rel, line, label in hits:
        print(f"[scan] {rel}:{line} 疑似凭据类型：{label}")
    print(f"[scan] 共 {len(hits)} 处疑似命中，请人工确认并移除真实密钥")
    return 1


if __name__ == "__main__":
    sys.exit(main())
