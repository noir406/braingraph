# -*- coding: utf-8 -*-
"""对外 API：一次配置，之后改外部文件即可调用。"""
import json, os
from .config import Config
from .data import Cards, Bridges, load_queries
from .retriever import Retriever


class AbstractMap:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cards = Cards(cfg.cards)
        self.bridges = Bridges(cfg.bridges)
        self.retriever = Retriever(cfg, self.cards, self.bridges)

    @classmethod
    def from_config(cls, path):
        return cls(Config(path))

    # ---------- 信息 ----------
    def info(self):
        per_bridge = {b: len(self.bridges.members(b)) for b in self.bridges.order}
        return {
            "version": "0.1.1",
            "cards": len(self.cards),
            "bridges": len(self.bridges),
            "per_bridge": per_bridge,
            "card_files": [os.path.basename(p) for p in self.cfg.cards],
            "config": self.cfg.path,
        }

    # ---------- 检索 ----------
    def search(self, event, view=None, mode="m4", topk=5, rerank=None, exclude_idioms=None):
        return self.retriever.search(
            event, view, mode=mode, topk=topk, rerank=rerank,
            exclude_idioms=exclude_idioms,
        )

    def forecast(self, event, view=None, mode="m4", topk=3, hops=2, trigger=None, seed_bridges=None, exclude_idioms=None):
        return self.retriever.forecast(
            event, view, mode=mode, topk=topk, hops=hops,
            trigger=trigger, seed_bridges=seed_bridges, exclude_idioms=exclude_idioms,
        )

    # ---------- 评测（查询走外部 queries.json） ----------
    def evaluate(self, split=None, rerank=None, modes=("m1", "m2", "m4")):
        queries = load_queries(self.cfg.queries)
        if split:
            queries = [q for q in queries if q.get("split") == split]
        use_rr = self.cfg.get("rerank", "enabled", default=False) if rerank is None else rerank
        return self.retriever.evaluate(queries, modes=modes, rerank=bool(use_rr))

    # ---------- 热重载（改完外部文件调用） ----------
    def reload(self):
        self.cards.load()
        self.bridges = Bridges(self.cfg.bridges)
        self.retriever = Retriever(self.cfg, self.cards, self.bridges)
        return self.info()
