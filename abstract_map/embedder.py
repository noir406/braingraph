# -*- coding: utf-8 -*-
"""向量模型与重排模型的惰性加载。"""
import os
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
import numpy as np

QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："


class Embedder:
    def __init__(self, model_name, device="cpu"):
        self.model_name = model_name
        self.device = device
        self._model = None

    @property
    def model(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer
            self._model = SentenceTransformer(self.model_name, device=self.device)
        return self._model

    def encode(self, texts, query=False):
        if isinstance(texts, str):
            texts = [texts]
        if query:
            texts = [QUERY_INSTRUCTION + t for t in texts]
        vecs = self.model.encode(texts, normalize_embeddings=True,
                                 show_progress_bar=False, batch_size=16)
        return np.asarray(vecs, dtype=np.float32)


class Reranker:
    def __init__(self, model_name, device="cpu", max_length=512):
        self.model_name = model_name
        self.device = device
        self.max_length = max_length
        self._model = None

    @property
    def model(self):
        if self._model is None:
            from sentence_transformers import CrossEncoder
            self._model = CrossEncoder(self.model_name, device=self.device,
                                       max_length=self.max_length)
        return self._model

    def scores(self, query, docs):
        if not docs:
            return np.array([], dtype=np.float32)
        pairs = [(query, d) for d in docs]
        return np.asarray(self.model.predict(pairs, batch_size=8), dtype=np.float32)
