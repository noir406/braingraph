# -*- coding: utf-8 -*-
"""外部数据加载：典卡 JSONL / 桥卡 JSON / 查询 JSON。改文件即可生效。"""
import json, os


def load_jsonl(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def card_doc_text(c):
    """典的检索文本：名称 + 应用句 + 事。"""
    parts = [c.get("name", ""), c.get("application", "") or ""]
    ev = c.get("event", "") or ""
    if ev:
        parts.append(ev)
    return "。".join(p for p in parts if p)


class Cards:
    def __init__(self, paths):
        self.paths = paths
        self.items = {}
        self.order = []
        self.load()

    def load(self):
        self.items = {}
        self.order = []
        for p in self.paths:
            if not os.path.exists(p):
                raise FileNotFoundError(f"cards 文件不存在: {p}")
            for c in load_jsonl(p):
                cid = c.get("id")
                if not cid:
                    continue
                c["_source"] = os.path.basename(p)
                self.items[cid] = c
                self.order.append(cid)

    def get(self, cid):
        return self.items[cid]

    def texts(self):
        return [card_doc_text(self.items[cid]) for cid in self.order]

    def __len__(self):
        return len(self.order)


class Bridges:
    def __init__(self, path):
        self.path = path
        raw = json.load(open(path, encoding="utf-8"))
        # 支持 {"B1a": {"text":..., "members":[...]}} 或 list 形式
        if isinstance(raw, list):
            self.items = {b["id"]: b for b in raw}
        else:
            self.items = raw
        self.order = [b for b in self.items.keys() if b != "BOUND"] + (["BOUND"] if "BOUND" in self.items else [])
        self.active = {b: bool(v.get("active", True)) for b, v in self.items.items()}

    def texts(self):
        return [self.items[b].get("text", "") for b in self.order]

    def levels(self):
        return [self.items[b].get("level", "关系互动") for b in self.order]

    def members(self, bridge_id):
        return self.items[bridge_id].get("members", [])

    def of(self, card_id):
        return [b for b in self.order if card_id in self.members(b)]

    def __len__(self):
        return len(self.items)


def load_queries(path):
    data = json.load(open(path, encoding="utf-8"))
    if isinstance(data, dict):
        return data.get("queries", [])
    return data
