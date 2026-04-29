"""
pdf2md.core.assets — 有状态的资源管理器（ADR-007 独立于 ordering）

负责：
- 生成稳定的 <page>_<kind>_<seq>.<ext> 文件名；
- 处理重名冲突；
- 写入 bytes；
- 提供相对路径（基于 assets_dir 的文件名）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

AssetKind = Literal["img", "table", "formula", "fullpage", "figure"]

_EXT_BY_KIND = {
    "img": "png",
    "table": "png",
    "formula": "png",
    "fullpage": "png",
    "figure": "png",
}


class AssetManager:
    """持有 assets_dir 与去冲突计数器，不做格式转换。"""

    def __init__(self, assets_dir: str):
        self._dir = Path(assets_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        # 已用的 filename 集合，防止并发生成同名
        self._used: set[str] = set()

    # ------------------------------------------------------------------
    # 对外 API
    # ------------------------------------------------------------------

    def save_image(
        self,
        page_index: int,
        seq: int,
        image_bytes: bytes,
        kind: AssetKind = "img",
    ) -> str:
        """写入字节，返回相对路径（assets_dir 下的文件名）。"""
        filename = self._format_name(page_index, seq, kind)
        filename = self._disambiguate(filename)
        (self._dir / filename).write_bytes(image_bytes)
        self._used.add(filename)
        return filename

    def exists(self, rel_path: str) -> bool:
        return (self._dir / rel_path).exists()

    @property
    def dir(self) -> str:
        return str(self._dir)

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    @staticmethod
    def _format_name(page_index: int, seq: int, kind: AssetKind) -> str:
        ext = _EXT_BY_KIND.get(kind, "bin")
        # page_index 页码从 1 开始用于文件名更自然
        display_page = page_index + 1
        return f"page_{display_page:03d}_{kind}_{seq:03d}.{ext}"

    def _disambiguate(self, filename: str) -> str:
        """若冲突，追加 _dup{n}。"""
        if filename not in self._used and not (self._dir / filename).exists():
            return filename
        stem = filename.rsplit(".", 1)[0]
        ext = filename.rsplit(".", 1)[1] if "." in filename else "bin"
        n = 1
        while True:
            candidate = f"{stem}_dup{n}.{ext}"
            if candidate not in self._used and not (self._dir / candidate).exists():
                return candidate
            n += 1
