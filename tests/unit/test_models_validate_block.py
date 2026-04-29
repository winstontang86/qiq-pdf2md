from pdf2md.core.models import LayoutBlock, validate_block, make_block_id


def _mk(
    block_type,
    *,
    page=0,
    seq=0,
    bbox=(0.0, 0.0, 10.0, 20.0),
    content=None,
    asset_path=None,
    confidence=1.0,
    markdown=None,
) -> LayoutBlock:
    return LayoutBlock(
        page_index=page,
        block_id=make_block_id(page, seq),
        block_type=block_type,
        bbox=bbox,
        content=content,
        markdown=markdown,
        asset_path=asset_path,
        confidence=confidence,
    )


def test_valid_text_block():
    b = _mk("text", content="hello")
    assert validate_block(b) == []


def test_text_missing_content():
    b = _mk("text")
    problems = validate_block(b)
    assert any("requires content or markdown" in p for p in problems)


def test_image_requires_asset():
    b = _mk("image")
    problems = validate_block(b)
    assert any("requires asset_path" in p for p in problems)


def test_image_ok_with_asset():
    b = _mk("image", asset_path="page_001_img_001.png")
    assert validate_block(b) == []


def test_bbox_invalid():
    b = _mk("text", content="x", bbox=(10.0, 10.0, 5.0, 5.0))
    problems = validate_block(b)
    assert any("bbox is invalid" in p for p in problems)


def test_confidence_out_of_range():
    b = _mk("text", content="x", confidence=1.5)
    problems = validate_block(b)
    assert any("confidence out of range" in p for p in problems)


def test_page_fallback_requires_asset():
    b = _mk("page_fallback")
    problems = validate_block(b)
    assert any("requires asset_path" in p for p in problems)


def test_make_block_id_format():
    assert make_block_id(1, 2) == "p001_b002"
