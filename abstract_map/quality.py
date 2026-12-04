# -*- coding: utf-8 -*-
"""检索质量层（task-3）：卡状态 / 主桥 / 别名扩展 / 桥输出校验 / 词法通道 / 阈值。

数据来源（均可重复生成，见 audit_v1/build_retrieval_data.py）：
  data/card_status.json            status=active/lexicon/deprecated/pending + canonical_bridge
  data/alias_map.json              label_alias_map.csv + library_v2.aliases + manual_supplement
  data/bridge_representatives.json 桥→代表卡（root_cards_45.csv）
  data/bridge_conflicts.json       桥归属冲突（只进待审，不改库）
  data/retrieval_quality.json      开关与阈值（缺文件时用本文件 DEFAULTS）
  ../../audit_v1/bridge_names.json 桥名/one_line 唯一来源（只读；缺失时退化为 bridges.json）

设计约束：不改 abstract_map/data.py 的 Cards/Bridges 结构与 integration_service.py。
"""
import io, json, math, os, re

_HERE = os.path.dirname(os.path.abspath(__file__))
_DATA = os.path.join(_HERE, "data")
_REPO = os.path.dirname(_HERE)

DEFAULTS = {
    "version": "1.0",
    "alias_expansion": {
        "enabled": True, "max_label_terms": 10, "max_maps_to": 8,
        "append_scene_hint": True, "pattern_hints": True,
        "expanded_channel_weight": 0.45,
        "short_query_chars": 6, "short_query_weight": 0.70,
    },
    "lexical": {"enabled": True, "weight": 0.25, "ngram": 2, "min_term_len": 2},
    "status_weight": {"active": 1.0, "pending": 0.95, "lexicon": 0.92, "deprecated": 0.55},
    "status_penalty": {"active": 0.0, "pending": 0.0, "lexicon": -0.15, "deprecated": -0.8},
    "deprecated": {"mode": "signal", "main_keep": True},
    "card_bridge_closure": {"enabled": True, "from_top_cards": 5, "max_closure": 3},
    "bridge_representatives": {"enabled": True, "max_rep_per_bridge": 2, "bonus": 0.10},
    "relevance_gate": {"enabled": True, "delta": 1.0, "min_keep": 3, "min_abs_cos": 0.28},
    "sentinel_blacklist": ["BOUND", "候选池"],
    "bridge_output": {"require_name_one_line": True},
    "idiom_filter": {"enabled": False},
    "_punct": "，。！？；：、（）()「」『』《》〈〉…—·,.!?;:\"'“”‘’\n\t\r 　/\\|-_=+*&^%$#@~`",
}


def _load_json(name, default):
    p = os.path.join(_DATA, name)
    if not os.path.exists(p):
        return default
    try:
        with io.open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _deep_merge(base, over):
    out = json.loads(json.dumps(base, ensure_ascii=False))
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


# ---------------- 中文词法（char n-gram BM25-lite） ----------------
_PUNCT = set(DEFAULTS["_punct"])


def tokenize(text, n=2):
    """中文字符 n-gram + 拉丁/数字 token。不依赖分词库。"""
    text = (text or "").strip()
    toks = []
    for m in re.finditer(r"[a-zA-Z][a-zA-Z0-9.\-]{1,20}|\d{2,}", text):
        toks.append(m.group(0).lower())
    runs = re.split(r"[" + re.escape("".join(_PUNCT)) + r"]+", text)
    for run in runs:
        run = run.strip()
        if not run:
            continue
        chars = [c for c in run if not c.isspace()]
        for i in range(len(chars) - n + 1):
            gram = "".join(chars[i:i + n])
            if len(gram) < 2:
                continue
            toks.append(gram)
    return toks


