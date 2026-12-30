"""Embedding adapter namespace."""

from .hybrid_embedder import HybridEmbeddingProvider, semantic_cluster_ids
from .local_onnx import LocalEncoder, LocalOnnx, pool_embedding

__all__ = [
    "HybridEmbeddingProvider",
    "LocalEncoder",
    "LocalOnnx",
    "pool_embedding",
    "semantic_cluster_ids",
]
