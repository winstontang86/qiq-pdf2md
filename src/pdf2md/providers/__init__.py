"""pdf2md.providers — 可选依赖薄封装（L0, ADR-004）。

每个 provider 必须在顶端导出 `AVAILABLE: bool`，并且不抛异常到调用方。
缺失依赖时 AVAILABLE = False，函数本身可 raise（调用方会先检查）。
"""
