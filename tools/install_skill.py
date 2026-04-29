"""Skill 安装器（反向 build_skill.py）。

用法:
    python tools/install_skill.py <package.zip>                 # 安装到 ~/.workbuddy/skills/<name>/
    python tools/install_skill.py <package.zip> --dest D:/foo   # 自定义安装目录
    python tools/install_skill.py <package.zip> --no-deps       # 仅解压, 不装 Python 依赖
    python tools/install_skill.py <package.zip> --python <exe>  # 指定 pip 绑定的 Python

做三件事:
  1. 校验 zip 结构（必须含 SKILL.md / skill.yaml / pyproject.toml / src/<pkg>/__init__.py）；
  2. 解压到目标目录（覆盖安装时会先清空旧内容）；
  3. 装依赖: 基础运行依赖 + pyproject 里的 standard tier extras（pdfplumber / pytesseract）。
     Paddle 太重默认不装；需要可手动 `pip install <pkg>[enhanced]`。

依赖安装使用当前 `sys.executable`（或 --python 指定），与调用方同一个 Python。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any


# standard tier: 必装的可选依赖
_STANDARD_DEPS = ("pdfplumber", "pytesseract")


def _read_pyproject(pyproject_path: Path) -> dict[str, Any]:
    text = pyproject_path.read_text(encoding="utf-8")
    try:
        import tomllib  # type: ignore[attr-defined]

        return tomllib.loads(text)
    except ModuleNotFoundError:
        # 极保守的回退：抽 name / version
        data: dict[str, Any] = {"project": {}}
        for line in text.splitlines():
            m = re.match(r'\s*name\s*=\s*"([^"]+)"', line)
            if m:
                data["project"]["name"] = m.group(1)
            m = re.match(r'\s*version\s*=\s*"([^"]+)"', line)
            if m:
                data["project"]["version"] = m.group(1)
        return data


def _validate_extracted(root: Path) -> tuple[str, str]:
    """检查解压目录结构；返回 (name, version)。"""
    for required in ("SKILL.md", "skill.yaml", "pyproject.toml"):
        if not (root / required).exists():
            raise RuntimeError(f"invalid package: missing {required}")
    if not (root / "src").exists():
        raise RuntimeError("invalid package: missing src/ directory")
    data = _read_pyproject(root / "pyproject.toml")
    proj = data.get("project", {})
    name = proj.get("name", "unknown-skill")
    version = proj.get("version", "0.0.0")
    return str(name), str(version)


def _extract_zip(zip_path: Path, dest: Path) -> Path:
    """解压 zip 到 dest；若 zip 内只有一层 "<stem>/" 前缀目录，把它的内容搬到 dest 根。"""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(tmp)
        entries = [p for p in tmp.iterdir() if p.is_dir()]
        # 常规 build_skill 产物：只有一个 "<stem>/" 顶层
        if len(entries) == 1 and not any((tmp / n).exists() for n in ("SKILL.md", "pyproject.toml")):
            src_root = entries[0]
        else:
            src_root = tmp
        for item in src_root.iterdir():
            target = dest / item.name
            if item.is_dir():
                shutil.copytree(item, target)
            else:
                shutil.copy2(item, target)
    return dest


def _pip_install(python_exe: str, packages: list[str]) -> dict[str, Any]:
    if not packages:
        return {"skipped": True}
    cmd = [python_exe, "-m", "pip", "install", "--disable-pip-version-check", *packages]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    return {
        "packages": packages,
        "returncode": proc.returncode,
        "stdout_tail": proc.stdout[-400:] if proc.stdout else "",
        "stderr_tail": proc.stderr[-400:] if proc.stderr else "",
    }


def _default_dest(name: str) -> Path:
    # WorkBuddy 约定：用户级 skill 目录
    return Path.home() / ".workbuddy" / "skills" / name


def _verify_importable(python_exe: str, dest: Path) -> dict[str, Any]:
    """解压后尝试 import 包，确认没破损。"""
    code = (
        "import sys, json, pathlib\n"
        f"sys.path.insert(0, {json.dumps(str(dest / 'src'))})\n"
        "import pdf2md\n"
        "from pdf2md import pdf_to_markdown\n"
        "print(json.dumps({'version': pdf2md.__version__, 'entry': pdf_to_markdown.__name__}))\n"
    )
    proc = subprocess.run([python_exe, "-c", code], capture_output=True, text=True)
    try:
        out = json.loads(proc.stdout.strip())
    except Exception:
        out = {"raw_stdout": proc.stdout, "raw_stderr": proc.stderr}
    return {"returncode": proc.returncode, **out}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="install_skill", description="Install a qiq-pdf2md Skill zip into WorkBuddy."
    )
    parser.add_argument("zip", help="Path to .zip produced by tools/build_skill.py")
    parser.add_argument(
        "--dest",
        default=None,
        help="Install directory (default ~/.workbuddy/skills/<package-name>)",
    )
    parser.add_argument(
        "--python",
        default=sys.executable,
        help="Python interpreter to bind pip/install to (default: current sys.executable)",
    )
    parser.add_argument(
        "--no-deps",
        dest="install_deps",
        action="store_false",
        default=True,
        help="Skip pip install of optional tier dependencies",
    )
    parser.add_argument(
        "--extras",
        nargs="*",
        default=list(_STANDARD_DEPS),
        help="Override the list of pip packages to install (default: standard tier)",
    )
    args = parser.parse_args(argv)

    zip_path = Path(args.zip).resolve()
    if not zip_path.exists():
        print(
            json.dumps({"error": "INPUT_NOT_FOUND", "path": str(zip_path)}),
            file=sys.stderr,
        )
        return 1

    # 先在临时目录验证 pyproject
    with tempfile.TemporaryDirectory() as td:
        probe = Path(td) / "probe"
        _extract_zip(zip_path, probe)
        name, version = _validate_extracted(probe)

    dest = Path(args.dest).resolve() if args.dest else _default_dest(name)
    _extract_zip(zip_path, dest)

    # 装可选依赖
    if args.install_deps:
        deps_result = _pip_install(args.python, list(args.extras))
    else:
        deps_result = {"skipped": True}

    # 校验可导入
    import_check = _verify_importable(args.python, dest)

    payload = {
        "name": name,
        "version": version,
        "installed_to": str(dest),
        "zip": str(zip_path),
        "deps": deps_result,
        "import_check": import_check,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if import_check.get("returncode") == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
