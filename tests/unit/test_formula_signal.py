"""S3: 公式检测（_formula_signal）+ 集成端对 formula_text 的生成。"""
from __future__ import annotations

from pdf2md.stages.extract import _formula_signal


def test_plain_english_is_not_formula():
    assert _formula_signal("The method is described in Section 2.") < 0.3


def test_simple_equation_scores_high_enough():
    # E = mc^2 形式的公式
    assert _formula_signal("E = m c ^ 2") >= 0.45


def test_math_symbols_trigger_formula():
    assert _formula_signal("∑_{i=1}^{n} a_i ≤ β") >= 0.45


def test_latex_marker_boosts_score():
    assert _formula_signal(r"\frac{a}{b} = \sum_{i} x_i") >= 0.45


def test_empty_text_zero():
    assert _formula_signal("") == 0.0
    assert _formula_signal("a") == 0.0


def test_complex_formula_has_high_density():
    # 多行 + 大量符号 → 复杂信号
    text = "∫_0^∞ e^{-x^2} dx = √π / 2\n∑_{i=1}^∞ 1/i^2 = π^2 / 6"
    score = _formula_signal(text)
    assert score >= 0.6
