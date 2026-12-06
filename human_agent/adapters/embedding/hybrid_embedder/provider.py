"""Hybrid EmbeddingProvider: reuses official OpenAI Embeddings SDK when configured, with fast NumPy semantic fallback."""

from __future__ import annotations

import hashlib
import os
import re

import httpx
import numpy as np
from openai import OpenAI

# Lightweight semantic synonym anchors bridging common Chinese/English workplace paraphrases
SEMANTIC_CONCEPT_CLUSTERS: list[tuple[str, tuple[str, ...]]] = [
    ("cluster_report", ("周报", "总结", "汇报", "复盘", "小结", "进展", "简报", "礼拜五", "周五", "weekly", "summary")),
    ("cluster_code_ops", ("代码", "脚本", "单测", "单元测试", "测试", "报错", "修复", "bug", "运行", "执行", "扫描", "统计", "开发", "数据库")),
    ("cluster_legal", ("合同", "法务", "协议", "条款", "违约", "合规", "审查", "甲方", "乙方", "法务风险", "签约")),
    ("cluster_search", ("检索", "查找", "调研", "搜索", "资料", "文档", "网页", "盘点", "翻一下")),
    ("cluster_finance", ("转账", "打款", "付款", "报销", "资金", "扣款", "账单", "预算")),
    ("cluster_style", ("格式", "三段式", "四段式", "五段式", "排版", "简短", "精简", "模板", "语气", "表情")),
]


def semantic_cluster_ids(text: str) -> list[str]:
    cleaned = re.sub(r"\s+", " ", text.lower()).strip()
    return [
        cluster_id for cluster_id, keywords in SEMANTIC_CONCEPT_CLUSTERS
        if any(keyword in cleaned for keyword in keywords)
    ]


class HybridEmbeddingProvider:
    """Uses `openai.OpenAI().embeddings` when `OPENAI_EMBEDDING_MODEL` is set; otherwise local NumPy 512-d semantic vectors."""

    def __init__(
        self,
        embedding_model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        dim: int = 512,
    ) -> None:
        self._embed_model = (
            embedding_model if embedding_model is not None else os.getenv("OPENAI_EMBEDDING_MODEL", "")
        ).strip()
        self._api_key = (api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")).strip()
        self._base_url = (
            base_url if base_url is not None else os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
        ).rstrip("/")
        self._dim = dim
        self._client: OpenAI | None = None
        if self._embed_model and self._api_key:
            self._client = OpenAI(
                api_key=self._api_key,
                base_url=self._base_url,
                http_client=httpx.Client(trust_env=False, timeout=15.0),
            )

    @property
    def dimension(self) -> int:
        return self._dim

    def embed_one(self, text: str) -> bytes:
        if self._client is not None:
            try:
                resp = self._client.embeddings.create(model=self._embed_model, input=text)
                vec = np.asarray(resp.data[0].embedding, dtype=np.float32)
                norm = float(np.linalg.norm(vec))
                if norm > 0:
                    vec = vec / norm
                return vec.tobytes()
            except Exception:
                pass
        return self._local_semantic_vec(text).tobytes()

    def similarity_scores(self, query_blob: bytes, candidate_blobs: list[bytes]) -> list[float]:
        if not candidate_blobs or not query_blob:
            return []
        q = np.frombuffer(query_blob, dtype=np.float32)
        if q.size == 0:
            return [0.0] * len(candidate_blobs)

        out: list[float] = []
        for blob in candidate_blobs:
            c = np.frombuffer(blob, dtype=np.float32)
            if c.size == q.size:
                out.append(float(np.dot(q, c)))
            else:
                out.append(0.0)
        return out

    def _local_semantic_vec(self, text: str) -> np.ndarray:
        vec = np.zeros(self._dim, dtype=np.float32)
        cleaned = re.sub(r"\s+", " ", text.lower()).strip()
        if not cleaned:
            return vec

        # A single synonym carries the same concept signal as several paraphrases.
        for cluster_id in semantic_cluster_ids(cleaned):
            idx = self._hash_idx(f"sem::{cluster_id}")
            vec[idx] += 5.2

        # 2. Inject character 2-grams and 3-grams + alphanumeric words via signed feature hashing
        compact = "".join(ch for ch in cleaned if not ch.isspace())
        for n in (2, 3):
            for i in range(max(0, len(compact) - n + 1)):
                gram = compact[i : i + n]
                idx = self._hash_idx(gram)
                sign = 1.0 if (hashlib.md5(gram.encode("utf-8")).digest()[0] & 1) == 0 else -1.0
                vec[idx] += sign * (1.0 if n == 2 else 1.25)

        for word in re.findall(r"[a-z0-9_]{2,}", cleaned):
            idx = self._hash_idx(f"w::{word}")
            vec[idx] += 1.8

        norm = float(np.linalg.norm(vec))
        if norm > 0:
            vec /= norm
        return vec

    def _hash_idx(self, token: str) -> int:
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=4).digest()
        return int.from_bytes(digest, "little") % self._dim
