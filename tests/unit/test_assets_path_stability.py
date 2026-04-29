from pathlib import Path

from pdf2md.core.assets import AssetManager


def test_save_image_produces_relative_path(tmp_path: Path):
    am = AssetManager(str(tmp_path))
    rel = am.save_image(page_index=0, seq=1, image_bytes=b"\x89PNG", kind="img")
    assert rel == "page_001_img_001.png"
    assert (tmp_path / rel).exists()
    assert (tmp_path / rel).read_bytes() == b"\x89PNG"


def test_disambiguate_on_conflict(tmp_path: Path):
    am = AssetManager(str(tmp_path))
    rel1 = am.save_image(0, 1, b"A", "img")
    # 手动造一个同名文件在磁盘，再保存一次
    rel2 = am.save_image(0, 1, b"B", "img")
    assert rel1 == "page_001_img_001.png"
    assert rel2.endswith(".png")
    assert rel1 != rel2
    assert (tmp_path / rel1).exists()
    assert (tmp_path / rel2).exists()


def test_kinds_produce_distinct_names(tmp_path: Path):
    am = AssetManager(str(tmp_path))
    img_rel = am.save_image(0, 1, b"1", "img")
    table_rel = am.save_image(0, 1, b"2", "table")
    full_rel = am.save_image(0, 1, b"3", "fullpage")
    # 不同 kind 产生不同文件名
    assert len({img_rel, table_rel, full_rel}) == 3