class LexicalIndex:
    """BM25 over char n-gram，用于长 view 的短词/俗语匹配。"""

    def __init__(self, docs, n=2, k1=1.2, b=0.75):
        self.n = n
        self.k1 = k1
        self.b = b
        self.doc_tokens = [tokenize(d, n) for d in docs]
        self.N = len(self.doc_tokens)
        self.avgdl = (sum(len(t) for t in self.doc_tokens) / self.N) if self.N else 1.0
        df = {}
        for toks in self.doc_tokens:
            for t in set(toks):
                df[t] = df.get(t, 0) + 1
        self.idf = {t: math.log(1.0 + (self.N - c + 0.5) / (c + 0.5)) for t, c in df.items()}

    def score(self, query_text):
        q = tokenize(query_text, self.n)
        if not q:
            return [0.0] * self.N
        qset = []
        for t in q:
            if t not in qset:
                qset.append(t)
        qidf = {t: self.idf.get(t, math.log(1.0 + self.N / 1.0)) for t in qset}
        out = []
        for toks in self.doc_tokens:
            tf = {}
            for t in toks:
                tf[t] = tf.get(t, 0) + 1
            dl = len(toks) or 1
            s = 0.0
            for t in qset:
                f = tf.get(t, 0)
                if not f:
                    continue
                s += qidf[t] * (f * (self.k1 + 1.0)) / (
                    f + self.k1 * (1.0 - self.b + self.b * dl / max(self.avgdl, 1e-9)))
            out.append(s / math.sqrt(len(qset) or 1))
        return out


