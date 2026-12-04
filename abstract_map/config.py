# -*- coding: utf-8 -*-
"""配置加载：config.json 全部路径相对配置文件所在目录。"""
import json, os, copy

DEFAULTS = {
    "cards": [],
    "bridges": "data/bridges.json",
    "queries": "data/queries.json",
    "hf_home": "",
    "device": "cpu",
    "models": {
        "embedder": "BAAI/bge-small-zh-v1.5",
        "reranker": "BAAI/bge-reranker-base",
    },
    "retrieval": {"topk": 10, "rrf_k": 60},
    "weights": {"event": 1.0, "view": 1.0, "bridge_bonus": 0.15},
    "rerank": {"enabled": False, "mode": "top10"},
    "output_dir": "runs",
}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


class Config:
    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.root = os.path.dirname(self.path)
        self.raw = _merge(DEFAULTS, json.load(open(self.path, encoding="utf-8")))
        self.cards = [self.resolve(p) for p in self.raw["cards"]]
        self.bridges = self.resolve(self.raw["bridges"])
        self.queries = self.resolve(self.raw["queries"])
        self.output_dir = self.resolve(self.raw["output_dir"])
        if self.raw.get("hf_home"):
            os.environ["HF_HOME"] = self.raw["hf_home"]
        if self.raw.get("offline"):
            os.environ.setdefault("HF_HUB_OFFLINE", "1")
            os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

    def resolve(self, p):
        return os.path.normpath(os.path.join(self.root, p))

    def get(self, *keys, default=None):
        cur = self.raw
        for k in keys:
            if not isinstance(cur, dict) or k not in cur:
                return default
            cur = cur[k]
        return cur
