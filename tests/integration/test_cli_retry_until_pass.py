"""S3: CLI --retry-until-pass 路径烟雾测试。"""
from __future__ import annotations

from pdf2md.adapters.entry import main


def test_retry_until_pass_converges_on_good_pdf(native_single_column_pdf, tmp_path, capsys):
    """对已能 passed 的 PDF，--retry-until-pass 应一次就结束。"""
    rc = main(
        [
            "convert",
            str(native_single_column_pdf),
            "--retry-until-pass",
            "--log-level",
            "warn",
            "--output",
            str(tmp_path / "out.md"),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert '"passed": true' in out


def test_retry_until_pass_does_not_exceed_budget(native_single_column_pdf, tmp_path, capsys):
    """max_seconds=0 时，pipeline 立即 partial，retry 循环应当在最多 3 轮内收敛不崩溃。"""
    rc = main(
        [
            "convert",
            str(native_single_column_pdf),
            "--retry-until-pass",
            "--max-seconds",
            "0",
            "--log-level",
            "warn",
            "--output",
            str(tmp_path / "out.md"),
        ]
    )
    # 不应失败退出，CLI 保证 status=ok/partial -> 0
    assert rc == 0
