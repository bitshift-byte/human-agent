"""Optional CPU-only ONNX retrieval. No downloads, credentials, or persistent vector writes."""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np

from .hybrid_embedder import HybridEmbeddingProvider


def pool_embedding(tokens: np.ndarray, mask: np.ndarray) -> np.ndarray:
    if tokens.ndim != 3 or tokens.shape[:2] != mask.shape or tokens.shape[0] != 1:
        raise ValueError("Expected token embeddings shaped [1, sequence, dimension]")
    # L2 normalization cancels the scalar denominator of the masked mean.
    vector = (tokens[0] * mask[0, :, None].astype(np.float32)).sum(axis=0, dtype=np.float32)
    norm = np.linalg.norm(vector)
    if not np.isfinite(norm) or norm == 0:
        raise ValueError("Encoder returned an invalid embedding")
    return vector / norm


class LocalOnnx:
    """Only tokenizer data and a frozen ONNX graph are loaded from disk."""

    def __init__(self, path: Path):
        tokenizer_path = path.with_name("tokenizer.json")
        for source in (path, tokenizer_path):
            if not source.is_file():
                raise FileNotFoundError(f"Missing local model file: {source.name}")
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as exc:
            raise RuntimeError("Local ONNX experiments require onnxruntime and tokenizers") from exc

        self.metadata = {"runtime": ort.__version__}
        for name, source in (("model", path), ("tokenizer", tokenizer_path)):
            with source.open("rb") as f:
                self.metadata[name] = {"sha256": hashlib.file_digest(f, "sha256").hexdigest(),
                                       "bytes": source.stat().st_size}
        self.tokenizer = Tokenizer.from_file(str(tokenizer_path))
        self.tokenizer.enable_truncation(max_length=128)
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("<pad>") or 0)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        self.session = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])

    def infer(self, inputs: list[str] | list[tuple[str, str]]) -> tuple[np.ndarray, np.ndarray]:
        encoded = self.tokenizer.encode_batch(inputs)
        fields = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}
        feed = {i.name: np.array([getattr(item, fields[i.name]) for item in encoded], dtype=np.int64)
                for i in self.session.get_inputs()}
        return self.session.run(None, feed)[0], feed["attention_mask"]

    def score_pairs(self, query: str, texts: list[str]) -> list[float]:
        logits, _ = self.infer([(query, text) for text in texts])
        if logits.shape != (len(texts), 1):
            raise ValueError("Expected one logit per query-document pair")
        return logits[:, 0].tolist()


class LocalEncoder(HybridEmbeddingProvider):
    """Use the existing dot-product scorer with a separate, strictly local vector space."""

    def __init__(self, model: LocalOnnx):
        self.model = model
        shape = model.session.get_outputs()[0].shape
        if len(shape) != 3 or not isinstance(shape[2], int):
            raise ValueError("Expected a token encoder with a fixed output dimension")
        super().__init__(embedding_model="", api_key="", base_url="", dim=shape[2])

    def embed_one(self, text: str) -> bytes:
        return pool_embedding(*self.model.infer([text])).tobytes()
