# -*- coding: utf-8 -*-
"""简历 PDF 导出：LibreOffice headless 转换（复用现有 docx 模板，保持版式一致）。

- 仅接受系统生成的 docx，不接收任意上传文档；
- 每次转换使用独立临时用户配置目录，避免并发配置锁冲突；
- 进程级互斥，避免多个后台任务同时拉起 LibreOffice 占满资源；
- 超时或环境缺少 LibreOffice 时抛出 PdfConvertError，由调用方决定回退。
"""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from server.app.core.config import get_env

# 单机/课程设计规模：串行转换即可，避免多进程同时启动 LibreOffice 造成内存峰值
_CONVERT_LOCK = threading.Lock()
DEFAULT_TIMEOUT_S = 30


class PdfConvertError(RuntimeError):
    """PDF 转换失败（可预期错误：环境缺失、超时、转换异常）。"""


def _default_soffice_candidates() -> list[Path]:
    """常见默认安装路径（安装后未刷新 PATH 或进程未重启时仍能定位）。"""
    if os.name == "nt":
        paths: list[Path] = []
        for env_key in ("PROGRAMFILES", "PROGRAMFILES(X86)"):
            base = os.environ.get(env_key)
            if base:
                paths.append(Path(base) / "LibreOffice" / "program" / "soffice.exe")
        local = os.environ.get("LOCALAPPDATA")
        if local:
            paths.append(Path(local) / "Programs" / "LibreOffice" / "program" / "soffice.exe")
        return paths
    if sys.platform == "darwin":
        return [Path("/Applications/LibreOffice.app/Contents/MacOS/soffice")]
    return [Path("/usr/bin/soffice"), Path("/usr/bin/libreoffice"), Path("/snap/bin/libreoffice")]


def find_soffice() -> str | None:
    """定位 LibreOffice 可执行文件：SOFFICE_BIN 优先，其次 PATH 与常见默认安装路径。"""
    configured = get_env("SOFFICE_BIN", "soffice")
    if configured:
        candidate = Path(configured)
        if candidate.exists():
            return str(candidate)
        found = shutil.which(configured)
        if found:
            return found
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    for candidate in _default_soffice_candidates():
        if candidate.exists():
            return str(candidate)
    return None


def convert_docx_to_pdf(
    docx_path: Path | str,
    pdf_path: Path | str,
    *,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> Path:
    """把 docx 转为 PDF 并写到目标路径；失败抛 PdfConvertError。"""
    src = Path(docx_path)
    dst = Path(pdf_path)
    if not src.exists():
        raise PdfConvertError("待转换的 docx 文件不存在")
    binary = find_soffice()
    if not binary:
        raise PdfConvertError("当前环境未安装 LibreOffice，无法导出 PDF")
    dst.parent.mkdir(parents=True, exist_ok=True)

    with _CONVERT_LOCK:
        with tempfile.TemporaryDirectory(prefix="resume_pdf_") as tmp:
            tmp_path = Path(tmp)
            profile_dir = tmp_path / "profile"
            out_dir = tmp_path / "out"
            profile_dir.mkdir(parents=True, exist_ok=True)
            out_dir.mkdir(parents=True, exist_ok=True)
            cmd = [
                binary,
                "--headless",
                "--norestore",
                "--invisible",
                f"-env:UserInstallation={profile_dir.resolve().as_uri()}",
                "--convert-to",
                "pdf",
                "--outdir",
                str(out_dir),
                str(src.resolve()),
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                )
            except subprocess.TimeoutExpired as exc:
                raise PdfConvertError(f"PDF 转换超时（>{timeout_s}s）") from exc
            except OSError as exc:
                raise PdfConvertError(f"无法启动 LibreOffice：{exc}") from exc

            produced = out_dir / f"{src.stem}.pdf"
            if proc.returncode != 0 or not produced.exists() or produced.stat().st_size == 0:
                detail = (proc.stderr or proc.stdout or "").strip().replace("\n", " ")[:160]
                raise PdfConvertError("PDF 转换失败" + (f"：{detail}" if detail else ""))
            with produced.open("rb") as fh:
                magic = fh.read(5)
            if magic != b"%PDF-":
                raise PdfConvertError("PDF 转换结果异常")
            shutil.move(str(produced), str(dst))
    return dst