class Quality:
    def __init__(self, cfg=None, bridges_path=None):
        self.cfg = _deep_merge(DEFAULTS, _load_json("retrieval_quality.json", {}))
        cs = _load_json("card_status.json", {})
        self.card_status = cs.get("cards", {})
        am = _load_json("alias_map.json", {})
        self.alias_entries = am.get("entries", [])
        self.label_index = am.get("label_index", {})
        self.bridge_expansion = am.get("bridge_expansion", {})
        self.card_aliases = am.get("card_aliases", {})
        self.pattern_hints = am.get("pattern_hints", [])
        self.unresolved_alias = am.get("unresolved", [])
        br = _load_json("bridge_representatives.json", {})
        self.reps = br.get("bridges", {})
        self.reps_derived = br.get("derived_from_parent", {})
        cf = _load_json("bridge_conflicts.json", {})
        self.conflicts = cf.get("conflicts", [])
        # 桥名（只读 bridge_names.json；service-fixer 负责该文件，允许它加 pseudo_bridges）
        self.bridge_names = {}
        bn_path = os.path.join(_REPO, "audit_v1", "bridge_names.json")
        if os.path.exists(bn_path):
            try:
                with io.open(bn_path, encoding="utf-8") as f:
                    self.bridge_names = json.load(f).get("bridges", {})
            except Exception:
                self.bridge_names = {}
        self.known_bridges = set(self.bridge_names.keys())
        if not self.known_bridges and bridges_path and os.path.exists(bridges_path):
            raw = _load_json(os.path.join(_DATA, "bridges.json"), {})
            self.known_bridges = {b for b in raw.keys() if b != "BOUND"}
        self._label_sorted = sorted(self.label_index.keys(), key=len, reverse=True)
        self._patterns = []
        if self.cfg.get("alias_expansion", {}).get("pattern_hints", True):
            for p in self.pattern_hints:
                try:
                    self._patterns.append((re.compile(p["pattern"]), p.get("labels", []), p.get("note", "")))
                except re.error:
                    continue

    # ---------- 卡状态 ----------
    def status_info(self, cid):
        s = self.card_status.get(cid)
        if not s:
            return {"status": "active", "status_cn": "正式", "weight": 1.0,
                    "canonical_bridge": "", "family_bridge": "", "verdict": "", "level_target": "",
                    "reactivate": False}
        return s

    def status(self, cid):
        return self.status_info(cid)["status"]

    def weight(self, cid):
        return float(self.card_status.get(cid, {}).get("weight")
                     or self.cfg["status_weight"].get(self.status(cid), 1.0))

    def penalty(self, cid):
        return float(self.cfg["status_penalty"].get(self.status(cid), 0.0))

    def is_deprecated(self, cid):
        return self.status(cid) == "deprecated"

    def is_lexicon(self, cid):
        return self.status(cid) == "lexicon"

    _CLASSICAL_SOURCE_TYPES = {
        "成语", "俗语", "公版俗语", "公版典籍", "公版原典", "古典原典",
        "中国古典原典", "公版正史", "公版小说", "历史原典", "寓言",
        "古籍", "古典文学", "历史典故", "成语/典故", "俗语/谚语",
    }
    _MODERN_KEEP_TYPES = {
        "网络现象/二手", "网络现象", "现实案例", "动画原典", "作品·电视剧",
        "影视原典", "文娱现象", "作品·电影", "作品·游戏", "经济概念",
        "文化现象", "公文现象", "新闻事件", "网络", "新闻+短视频",
    }
    _CLASSICAL_SOURCE_KEYS = (
        "成语", "俗语", "谚语", "寓言", "《史记", "《庄子", "《韩非子",
        "《左传", "《战国策", "《孟子", "《论语", "《老子", "《道德经",
        "《礼记", "《汉书", "《三国", "《水浒", "《红楼梦", "《西游记",
        "《聊斋", "《吕氏春秋", "《淮南子", "《晏子", "《管子", "《荀子",
        "《资治通鉴", "《世说新语", "《伊索", "《安徒生", "《圣经",
        "古希腊", "民间俗语", "传统俗语",
    )
    _MODERN_LEXICON_KEYS = (
        "杀熟", "山寨", "塌房", "背锅", "内卷", "摆烂", "画饼",
        "PUA", "CPU", "KTV", "空耳",
    )

    def is_idiom_card(self, cid, card=None):
        """判定是否属于传统成语/俗语/古典原典词条卡（保留现代 4 字网络梗、影视/ACG、现实事件与经济学模型）。"""
        c = card or {}
        st = self.status(cid)
        src_type = (c.get("source_type") or "").strip()
        source = (c.get("source") or "").strip()
        name = (c.get("name") or "").strip()
        ctype = (c.get("type") or "").strip()

        if src_type in self._MODERN_KEEP_TYPES or ctype in ("L3长尾", "电影", "电视剧", "动画", "游戏"):
            return src_type in ("成语", "俗语", "公版俗语")
        if src_type in self._CLASSICAL_SOURCE_TYPES or any(
            k in src_type for k in ("成语", "俗语", "谚语", "古典", "典籍", "寓言", "正史", "公版")
        ):
            return True
        if any(k in source for k in self._CLASSICAL_SOURCE_KEYS):
            return True
        if st == "lexicon":
            if any(k in name for k in self._MODERN_LEXICON_KEYS):
                return False
            head = re.split(r"[（(·/：:\s]", name)[0]
            if re.fullmatch(r"[\u4e00-\u9fff]{3,4}", head) or "，" in head:
                return True
        return False

    def canonical_bridge(self, cid):
        return self.card_status.get(cid, {}).get("canonical_bridge", "") or ""

    def secondary_bridges(self, cid):
        canon = self.canonical_bridge(cid)
        mem = self.card_status.get(cid, {}).get("bridges_json_membership", []) or []
        return [b for b in mem if b != canon]

    def alias_text(self, cid):
        als = list(self.card_aliases.get(cid, []) or [])
        s = self.card_status.get(cid, {})
        for a in s.get("aliases", []) or []:
            if a not in als:
                als.append(a)
        return als

    def doc_text(self, card, cid=None):
        """卡检索文本 = 名称+application+event（保持 data.card_doc_text 语义）+ 别名/变体。"""
        from .data import card_doc_text
        txt = card_doc_text(card)
        extra = []
        if cid:
            extra += self.alias_text(cid)
        for v in card.get("variant", []) or []:
            if isinstance(v, str) and v:
                extra.append(v)
        if extra:
            seen = set()
            tail = [x for x in extra if not (x in seen or seen.add(x))]
            txt = txt + "。" + "。".join(tail)
        return txt

    # ---------- 桥 ----------
    def bridge_meta(self, bid):
        info = self.bridge_names.get(bid) or {}
        name = info.get("name", "") or ""
        one_line = info.get("one_line", "") or ""
        valid = (bool(bid) and not self.is_sentinel(bid)
                 and (not self.known_bridges or bid in self.known_bridges)
                 and bool(name) and bool(one_line))
        return {
            "id": bid,
            "name": name,
            "one_line": one_line,
            "level": info.get("level", "") or "",
            "active": info.get("active", True),
            "status": info.get("status", "active"),
            "valid": valid,
        }

    def is_sentinel(self, bid):
        bl = self.cfg.get("sentinel_blacklist", [])
        return (not bid) or (bid in bl) or (str(bid).upper() == "BOUND")

    def is_container(self, bid):
        """纯容器父桥（子桥完备后退居目录/解释层，不与叶桥同台抢分）。"""
        from .elements import CONTAINER_BRIDGES
        if not bid:
            return False
        if bid in CONTAINER_BRIDGES:
            return True
        info = self.bridge_names.get(bid) or {}
        return bool(info.get("container", False))

    def valid_bridge(self, bid):
        """正式桥输出校验：非哨兵/候选池、在 bridge_names 中、name/one_line 非空。"""
        if not bid or self.is_sentinel(bid):
            return False
        if self.known_bridges and bid not in self.known_bridges:
            return False
        info = self.bridge_names.get(bid) or {}
        if info.get("active") is False:
            return False
        if self.cfg.get("bridge_output", {}).get("require_name_one_line", True):
            if not (info.get("name") or "") or not (info.get("one_line") or ""):
                return False
        return True

    def competitor_bridge(self, bid):
        """可参与叶层检索竞争的正式桥（排除哨兵、未激活候选及纯容器父桥）。"""
        return self.valid_bridge(bid) and not self.is_container(bid)

    def representatives(self, bid, max_n=2):
        xs = list(self.reps.get(bid, []) or [])
        if not xs:
            d = self.reps_derived.get(bid) or {}
            xs = list(d.get("cards", []) or [])
        out = []
        for x in xs:
            cid = x.get("id") if isinstance(x, dict) else x
            if cid and cid not in out:
                out.append(cid)
            if len(out) >= max_n:
                break
        return out

    # ---------- 别名/同义扩展 ----------
    def _entries_for_labels(self, labels):
        out = []
        seen = set()
        for lb in labels:
            for idx in self.label_index.get(lb, []) or []:
                if idx not in seen and 0 <= idx < len(self.alias_entries):
                    seen.add(idx)
                    out.append(self.alias_entries[idx])
        return out

    def expand(self, text):
        """query expansion：召回别名 label（含句式模式）→ 追加典名/场景词到 query。

        返回 {"expanded": str, "hits": [...], "patterns": [...], "terms": [...]}
        仅做文本扩展，不改变事件/观点原句；无命中时 expanded == text。
        """
        acfg = self.cfg.get("alias_expansion", {})
        text = text or ""
        out = {"expanded": text, "hits": [], "patterns": [], "terms": []}
        if not acfg.get("enabled", True) or not text:
            return out
        hit_labels = []
        # 1) 直接命中别名 label（长词优先，避免子串重复计数）
        for lb in self._label_sorted:
            if lb and lb in text:
                if any(lb in h for h in hit_labels):
                    continue
                hit_labels.append(lb)
                if len(hit_labels) >= int(acfg.get("max_label_terms", 10)):
                    break
        # 2) 句式模式命中
        for rx, labels, note in self._patterns:
            if rx.search(text):
                for lb in labels:
                    if lb not in hit_labels:
                        hit_labels.append(lb)
                out["patterns"].append({"note": note, "labels": labels})
        entries = self._entries_for_labels(hit_labels)
        terms = []
        for e in entries:
            out["hits"].append({
                "label": e.get("raw_label", ""),
                "maps_to": e.get("maps_to", ""),
                "bridge": e.get("bridge_v3", ""),
                "resolved_card": e.get("resolved_card"),
                "map_type": e.get("map_type", ""),
                "provenance": e.get("provenance", ""),
                "needs_review": e.get("needs_review", False),
            })
            mt = (e.get("maps_to") or "").strip()
            if mt and mt not in ("无", "*") and mt not in terms:
                terms.append(mt)
        if acfg.get("append_scene_hint", True):
            for e in entries:
                sh = (e.get("scene_hint") or "").strip()
                if sh and sh not in terms:
                    terms.append(sh)
        terms = terms[: int(acfg.get("max_maps_to", 8))]
        out["terms"] = terms
        if terms:
            out["expanded"] = text + "；" + "；".join(terms)
        return out

    # ---------- 门 ----------
    def relevance_gate(self):
        return self.cfg.get("relevance_gate", {})

    def conflicts_for(self, cid):
        return [c for c in self.conflicts if c.get("card_id") == cid]
