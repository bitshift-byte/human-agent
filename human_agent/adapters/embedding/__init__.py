"""Embedding adapter namespace."""

from .local_onnx import LocalEncoder, LocalOnnx, pool_embedding

__all__ = ["LocalEncoder", "LocalOnnx", "pool_embedding"]
