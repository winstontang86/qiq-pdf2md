"""测试 tools/build_skill.py 的打包行为。"""
from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parent.parent.parent
BUILD_SCRIPT = REPO / "tools" / "build_skill.py"


def _run_build(extra: list[str] | None = None, out_dir: Path | None = None) -> subprocess.CompletedProcess:
    args = [sys.executable, str(BUILD_SCRIPT)]
    if out_dir is not None:
        args += ["--out", str(out_dir)]
    if extra:
        args += extra
    return subprocess.run(args, capture_output=True, text=True, cwd=str(REPO))


def test_build_script_exists():
    assert BUILD_SCRIPT.exists()


def test_build_check_lists_expected_files():
    r = _run_build(["--check"])
    assert r.returncode == 0, r.stderr
    out = r.stdout
    # 必须至少包含这些条目
    for fname in (
        "SKILL.md",
        "skill.yaml",
        "pyproject.toml",
        "src/pdf2md/__init__.py",
        "src/pdf2md/pipeline.py",
        "src/pdf2md/observability.py",
    ):
        assert fname in out, f"expected {fname} in:\n{out}"
    # 必须不含
    for should_not in (".pyc", "__pycache__", "tests/"):
        assert should_not not in out, f"unexpected {should_not} in:\n{out}"


def test_build_creates_zip_and_manifest(tmp_path):
    out_dir = tmp_path / "out"
    r = _run_build(out_dir=out_dir)
    assert r.returncode == 0, r.stderr

    zips = list(out_dir.glob("qiq-pdf2md-*.zip"))
    manifests = list(out_dir.glob("qiq-pdf2md-*.manifest.json"))
    shas = list(out_dir.glob("qiq-pdf2md-*.sha256"))
    assert len(zips) == 1
    assert len(manifests) == 1
    assert len(shas) == 1

    # manifest 结构
    mf = json.loads(manifests[0].read_text(encoding="utf-8"))
    assert mf["name"] == "qiq-pdf2md"
    assert "version" in mf and mf["version"]
    assert mf["size_bytes"] == zips[0].stat().st_size
    assert len(mf["sha256"]) == 64
    assert "src/pdf2md/pipeline.py" in mf["files"]

    # zip 内容：所有条目以 "qiq-pdf2md-<version>/" 前缀；无 .pyc/__pycache__
    with zipfile.ZipFile(zips[0]) as zf:
        names = zf.namelist()
    prefix = f"qiq-pdf2md-{mf['version']}/"
    for n in names:
        assert n.startswith(prefix), f"bad prefix: {n}"
        assert not n.endswith(".pyc")
        assert "__pycache__" not in n


def test_build_reproducible(tmp_path):
    """连续两次构建 zip 的 sha256 应完全一致。"""
    import hashlib

    out_dir = tmp_path / "r"
    r1 = _run_build(out_dir=out_dir)
    assert r1.returncode == 0, r1.stderr
    (zip1,) = list(out_dir.glob("qiq-pdf2md-*.zip"))
    h1 = hashlib.sha256(zip1.read_bytes()).hexdigest()

    # 再跑一次（覆盖）
    r2 = _run_build(out_dir=out_dir)
    assert r2.returncode == 0, r2.stderr
    (zip2,) = list(out_dir.glob("qiq-pdf2md-*.zip"))
    h2 = hashlib.sha256(zip2.read_bytes()).hexdigest()

    assert h1 == h2, f"not reproducible: {h1} != {h2}"


def test_build_zip_is_installable_shape(tmp_path):
    """zip 解压后应当是一个可 `pip install .` 的标准包结构。"""
    out_dir = tmp_path / "i"
    r = _run_build(out_dir=out_dir)
    assert r.returncode == 0

    (zp,) = list(out_dir.glob("qiq-pdf2md-*.zip"))
    extracted = tmp_path / "ex"
    with zipfile.ZipFile(zp) as zf:
        zf.extractall(extracted)

    # 解压后应当有 <stem>/pyproject.toml
    roots = [p for p in extracted.iterdir() if p.is_dir()]
    assert len(roots) == 1
    pkg_root = roots[0]
    assert (pkg_root / "pyproject.toml").exists()
    assert (pkg_root / "src" / "pdf2md" / "__init__.py").exists()
    assert (pkg_root / "SKILL.md").exists()
    assert (pkg_root / "skill.yaml").exists()
