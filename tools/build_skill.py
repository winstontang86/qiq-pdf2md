"""Skill 打包工具。

用法:
    python tools/build_skill.py                     # 打包到 dist/
    python tools/build_skill.py --out build/        # 自定义目标目录
    python tools/build_skill.py --format zip|tar    # tar.gz 可选
    python tools/build_skill.py --no-manifest       # 不生成 .manifest.json
    python tools/build_skill.py --check             # 只打印将要包含的文件清单, 不写文件

产物:
    dist/qiq-pdf2md-<version>.zip           Skill 压缩包
    dist/qiq-pdf2md-<version>.sha256        zip 的 sha256
    dist/qiq-pdf2md-<version>.manifest.json 机器可读清单（给 Agent 安装器）

设计目标:
    - 零运行时依赖，只用 Python stdlib；
    - 可重现构建：文件按路径排序、mtime 清零、写入 deflate 压缩；
    - 把 agent 安装 skill 需要的全部内容一次打包：
      * SKILL.md / skill.yaml     Skill 元数据与自述；
      * pyproject.toml            Python 依赖定义；
      * src/pdf2md/               源代码（src-layout）；
      * LICENSE / README.md / CHANGELOG.md （若存在）。
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
DIST_DIR = PROJECT_ROOT / "dist"

# 仓库根必须包含的元数据文件（白名单的一部分）
REQUIRED_ROOT_FILES = ("SKILL.md", "skill.yaml", "pyproject.toml")
OPTIONAL_ROOT_FILES = ("LICENSE", "README.md", "CHANGELOG.md")

# 打包时忽略的模式（glob，相对任意层级）
IGNORE_GLOBS = (
    "__pycache__",
    "*.pyc",
    "*.pyo",
    "*.pyd",
    ".DS_Store",
    "Thumbs.db",
    "*.egg-info",
    "*.log",
)

# Reproducible build 的固定时间戳（2020-01-01 00:00:00 UTC）
_FIXED_EPOCH = datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp()


@dataclass
class BuildPlan:
    version: str
    name: str
    files: list[tuple[Path, str]]  # (abs_path, arcname)

    @property
    def stem(self) -> str:
        return f"{self.name}-{self.version}"


# ---------------------------------------------------------------------------
# 版本号读取
# ---------------------------------------------------------------------------


def _read_version_from_pyproject(pyproject: Path) -> tuple[str, str]:
    """返回 (name, version)。优先使用 stdlib tomllib (3.11+)。"""
    text = pyproject.read_text(encoding="utf-8")
    try:
        import tomllib  # type: ignore[attr-defined]

        data = tomllib.loads(text)
        proj = data.get("project", {})
        return str(proj.get("name", "qiq-pdf2md")), str(proj.get("version", "0.0.0"))
    except ModuleNotFoundError:
        # 极保守的回退解析：逐行正则
        name = "qiq-pdf2md"
        version = "0.0.0"
        for line in text.splitlines():
            m = re.match(r'\s*name\s*=\s*"([^"]+)"', line)
            if m:
                name = m.group(1)
            m = re.match(r'\s*version\s*=\s*"([^"]+)"', line)
            if m:
                version = m.group(1)
        return name, version


# ---------------------------------------------------------------------------
# 文件收集
# ---------------------------------------------------------------------------


def _is_ignored(path: Path) -> bool:
    name = path.name
    for pat in IGNORE_GLOBS:
        if fnmatch.fnmatch(name, pat):
            return True
        # "__pycache__" 这类是目录名, 对任一祖先匹配都算
        if pat.startswith("*") is False and pat in path.parts:
            return True
    return False


def _walk(root: Path) -> Iterable[Path]:
    """深度优先遍历，跳过被忽略的目录与文件。"""
    if not root.exists():
        return
    if root.is_file():
        if not _is_ignored(root):
            yield root
        return
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if _is_ignored(entry):
            continue
        if entry.is_dir():
            yield from _walk(entry)
        elif entry.is_file():
            yield entry


def build_plan() -> BuildPlan:
    pyproject = PROJECT_ROOT / "pyproject.toml"
    if not pyproject.exists():
        raise FileNotFoundError(f"pyproject.toml not found at {pyproject}")

    name, version = _read_version_from_pyproject(pyproject)

    files: list[tuple[Path, str]] = []

    # 1) 必选根文件
    for fname in REQUIRED_ROOT_FILES:
        fp = PROJECT_ROOT / fname
        if not fp.exists():
            raise FileNotFoundError(f"required file missing: {fname}")
        files.append((fp, fname))

    # 2) 可选根文件
    for fname in OPTIONAL_ROOT_FILES:
        fp = PROJECT_ROOT / fname
        if fp.exists():
            files.append((fp, fname))

    # 3) src/ 整棵树（只保留 .py；忽略 .pyc/.txt 等旁路文件）
    if not SRC_DIR.exists():
        raise FileNotFoundError(f"src/ not found at {SRC_DIR}")
    for p in _walk(SRC_DIR):
        # 只打包 .py（src-layout 里理论上不该有别的东西；.txt/.pyc 都跳过）
        if p.suffix not in (".py",):
            continue
        arcname = str(p.relative_to(PROJECT_ROOT)).replace("\\", "/")
        files.append((p, arcname))

    # 排序保证可重现
    files.sort(key=lambda x: x[1])

    return BuildPlan(name=name, version=version, files=files)


# ---------------------------------------------------------------------------
# 打包
# ---------------------------------------------------------------------------


def _write_zip(plan: BuildPlan, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    # date_time 的限制：必须 >= 1980
    zt = (2020, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for abs_path, arcname in plan.files:
            # 内部路径统一以 <stem>/ 作为前缀，便于解压后自成一目录
            inner = f"{plan.stem}/{arcname}"
            info = zipfile.ZipInfo(filename=inner, date_time=zt)
            info.compress_type = zipfile.ZIP_DEFLATED
            # 文件权限 0644（rw-r--r--）
            info.external_attr = (0o100644 & 0xFFFF) << 16
            zf.writestr(info, abs_path.read_bytes())


def _write_tar_gz(plan: BuildPlan, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out, "w:gz") as tf:
        for abs_path, arcname in plan.files:
            inner = f"{plan.stem}/{arcname}"
            ti = tarfile.TarInfo(name=inner)
            data = abs_path.read_bytes()
            ti.size = len(data)
            ti.mtime = int(_FIXED_EPOCH)
            ti.mode = 0o644
            ti.uid = 0
            ti.gid = 0
            ti.uname = ""
            ti.gname = ""
            tf.addfile(ti, io.BytesIO(data))


def _sha256_of(file: Path) -> str:
    h = hashlib.sha256()
    with file.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_manifest(plan: BuildPlan, package_path: Path, manifest_path: Path) -> None:
    manifest = {
        "name": plan.name,
        "version": plan.version,
        "package": package_path.name,
        "size_bytes": package_path.stat().st_size,
        "sha256": _sha256_of(package_path),
        "built_at": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
        "files": [arcname for _, arcname in plan.files],
        "install_hint": (
            "解压后进入目录执行 `pip install .`（或 `pip install -e .`）即可把 pdf_to_markdown 注册为 Skill；"
            "也可以解压到 ~/.workbuddy/skills/ 下直接被 Agent 发现。"
        ),
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="build_skill", description="Package pdf2md as a Skill distribution."
    )
    parser.add_argument(
        "--out",
        default=str(DIST_DIR),
        help="输出目录（默认 dist/）",
    )
    parser.add_argument(
        "--format",
        choices=("zip", "tar"),
        default="zip",
        help="打包格式（zip 或 tar.gz，默认 zip）",
    )
    parser.add_argument(
        "--no-manifest",
        dest="manifest",
        action="store_false",
        default=True,
        help="不生成 .manifest.json",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        default=False,
        help="只打印将要包含的文件列表，不实际写输出",
    )
    args = parser.parse_args(argv)

    plan = build_plan()

    if args.check:
        print(f"# {plan.name} v{plan.version}  ({len(plan.files)} files)")
        for _, arcname in plan.files:
            print(arcname)
        return 0

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    ext = "zip" if args.format == "zip" else "tar.gz"
    package_path = out_dir / f"{plan.stem}.{ext}"

    if args.format == "zip":
        _write_zip(plan, package_path)
    else:
        _write_tar_gz(plan, package_path)

    # sha256 文件
    sha_path = out_dir / f"{plan.stem}.sha256"
    sha_path.write_text(
        f"{_sha256_of(package_path)}  {package_path.name}\n", encoding="utf-8"
    )

    # manifest
    manifest_path = out_dir / f"{plan.stem}.manifest.json"
    if args.manifest:
        _write_manifest(plan, package_path, manifest_path)

    print(
        json.dumps(
            {
                "name": plan.name,
                "version": plan.version,
                "package": str(package_path),
                "sha256": str(sha_path),
                "manifest": str(manifest_path) if args.manifest else None,
                "files": len(plan.files),
                "size_bytes": package_path.stat().st_size,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
