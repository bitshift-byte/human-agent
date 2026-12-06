"""Abstract EmbeddingProvider socket protocol."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class EmbeddingProvider(Protocol):
    @property
    def dimension(self) -> int: ...

    def embed_one(self, text: str) -> bytes: ...

    def similarity_scores(self, query_blob: bytes, candidate_blobs: list[bytes]) -> list[float]: ...
