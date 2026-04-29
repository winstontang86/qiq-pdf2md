"""S2: CLI quality-check 与 inspect 子命令冒烟测试。"""
from __future__ import annotations

import subprocess
import sys

import pytest

from pdf2md import pdf_to_markdown


def _cli(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pdf2md.adapters.entry", *argv],
        capture_output=True,
        text=True,
    )


def _run_main(argv: list[str]) -> int:
    # 直接调用 main() 比拉子进程更快
    from pdf2md.adapters.entry import main

    return main(argv)


def test_cli_inspect_reports_page(native_single_column_pdf, capsys):
    rc = _run_main(["inspect", str(native_single_column_pdf), "--page", "1"])
    assert rc == 0
    out = capsys.readouterr().out
    assert '"page": 1' in out
    assert '"text_blocks_count"' in out


def test_cli_inspect_rejects_out_of_range(native_single_column_pdf, capsys):
    rc = _run_main(["inspect", str(native_single_column_pdf), "--page", "999"])
    assert rc == 1


def test_cli_quality_check_on_generated_md(native_single_column_pdf, tmp_path, capsys):
    # 先生成 md
    result = pdf_to_markdown(
        str(native_single_column_pdf),
        {"output_dir": str(tmp_path), "log_level": "warn"},
    )
    assert result.status == "ok"
    rc = _run_main(
        [
            "quality-check",
            str(native_single_column_pdf),
            result.output_md_path,
            "--assets",
            result.assets_dir,
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert '"passed": true' in out
    assert '"missing_assets": []' in out


def test_cli_quality_check_detects_missing_asset(tmp_path, capsys):
    md = tmp_path / "bad.md"
    md.write_text("![x](missing.png)\n", encoding="utf-8")
    rc = _run_main(["quality-check", "unused.pdf", str(md)])
    assert rc == 1
    out = capsys.readouterr().out
    assert '"passed": false' in out
