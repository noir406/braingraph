# -*- coding: utf-8 -*-
"""检索与重排：M1 事件直查 / M2 观点化 / M4 软加权 / RRF / 可选 rerank。

v2（task-3 检索质量层）在 v1 基础上追加（不改已有方法签名/返回结构）：
  - 卡状态：active / lexicon(词条级) / deprecated(弃用) / pending(待补)，弃用卡降权并标 status，
    `layer="reactivate"` 可取再激活信号层；
  - 卡→桥闭合：top 卡的 canonical_bridge 补进桥列表（修 #7「N24 命中但 B7 不在桥列表」）；
  - 桥→代表卡：桥命中后注入 root_cards_45 代表卡并加分（修 #12 长 view 短词/俗语召回）；
  - 别名/同义扩展：data/alias_map.json 接入 query expansion（修 #6 别名表未接入）；
  - 词法通道：char bigram BM25 与向量融合（修 #12 长 view）；
  - relevance gate：低分尾巴不塞（修 #8）；
  - 桥输出校验：BOUND 哨兵 / 候选池 / 空 name+one_line 不进桥列表（修 #2/#11）；
  - score_type / rank_reason / fit_reason 输出（修 #10/#13）。
所有新行为由 abstract_map/data/retrieval_quality.json 控制，置 false 可单独回滚。
"""
import numpy as np
from .data import card_doc_text
from .elements import (
    extract, time_gate, cond_gate, soft_score, sense_members,
    card_delta_scores, resolve_card_reading, FAMILY as FAMILY_BRIDGES,
)
from .embedder import Embedder, Reranker
from .quality import Quality, LexicalIndex, tokenize

MODES = ("m1", "m2", "m4", "rrf")
GATED = -1e6


def _z(a):
    a = np.asarray(a, dtype=np.float32)
    return (a - a.mean()) / (a.std() + 1e-9)


def _cfg_num(cfg, section, key, default, cast=float):
    """读配置数值，保留显式 0（不要用 `x or default` 吞掉 0）。"""
    raw = cfg.get(section, key, default=default)
    if raw is None:
        return default
    try:
        return cast(raw)
    except (TypeError, ValueError):
        return default


class Retriever:
    def __init__(self, cfg, cards, bridges):
        self.cfg = cfg
        self.cards = cards
        self.bridges = bridges
        # 桥链与马尔可夫转移图：同时读取 bridge_chains.json（主源）与历史 bridge_derives.json
        import json as _json, os as _os
        self.derives = {}
        self.markov_transitions = {}
        self.markov_meta = {}
        self._edge_vecs = None
        self._edge_texts = None
        self._last_chain_expanded = set()
        data_dir = _os.path.dirname(bridges.path)
        dp = _os.path.join(data_dir, "bridge_derives.json")
        if _os.path.exists(dp):
            with open(dp, encoding="utf-8") as _f:
                for e in _json.load(_f).get("edges", []):
                    self.derives.setdefault(e["from"], []).append(e["to"])
        cp = _os.path.join(data_dir, "bridge_chains.json")
        min_prob = _cfg_num(cfg, "retrieval", "chain_expand_min_prob", 0.45)
        min_cnt = _cfg_num(cfg, "retrieval", "chain_expand_min_count", 2, int)
        if _os.path.exists(cp):
            with open(cp, encoding="utf-8") as _f:
                cdoc = _json.load(_f)
            for ch in cdoc.get("chains", []):
                if ch.get("status") == "active":
                    for e in ch.get("edges", []):
                        u, v = e.get("from"), e.get("to")
                        if u and v and v not in self.derives.get(u, []):
                            self.derives.setdefault(u, []).append(v)
            mg = cdoc.get("markov_graph") or {}
            self.markov_meta = {k: mg.get(k) for k in ("version", "source_episode_count", "active_source_bridges", "total_directed_edges")}
            self.markov_transitions = mg.get("transitions") or {}
            for u, edges in self.markov_transitions.items():
                for edge in edges:
                    v = edge.get("to")
                    if (v and float(edge.get("prob", 0.0)) >= min_prob
                            and int(edge.get("count", 0)) >= min_cnt
                            and v not in self.derives.get(u, [])):
                        self.derives.setdefault(u, []).append(v)
        self.use_element_gate = bool(cfg.get("retrieval", "route_element_gate", default=True))
        self.suppress_family = bool(cfg.get("retrieval", "route_family_suppress", default=True))
        self.soft_w = _cfg_num(cfg, "retrieval", "route_soft_weight", 0.08)
        self.field_select = bool(cfg.get("retrieval", "field_select", default=True))
        self.sense_bonus = _cfg_num(cfg, "retrieval", "sense_bonus", 0.06)
        self.embedder = Embedder(cfg.get("models", "embedder"), cfg.get("device", "cpu"))
        rr_cfg = cfg.get("rerank") or {}
        self.reranker = None
        self.rr_cfg = rr_cfg
        if rr_cfg.get("enabled"):
            self.reranker = Reranker(cfg.get("models", "reranker"), cfg.get("device", "cpu"))
        # ---- 检索质量层（task-3） ----
        self.quality = Quality(cfg, bridges_path=bridges.path)
        self.qcfg = self.quality.cfg
        self._ready = False

    # ---------- 向量 ----------
    def _ensure(self):
        if self._ready:
            return
        # 检索文本 = 名称+application+event+别名/变体（别名接入检索：#6）
        self.doc_texts = [self.quality.doc_text(self.cards.get(cid), cid) for cid in self.cards.order]
        self.doc_vecs = self.embedder.encode(self.doc_texts)
        self.bridge_vecs = self.embedder.encode(self.bridges.texts())
        # 可选：桥向量改用成员卡质心（vector_source=card_centroid）
        # 只对显式声明的桥生效；默认仍用文本向量，避免改变全库行为。
        card_pos = {cid: i for i, cid in enumerate(self.cards.order)}
        for bi, bid in enumerate(self.bridges.order):
            if self.bridges.items.get(bid, {}).get("vector_source") != "card_centroid":
                continue
            idxs = [card_pos[c] for c in self.bridges.items[bid].get("members", []) if c in card_pos]
            if not idxs:
                continue
            v = self.doc_vecs[idxs].mean(axis=0)
            v = v / (np.linalg.norm(v) + 1e-9)
            self.bridge_vecs[bi] = v
        # 字段向量（结构改良：观点类型 → 表征选择）
        apps = [str(self.cards.get(cid).get("application", "") or "") for cid in self.cards.order]
        iros = [str(self.cards.get(cid).get("irony_slot", "") or "") for cid in self.cards.order]
        self.field_app = self.embedder.encode(apps)
        self.field_irony = self.embedder.encode(iros)
        # 桥合法性（BOUND/候选池/空字段过滤，#2/#11）
        self.valid_mask = np.array([self.quality.valid_bridge(b) for b in self.bridges.order], dtype=bool)
        # 词法通道（#12）
        lc = self.qcfg.get("lexical", {})
        self.lex = LexicalIndex(self.doc_texts, n=int(lc.get("ngram", 2))) if lc.get("enabled", True) else None
        # 状态罚分向量
        self._status_pen = np.array([self.quality.penalty(cid) for cid in self.cards.order], dtype=np.float32)
        self._ready = True

    def _ensure_reranker(self):
        """rerank=True 时按需创建；默认 config 未启用时也能显式工作。"""
        if self.reranker is None:
            self.reranker = Reranker(self.cfg.get("models", "reranker"),
                                     self.cfg.get("device", "cpu"))
        return self.reranker

    def _view_channel(self, vv, qtext):
        """结构改良：当下“命名覆盖”类观点用 application+irony 字段向量；其余用整卡向量。"""
        if self.field_select and qtext:
            vf = extract(qtext)
            if ("命名覆盖" in vf["acts"]) and vf["time"] != "事后":
                return (0.6 * (self.field_app @ vv) + 0.4 * (self.field_irony @ vv)).astype(np.float32)
        return self.doc_vecs @ vv

    def reload(self):
        self.cards.load()
        self.bridges.__init__(self.bridges.path)
        self.quality = Quality(self.cfg, bridges_path=self.bridges.path)
        self.qcfg = self.quality.cfg
        self._ready = False

    # ---------- 对外质量接口（service-fixer 接口层依赖，稳定） ----------
    def status_of(self, cid):
        """卡状态：{status: active/deprecated/lexicon/pending, status_cn, verdict, level_target,
        canonical_bridge, family_bridge, weight, reactivate, retrievable, ...}"""
        return self.quality.status_info(cid)

    def card_weight(self, cid):
        """状态权重（active 1.0 / pending 0.95 / lexicon 0.92 / deprecated 0.55）。"""
        return self.quality.weight(cid)

    def canonical_bridge(self, cid):
        return self.quality.canonical_bridge(cid)

    def bridge_meta(self, bid):
        return self.quality.bridge_meta(bid)

    def quality_conflicts(self, cid=None):
        return self.quality.conflicts_for(cid) if cid else self.quality.conflicts

    # ---------- 查询扩展 / 编码 ----------
    def _expand(self, text):
        return self.quality.expand(text or "")

    def _expansion_weight(self, text, exp):
        acfg = self.qcfg.get("alias_expansion", {})
        w = float(acfg.get("expanded_channel_weight", 0.45)) if acfg.get("expanded_channel_weight") is not None else 0.45
        short_n = int(acfg.get("short_query_chars", 0)) if acfg.get("short_query_chars") is not None else 0
        if exp and exp.get("terms") and short_n and len((text or "").strip()) <= short_n:
            w = float(acfg.get("short_query_weight", w)) if acfg.get("short_query_weight") is not None else w
        return w

    def _encode(self, text, expanded_text=None, query=False, weight=None):
        """原句与扩展句向量加权混合（默认 0.55 原句 / 0.45 扩展句；短查询标签命中升到 0.70）。"""
        acfg = self.qcfg.get("alias_expansion", {})
        raw = self.embedder.encode(text or "", query=query)[0]
        if not expanded_text or expanded_text == text or not acfg.get("enabled", True):
            return raw
        w = (float(acfg.get("expanded_channel_weight", 0.45)) if acfg.get("expanded_channel_weight") is not None else 0.45) if weight is None else float(weight)
        if w <= 0:
            return raw
        exp = self.embedder.encode(expanded_text, query=query)[0]
        v = (1.0 - w) * raw + w * exp
        nrm = float(np.linalg.norm(v))
        return v / nrm if nrm > 0 else v

    # ---------- 桥路由（粗召回 + 要素门 + 家族抑制 + 分差截断 + 桥链扩展）----------
    def _chain_expand(self, ids, hops):
        seen = set(ids)
        expanded = set()
        frontier = ids[:2]
        for _ in range(hops):
            nxt = []
            for b in frontier:
                for nb in self.derives.get(b, []):
                    if nb not in seen and self.quality.valid_bridge(nb) and not self._is_container_bridge(nb):
                        seen.add(nb)
                        expanded.add(nb)
                        ids.append(nb)
                        nxt.append(nb)
            frontier = nxt
            if not frontier:
                break
        self._last_chain_expanded = expanded
        return ids

    def _is_container_bridge(self, bid):
        if bid in FAMILY_BRIDGES:
            return True
        fn = getattr(self.quality, "is_container", None)
        return bool(fn(bid)) if callable(fn) else False

    def _route_bridges(self, qvec, qtext=None):
        sims = self.bridge_vecs @ qvec
        gap = _cfg_num(self.cfg, "retrieval", "route_gap_cut", 0.06)
        mx = _cfg_num(self.cfg, "retrieval", "route_max", 4, int)
        hops = _cfg_num(self.cfg, "retrieval", "route_chain_hops", 2, int)
        if qtext and self.use_element_gate:
            vf = extract(qtext)
            order = list(np.argsort(-sims))[:16]
            cand = [i for i in order if self.valid_mask[i] and time_gate(self.bridges.order[i], vf)
                    and self.bridges.active.get(self.bridges.order[i], True)]
            if self.suppress_family:
                cand = [i for i in cand if not self._is_container_bridge(self.bridges.order[i])]
            scored = []
            for i in cand:
                b = self.bridges.order[i]
                if not cond_gate(b, vf):
                    continue
                scored.append((float(sims[i]) + self.soft_w * soft_score(b, vf), i))
            scored.sort(key=lambda x: -x[0])
            if scored:
                top = scored[0][0]
                routed = []
                for s, i in scored:
                    if len(routed) >= mx:
                        break
                    if top - s > gap:
                        break
                    routed.append(i)
                if not routed:
                    routed = [scored[0][1]]
                ids = self._chain_expand([self.bridges.order[i] for i in routed], hops)
                return ids, sims
            # 有 qtext 且启用要素门：全部条件失败时不再静默回退 dense。
            # 卡排序仍会跑，但没有桥加分；返回空路由，调用方可据此返回 no_fit/少结果。
            return [], sims
        # 无 qtext 或未启用要素门：纯 dense 路径（过滤非法桥及已退赛容器父桥）
        idx = [i for i in np.argsort(-sims)
               if self.valid_mask[i]
               and (not self.suppress_family or not self._is_container_bridge(self.bridges.order[i]))]
        routed = [idx[0]]
        for i in idx[1:]:
            if len(routed) >= mx:
                break
            if not self.bridges.active.get(self.bridges.order[i], True):
                continue
            if float(sims[routed[0]] - sims[i]) > gap:
                break
            routed.append(i)
        ids = self._chain_expand([self.bridges.order[i] for i in routed], hops)
        return ids, sims

    def _sense_bonus(self, qtext, routed):
        b = np.zeros(len(self.cards), dtype=np.float32)
        ids = sense_members(routed, qtext)
        if not ids:
            return b
        for i, cid in enumerate(self.cards.order):
            if cid in ids:
                b[i] += self.sense_bonus
        return b

    def _bonus(self, routed_ids, weight, weights=None):
        bonus = np.zeros(len(self.cards), dtype=np.float32)
        if not weight:
            return bonus
        id_index = {cid: i for i, cid in enumerate(self.cards.order)}
        lw = self.cfg.get("retrieval", "route_bonus_level", default={}) or {}
        levels = dict(zip(self.bridges.order, self.bridges.levels()))
        for rank, b in enumerate(routed_ids):
            if b not in self.bridges.items:
                continue
            f = float(lw.get(levels.get(b, "关系互动"), 1.0))
            rw = float(weights[rank]) if weights else 1.0
            for cid in self.bridges.members(b):
                if cid in id_index:
                    bonus[id_index[cid]] += weight * f * rw
        return bonus

    # ---------- 质量层：卡→桥闭合 / 桥→代表卡 ----------
    def _card_bridge_closure(self, routed, s):
        ccfg = self.qcfg.get("card_bridge_closure", {})
        out = {"closure": [], "via_card": {}}
        if not ccfg.get("enabled", True):
            return routed, out
        topn = int(ccfg.get("from_top_cards", 6)) if ccfg.get("from_top_cards") is not None else 6
        maxc = int(ccfg.get("max_closure", 4)) if ccfg.get("max_closure") is not None else 4
        seen = set(routed)
        closure = []
        for i in np.argsort(-s)[:topn]:
            cid = self.cards.order[int(i)]
            cb = self.quality.canonical_bridge(cid)
            # 路由阶段抑制的家族/容器桥，不能从“卡→桥闭合”再塞回来；
            # 否则容器资格前后不一致（RANK-002）。
            if self.suppress_family and self._is_container_bridge(cb):
                continue
            if not cb or cb in seen or not self.quality.valid_bridge(cb):
                continue
            seen.add(cb)
            closure.append({"id": cb, "via_card": cid, "card_score": round(float(s[int(i)]), 4)})
            out["via_card"][cid] = cb
            if len(closure) >= maxc:
                break
        out["closure"] = closure
        return routed + [c["id"] for c in closure], out

    def _rep_bonus(self, routed, s):
        rcfg = self.qcfg.get("bridge_representatives", {})
        boost = np.zeros(len(self.cards), dtype=np.float32)
        info = {}
        if not rcfg.get("enabled", True):
            return boost, info
        per = int(rcfg.get("max_rep_per_bridge", 2)) if rcfg.get("max_rep_per_bridge") is not None else 2
        w = float(rcfg.get("bonus", 0.10)) if rcfg.get("bonus") is not None else 0.10
        idx = {cid: i for i, cid in enumerate(self.cards.order)}
        for rank, b in enumerate(routed):
            reps = [cid for cid in self.quality.representatives(b, per) if cid in idx]
            if not reps:
                continue
            reps.sort(key=lambda cid: -float(s[idx[cid]]))
            for j, cid in enumerate(reps):
                boost[idx[cid]] += w * (0.8 ** rank) * (0.7 ** j)
                info.setdefault(cid, []).append(b)
        return boost, info

    def _apply_gate(self, s, s_event, s_view, mode):
        gcfg = self.qcfg.get("relevance_gate", {})
        meta = {"enabled": False, "gated": [], "kept": len(s)}
        if not gcfg.get("enabled", True) or mode != "m4":
            return s, meta
        qcfg_gate = self.qcfg.get("relevance_gate", {})
        delta = float(qcfg_gate.get("delta", 1.0)) if qcfg_gate.get("delta") is not None else 1.0
        min_keep = int(qcfg_gate.get("min_keep", 3)) if qcfg_gate.get("min_keep") is not None else 3
        min_cos = float(qcfg_gate.get("min_abs_cos", 0.0)) if qcfg_gate.get("min_abs_cos") is not None else 0.0
        cos_max = s_event if s_view is None else np.maximum(s_event, s_view)
        order = np.argsort(-s)
        best = float(s[order[0]]) if len(order) else 0.0
        gated = []
        for rank, i in enumerate(order):
            reason = None
            # 绝对低相关：前三名也要过，不能因为名次高就免检。
            if min_cos > 0 and float(cos_max[i]) < min_cos:
                reason = "abs_cos<%s" % min_cos
            # 分差门：只在 min_keep 之后生效，保留头部语义。
            elif rank >= min_keep and best - float(s[i]) > delta:
                reason = "score_gap>%s" % delta
            if reason:
                cid = self.cards.order[int(i)]
                gated.append({"id": cid, "score": round(float(s[i]), 4),
                              "raw_cos": round(float(cos_max[i]), 4), "reason": reason})
                s[i] = GATED
        meta = {"enabled": True, "delta": delta, "min_keep": min_keep,
                "min_abs_cos": min_cos, "gated": gated,
                "excluded": [{"id": g["id"], "why": g["reason"], "score": g["score"]} for g in gated],
                "min_score": round(best - delta, 4),
                "allowed_ids": [self.cards.order[int(i)] for i in np.argsort(-s) if s[int(i)] > GATED / 2],
                "kept": int((s > GATED / 2).sum())}
        return s, meta

    # ---------- 打分 ----------
    def scores(self, event, view=None, mode="m4"):
        self._ensure()
        w = self.cfg.get("weights") or {}
        w_event = float(w.get("event", 1.0)) if w.get("event") is not None else 1.0
        w_view = float(w.get("view", 1.0)) if w.get("view") is not None else 1.0
        w_bonus = float(w.get("bridge_bonus", 0.15)) if w.get("bridge_bonus") is not None else 0.15
        view_text = str(view).strip() if view is not None else ""
        has_view = bool(view_text)
        # 别名/同义扩展（#6）
        exp_e = self._expand(event)
        ev = self._encode(event, exp_e["expanded"], query=False,
                          weight=self._expansion_weight(event, exp_e))
        s_event = self.doc_vecs @ ev
        expansion = {"event": exp_e}
        if has_view:
            exp_v = self._expand(view_text)
            expansion["view"] = exp_v
            vv = self._encode(view_text, exp_v["expanded"], query=True,
                              weight=self._expansion_weight(view_text, exp_v))
            s_view = self._view_channel(vv, view_text)
            routed, bsims = self._route_bridges(vv, exp_v["expanded"])
            lex_text = exp_v["expanded"] or view_text
        else:
            vv = None
            s_view = None
            routed, bsims = self._route_bridges(ev, exp_e["expanded"])
            lex_text = exp_e["expanded"] or (event or "")
        score_type = {"m1": "cosine_event", "m2": "cosine_view",
                      "m4": "m4_zscore(event+view+lex)", "rrf": "rrf"}.get(mode, mode)
        if mode == "m4" and not has_view:
            score_type = "m4_event_only_cosine"
        channel = {
            "event": s_event, "view": s_view, "routed": routed,
            # 查询向量：供上层做「按查询选卡主桥」等 query-conditioned 决策。
            "query_vec": (vv if has_view else ev),
            "score_type": score_type,
            "alias_expansion": expansion,
            "routed_detail": [],
            # 接口层可直接消费：allowed_ids=通过 gate 的卡（按分数降序）；无 gate 时 None=不过滤
            "gate": {"enabled": False, "allowed_ids": None, "min_score": None,
                     "excluded": [], "gated": [], "kept": len(self.cards)},
            "quality_layer": True,
        }
        bridge_sims = {self.bridges.order[int(i)]: float(bsims[int(i)])
                       for i in range(len(self.bridges.order))}
        channel["bridge_sims"] = bridge_sims
        channel["bridge_output_excluded"] = [
            {"id": b, "reason": "sentinel_or_invalid"}
            for b in routed if not self.quality.valid_bridge(b)
        ]
        routed = [b for b in routed if self.quality.valid_bridge(b)]
        channel["routed"] = routed
        if mode in ("m1", "m2") or not has_view:
            s_out = s_event.copy() if (mode == "m1" or not has_view) else s_view.copy()
            s_out = s_out + card_delta_scores(self.cards.order, view_text if has_view else (event or ""), scale=0.06)
            channel["routed_detail"] = [
                {"id": b, "score": round(bridge_sims.get(b, 0.0), 4),
                 "score_type": "markov_chain_expand" if b in self._last_chain_expanded else "bridge_cosine",
                 "source": "markov_chain" if b in self._last_chain_expanded else "route",
                 "via_card": None,
                 "rank_reason": "markov_chain_expand" if b in self._last_chain_expanded else "route"} for b in routed]
            return s_out, channel
        if mode == "rrf":
            k = _cfg_num(self.cfg, "retrieval", "rrf_k", 60, int)
            r1 = np.argsort(-s_event)
            r2 = np.argsort(-s_view)
            rrf = np.zeros(len(self.cards), dtype=np.float32)
            for rank, i in enumerate(r1):
                rrf[i] += 1.0 / (k + rank + 1)
            for rank, i in enumerate(r2):
                rrf[i] += 1.0 / (k + rank + 1)
            channel["routed_detail"] = [
                {"id": b, "score": round(bridge_sims.get(b, 0.0), 4),
                 "score_type": "markov_chain_expand" if b in self._last_chain_expanded else "bridge_cosine",
                 "source": "markov_chain" if b in self._last_chain_expanded else "route",
                 "via_card": None,
                 "rank_reason": "markov_chain_expand" if b in self._last_chain_expanded else "route"} for b in routed]
            return rrf, channel
        # m4 软加权（路由桥加分按排名衰减；链扩展桥温和加权 0.30 防喧宾夺主）
        decay = _cfg_num(self.cfg, "retrieval", "route_bonus_decay", 0.65)
        rw = [(decay ** i) * (0.30 if routed[i] in self._last_chain_expanded else 1.0) for i in range(len(routed))]
        s = w_event * _z(s_event) + w_view * _z(s_view)
        # 词法通道（#12 长 view 短词/俗语）
        lc = self.qcfg.get("lexical", {})
        lc_weight = float(lc.get("weight", 0)) if lc.get("weight") is not None else 0.0
        if self.lex is not None and lc_weight != 0:
            s_lex = np.asarray(self.lex.score(lex_text), dtype=np.float32)
            s = s + lc_weight * _z(s_lex)
            channel["lexical"] = {"enabled": True, "weight": float(lc["weight"])}
        else:
            channel["lexical"] = {"enabled": False}
        s = (s + self._bonus(routed, w_bonus, rw) + self._sense_bonus(view, routed)
             + card_delta_scores(self.cards.order, f"{event or ''} {view_text}", scale=0.35))
        # 状态罚分（#5/#7/#19）：弃用 > 词条级 > 待补
        channel["status_penalty_applied"] = True
        s = s + self._status_pen
        # 再激活信号层候选（弃用卡按罚分前分数记录，供 layer="reactivate"）
        pre_pen = s - self._status_pen
        dep_idx = [i for i, cid in enumerate(self.cards.order) if self.quality.is_deprecated(cid)]
        pre_order = np.argsort(-pre_pen)
        rank_map = {int(i): r + 1 for r, i in enumerate(pre_order)}
        dep_sorted = sorted(dep_idx, key=lambda i: -float(pre_pen[i]))[:5]
        channel["reactivate"] = [{"id": self.cards.order[i], "score_pre_penalty": round(float(pre_pen[i]), 4),
                                  "rank_in_all": rank_map.get(int(i))}
                                 for i in dep_sorted]
        # 卡→桥闭合（#7）
        routed, closure = self._card_bridge_closure(routed, s)
        channel["routed"] = routed
        channel["card_closure"] = closure["closure"]
        if closure["closure"]:
            cw = [decay ** (len(rw) + i) * 0.6 for i in range(len(closure["closure"]))]
            s = s + self._bonus([c["id"] for c in closure["closure"]], w_bonus, cw)
        # 桥→代表卡（#12）
        rep_boost, rep_info = self._rep_bonus(routed, s)
        if rep_boost.any():
            s = s + rep_boost
        channel["representative_cards"] = rep_info
        # relevance gate（#8）
        s, gate_meta = self._apply_gate(s, s_event, s_view, mode)
        channel["gate"] = gate_meta
        closure_map = {c["id"]: c for c in closure["closure"]}
        detail = []
        for b in routed:
            if b in closure_map:
                detail.append({"id": b, "score": closure_map[b]["card_score"],
                               "score_type": "card_bridge_closure", "source": "card_closure",
                               "via_card": closure_map[b]["via_card"],
                               "rank_reason": "top_card_bridge_closure"})
            else:
                is_mc = b in self._last_chain_expanded
                detail.append({"id": b, "score": round(bridge_sims.get(b, 0.0), 4),
                               "score_type": "markov_chain_expand" if is_mc else "bridge_cosine",
                               "source": "markov_chain" if is_mc else "route",
                               "via_card": None,
                               "rank_reason": "markov_chain_expand" if is_mc else "route"})
        channel["routed_detail"] = detail
        return s, channel

    # ---------- 单条结果构造 ----------
    def _fit_reason(self, cid, qtext):
        if not qtext:
            return ""
        q = set(tokenize(qtext, 2))
        doc = set(tokenize(self.doc_texts[self.cards.order.index(cid)], 2))
        hits = [t for t in q if t in doc and len(t) >= 2]
        if not hits:
            return ""
        hits.sort(key=lambda t: (-len(t), t))
        return "命中词：" + "、".join(hits[:4])

    def _rank_reason(self, cid, rank, channels):
        reasons = []
        st = self.quality.status(cid)
        if st == "deprecated":
            reasons.append("deprecated_reactivation_signal")
        if st == "lexicon":
            cb = self.quality.canonical_bridge(cid)
            if cb in (channels.get("routed") or []):
                reasons.append("lexicon_card_parent_bridge_in_list")
            else:
                reasons.append("lexicon_card")
        if cid in (channels.get("representative_cards") or {}):
            reasons.append("bridge_representative:" + "/".join(channels["representative_cards"][cid]))
        if any(c.get("via_card") == cid for c in channels.get("card_closure") or []):
            reasons.append("card_bridge_closure")
        _mk = self.qcfg.get("relevance_gate", {}).get("min_keep", 3)
        if rank < (int(_mk) if _mk is not None else 3):
            reasons.insert(0, "top_score")
        if not reasons:
            reasons.append("score")
        return reasons[0], reasons

    def _should_exclude_idioms(self, exclude_idioms):
        if exclude_idioms is not None:
            return bool(exclude_idioms)
        return bool((self.qcfg.get("idiom_filter") or {}).get("enabled", False))

    def _build_items(self, s, channels, event, view, mode, topk, layer="main", rerank=None, exclude_idioms=None):
        order = np.argsort(-s)
        cand_ids = [self.cards.order[int(i)] for i in order if s[int(i)] > GATED / 2]
        dep_cfg = self.qcfg.get("deprecated", {})
        if layer == "reactivate":
            out = []
            for r in (channels.get("reactivate") or [])[: int(topk)]:
                cid = r["id"]
                card = self.cards.get(cid)
                info = self.quality.status_info(cid)
                out.append({
                    "id": cid, "name": card.get("name", ""),
                    "score": r["score_pre_penalty"], "score_type": "reactivation_signal",
                    "status": info["status"], "status_cn": info.get("status_cn", ""),
                    "verdict": info.get("verdict", ""), "level_target": info.get("level_target", ""),
                    "reactivate": True, "weight": info.get("weight", 1.0),
                    "bridges": self.bridges.of(cid), "bridge": self.quality.canonical_bridge(cid),
                    "rank_reason": "deprecated_reactivation_layer",
                    "rank_reasons": ["deprecated_reactivation_layer"],
                    "fit_reason": self._fit_reason(cid, view or event),
                    "source": card.get("_source", ""),
                    "application": card.get("application", ""),
                    "rerank_score": None,
                })
            return out
        if layer == "main" and dep_cfg.get("mode") == "hidden" and not dep_cfg.get("main_keep", False):
            cand_ids = [cid for cid in cand_ids if not self.quality.is_deprecated(cid)]
        if layer == "main" and self._should_exclude_idioms(exclude_idioms):
            cand_ids = [cid for cid in cand_ids if not self.quality.is_idiom_card(cid, self.cards.get(cid))]
        cand_ids = cand_ids[: max(topk, 10)]
        use_rr = rerank if rerank is not None else bool(self.rr_cfg.get("enabled"))
        rerank_scores = {}
        if use_rr:
            # rerank=True 时显式创建（默认 config 未启用也能工作）；失败则抛错，不静默跳过。
            rr_model = self._ensure_reranker()
            qtext = view or event
            n_rr = int(self.rr_cfg.get("candidates", 10)) if self.rr_cfg.get("candidates") is not None else 10
            head_orig = cand_ids[:n_rr]
            docs = [self.doc_texts[self.cards.order.index(cid)] for cid in head_orig]
            ce = rr_model.scores(qtext, docs)
            ce_order = np.argsort(-ce)
            # CE 分数按原始 head 的索引绑定，再重排；不能重排后用新顺序读旧 ce。
            rerank_scores = {head_orig[i]: float(ce[i]) for i in ce_order}
            head = [head_orig[i] for i in ce_order]
            cand_ids = head + cand_ids[n_rr:]
        out = []
        q_combo = f"{event or ''} {view or ''}".strip()
        for rank, cid in enumerate(cand_ids[:topk]):
            card = self.cards.get(cid)
            info = self.quality.status_info(cid)
            rr, rrs = self._rank_reason(cid, rank, channels)
            active_rd = resolve_card_reading(cid, q_combo)
            item = {
                "id": cid, "name": card.get("name", ""),
                "score": float(s[self.cards.order.index(cid)]),
                "score_type": channels.get("score_type", mode),
                "status": info["status"], "status_cn": info.get("status_cn", ""),
                "verdict": info.get("verdict", ""), "level_target": info.get("level_target", ""),
                "reactivate": info.get("status") == "deprecated",
                "weight": info.get("weight", 1.0),
                "rerank_score": rerank_scores.get(cid),
                "bridges": self.bridges.of(cid),
                "bridge": self.quality.canonical_bridge(cid),
                "rank_reason": rr, "rank_reasons": rrs,
                "fit_reason": self._fit_reason(cid, view or event),
                "source": card.get("_source", ""),
                "application": card.get("application", ""),
            }
            if active_rd:
                item["active_reading"] = active_rd
            out.append(item)
        return out

    # ---------- 搜索 ----------
    def search(self, event, view=None, mode="m4", topk=None, rerank=None, layer="main", exclude_idioms=None):
        topk = int(topk or self.cfg.get("retrieval", "topk", default=10) or 10)
        s, channels = self.scores(event, view, mode)
        return self._build_items(
            s, channels, event, view, mode, topk,
            layer=layer, rerank=rerank, exclude_idioms=exclude_idioms,
        )

    # ---------- 解释接口（不改变既有调用方） ----------
    def explain(self, event, view=None, mode="m4", topk=5, layer="main"):
        """一次给出：桥列表（含来源/分数/非法桥排除）+ 卡列表（status/rank_reason/fit_reason）+ gate 诊断。"""
        s, channels = self.scores(event, view, mode)
        cards = self._build_items(s, channels, event, view, mode, topk, layer=layer)
        bridge_items = []
        excluded_bridges = list(channels.get("bridge_output_excluded") or [])
        for d in channels.get("routed_detail") or []:
            bid = d["id"]
            meta = self.quality.bridge_meta(bid)
            if not meta["valid"]:
                excluded_bridges.append({"id": bid, "reason": "sentinel_or_invalid"})
                continue
            bridge_items.append({
                "id": bid, "name": meta["name"], "one_line": meta["one_line"],
                "level": meta["level"], "score": d.get("score"),
                "score_type": d.get("score_type"),
                "source": d.get("source"), "via_card": d.get("via_card"),
                "rank_reason": d.get("rank_reason"), "candidate": False,
            })
        # 弃用卡诊断（#5/#16：区分低分/弃用/过滤）
        excluded_cards = []
        gate = channels.get("gate") or {}
        for g in gate.get("gated", []):
            excluded_cards.append({"id": g["id"], "reason": "relevance_gate:" + g["reason"],
                                   "score": g["score"]})
        shown = {c["id"] for c in cards}
        for cid in [x["id"] for x in (channels.get("reactivate") or [])]:
            if cid not in shown:
                excluded_cards.append({"id": cid, "reason": "deprecated_card(降权/未进前列)",
                                       "status": "deprecated"})
        return {
            "version": "retrieval-quality-1.0",
            "mode": mode, "layer": layer,
            "score_type": channels.get("score_type"),
            "query": {"event": event, "view": view},
            "expanded": channels.get("alias_expansion"),
            "bridges": bridge_items,
            "excluded_bridges": excluded_bridges,
            "cards": cards,
            "excluded_cards": excluded_cards,
            "gate": gate,
            "card_closure": channels.get("card_closure"),
            "reactivate": channels.get("reactivate"),
            "lexical": channels.get("lexical"),
            "next_hops": self.predict_next_hops(
                [b["id"] for b in bridge_items[:3]],
                query_vec=channels.get("query_vec"),
                topk=3,
                hops=1,
            ),
        }

    # ---------- 马尔可夫链下一跳推演（支持条件转移 P(B_{t+1} | B_t, Δ) 与无环路径追踪） ----------
    _EDGE_TYPE_CUES = {
        "remediation": "修复 破局 激励相容 规则重构 绑定自利 制度设计",
        "deterioration": "恶化 崩坏 甩锅 替罪羊 责任撤离 敷衍 失控",
        "retaliation": "反制 报复 逼宫 停摆 投诉 要挟 瘫痪 寻租",
        "narrative": "叙事 包装 宣称 恩情 格局 威能 话语 美化 人格化",
        "same_structure": "同构 对价 契约 等价 交换结构",
    }

    def _ensure_edge_vecs(self):
        """惰性编码马尔可夫有向边文本（trigger + operators + edge_type + 目标桥语义），用于条件转移 Δ 匹配。"""
        if self._edge_vecs is not None:
            return
        keys, texts = [], []
        for u, edges in self.markov_transitions.items():
            for edge in edges:
                v = edge.get("to")
                if not v:
                    continue
                meta_v = self.quality.bridge_meta(v)
                et = (edge.get("edge_type") or "").strip()
                trig = (edge.get("trigger") or "").strip()
                ops = " ".join(str(x) for x in (edge.get("operators") or []) if x)
                cue = self._EDGE_TYPE_CUES.get(et, "")
                parts = [p for p in (trig, ops, cue, meta_v.get("name", v), meta_v.get("one_line", "")) if p]
                txt = " | ".join(parts)
                keys.append((u, v))
                texts.append(txt)
        self._edge_vecs = {}
        self._edge_texts = {}
        if texts:
            vecs = self.embedder.encode(texts, query=False)
            for (u, v), vec, txt in zip(keys, vecs, texts):
                self._edge_vecs[(u, v)] = vec
                self._edge_texts[(u, v)] = txt

    def _edge_cond_scores(self, u, valid_edges, hop_trigger):
        """计算起点 u 的各条有效出边与外部触发条件 Δ 的匹配得分。"""
        self._ensure_edge_vecs()
        tvec = self.embedder.encode(hop_trigger, query=True)[0]
        t_toks = set(tokenize(hop_trigger))
        raw_scores = []
        for edge in valid_edges:
            v = edge["to"]
            evec = self._edge_vecs.get((u, v))
            sim = float(np.dot(evec, tvec)) if evec is not None else 0.0
            e_toks = set(tokenize(self._edge_texts.get((u, v), "")))
            lex = (len(t_toks & e_toks) / max(len(t_toks), 1)) if t_toks and e_toks else 0.0
            raw_scores.append(sim + 0.18 * lex)
        return raw_scores

    def predict_next_hops(
        self,
        source_bridges,
        query_vec=None,
        topk=3,
        hops=1,
        priors=None,
        trigger=None,
        cond_temp=0.08,
        prevent_cycles=True,
        exclude_idioms=None,
    ):
        """给定当前命中的桥序列，沿马尔可夫有向转移矩阵 P(B_{t+1}|B_t, Δ) 推演后续演化桥并召回对应代表梗。

        - trigger=None: 退化为无条件静态转移 P(B_{t+1}|B_t)（向后兼容）；
        - trigger="Δ" 或 ["Δ1", "Δ2", ...]: 按跳条件重加权各条出边，支持反事实分支切换与状态滚动多跳。
        """
        self._ensure()
        if not source_bridges or not self.markov_transitions:
            return []
        valid_srcs = [b for b in dict.fromkeys(source_bridges) if b in self.markov_transitions]
        if not valid_srcs:
            return []
        if priors and len(priors) == len(valid_srcs):
            tot_p = sum(max(float(x), 1e-6) for x in priors)
            dist = {b: max(float(w), 1e-6) / tot_p for b, w in zip(valid_srcs, priors)}
        else:
            raw_w = [0.65 ** i for i in range(len(valid_srcs))]
            tot_p = sum(raw_w)
            dist = {b: w / tot_p for b, w in zip(valid_srcs, raw_w)}

        if trigger is None:
            triggers = []
        elif isinstance(trigger, str):
            triggers = [trigger.strip()] if trigger.strip() else []
        else:
            triggers = [str(t).strip() for t in trigger if str(t).strip()]

        id_index = {cid: i for i, cid in enumerate(self.cards.order)}
        card_sim = (self.doc_vecs @ query_vec) if query_vec is not None else None
        results = []
        visited = set(valid_srcs)
        best_path = {b: [b] for b in valid_srcs}
        frontier = dist
        tau = max(float(cond_temp), 1e-3)

        for hop in range(1, max(int(hops), 1) + 1):
            hop_trigger = triggers[hop - 1] if (hop - 1) < len(triggers) else None
            agg_prob = {}
            agg_from = {}
            best_parent = {}
            for u, p_u in frontier.items():
                valid_edges = []
                for edge in self.markov_transitions.get(u, []):
                    v = edge.get("to")
                    if not v or not self.quality.valid_bridge(v) or self._is_container_bridge(v):
                        continue
                    if prevent_cycles and v in visited:
                        continue
                    if float(edge.get("prob", 0.0)) <= 0:
                        continue
                    valid_edges.append(edge)
                if not valid_edges:
                    continue

                if hop_trigger:
                    raw_s = self._edge_cond_scores(u, valid_edges, hop_trigger)
                    max_s = max(raw_s)
                    unnorm = []
                    for edge, rs in zip(valid_edges, raw_s):
                        static_p = max(float(edge.get("prob", 0.0)), 1e-4)
                        unnorm.append((static_p ** 0.25) * float(np.exp((rs - max_s) / tau)))
                    denom = sum(unnorm) or 1.0
                    eff_probs = [w / denom for w in unnorm]
                else:
                    raw_s = [None] * len(valid_edges)
                    eff_probs = [float(edge.get("prob", 0.0)) for edge in valid_edges]
                    denom = sum(eff_probs) or 1.0
                    eff_probs = [w / denom for w in eff_probs]

                for edge, eff_p, rs in zip(valid_edges, eff_probs, raw_s):
                    v = edge["to"]
                    contrib = float(p_u) * float(eff_p)
                    if contrib <= 0:
                        continue
                    agg_prob[v] = agg_prob.get(v, 0.0) + contrib
                    if v not in best_parent or contrib > best_parent[v][0]:
                        best_parent[v] = (contrib, u)
                    via_entry = {
                        "from": u,
                        "from_name": self.quality.bridge_meta(u).get("name", u),
                        "edge_prob": round(float(eff_p), 4),
                        "static_prob": edge.get("prob"),
                        "count": edge.get("count"),
                        "edge_type": edge.get("edge_type", ""),
                        "trigger": edge.get("trigger", ""),
                        "operators": edge.get("operators", [])[:2],
                        "evidence": edge.get("evidence", [])[:2],
                    }
                    if rs is not None:
                        via_entry["cond_score"] = round(float(rs), 4)
                    agg_from.setdefault(v, []).append(via_entry)
            if not agg_prob:
                break
            ranked = sorted(agg_prob.items(), key=lambda kv: -kv[1])[: int(topk)]
            drop_idioms = self._should_exclude_idioms(exclude_idioms)
            for v, p_v in ranked:
                meta = self.quality.bridge_meta(v)
                mems = [
                    cid for cid in self.bridges.members(v)
                    if cid in id_index
                    and not self.quality.is_deprecated(cid)
                    and (not drop_idioms or not self.quality.is_idiom_card(cid, self.cards.get(cid)))
                ]
                if card_sim is not None and mems:
                    mems.sort(key=lambda cid: (-float(card_sim[id_index[cid]]) - 0.1 * self.quality.weight(cid)))
                else:
                    reps = [cid for cid in self.quality.representatives(v, 3) if cid in mems]
                    mems = reps + [cid for cid in mems if cid not in reps]
                pred_cards = []
                for cid in mems[:2]:
                    c = self.cards.get(cid)
                    pred_cards.append({
                        "id": cid,
                        "name": c.get("name", ""),
                        "status": self.quality.status(cid),
                        "application": c.get("application", ""),
                        "irony_slot": c.get("irony_slot", ""),
                    })
                parent_u = best_parent[v][1]
                v_path = list(best_path.get(parent_u, [parent_u])) + [v]
                best_path[v] = v_path
                via_sorted = sorted(agg_from.get(v, []), key=lambda x: -float(x.get("edge_prob") or 0))[:2]
                row = {
                    "hop": hop,
                    "bridge": v,
                    "name": meta.get("name", v),
                    "one_line": meta.get("one_line", ""),
                    "prob": round(float(p_v), 4),
                    "path": v_path,
                    "via": via_sorted,
                    "predicted_cards": pred_cards,
                }
                if hop_trigger:
                    row["applied_trigger"] = hop_trigger
                    if via_sorted and "cond_score" in via_sorted[0]:
                        row["cond_score"] = via_sorted[0]["cond_score"]
                results.append(row)
            if prevent_cycles:
                visited.update(v for v, _ in ranked)
            # 下一跳继续游走前归一化当前跳高分节点
            top_sum = sum(p for _, p in ranked) or 1.0
            frontier = {v: p / top_sum for v, p in ranked}

        return results

    def forecast(self, event, view=None, mode="m4", topk=3, hops=2, trigger=None, seed_bridges=None, exclude_idioms=None):
        """热点事件 -> 当前状态桥与梗召回 + 条件马尔可夫链多跳演化与预判梗召回。"""
        s, channels = self.scores(event, view, mode)
        cur_cards = self._build_items(
            s, channels, event, view, mode, topk=max(int(topk), 3),
            exclude_idioms=exclude_idioms,
        )
        seeds = []
        if seed_bridges:
            for b in seed_bridges:
                if b and b not in seeds and self.quality.valid_bridge(b) and not self._is_container_bridge(b):
                    seeds.append(b)
        else:
            # 先保留 Top-1 卡桥，紧接着优先放入直接路由桥（防止 2/3 名噪声卡挤掉 routed[0]），再由余下高分卡补齐
            if cur_cards:
                cb0 = (cur_cards[0].get("active_reading") or {}).get("bridge") or cur_cards[0].get("bridge")
                if cb0 and cb0 not in seeds and self.quality.valid_bridge(cb0) and not self._is_container_bridge(cb0):
                    seeds.append(cb0)
            for b in (channels.get("routed") or []):
                if b not in self._last_chain_expanded and b not in seeds and self.quality.valid_bridge(b) and not self._is_container_bridge(b):
                    seeds.append(b)
                if len(seeds) >= 3:
                    break
            for c in cur_cards[1:3]:
                if len(seeds) >= 3:
                    break
                cb = (c.get("active_reading") or {}).get("bridge") or c.get("bridge")
                if cb and cb not in seeds and self.quality.valid_bridge(cb) and not self._is_container_bridge(cb):
                    seeds.append(cb)
        cur_bridges = []
        for b in seeds[:3]:
            meta = self.quality.bridge_meta(b)
            cur_bridges.append({"id": b, "name": meta.get("name", b), "one_line": meta.get("one_line", "")})
        next_hops = self.predict_next_hops(
            [b["id"] for b in cur_bridges],
            query_vec=channels.get("query_vec"),
            topk=topk,
            hops=hops,
            trigger=trigger,
            exclude_idioms=exclude_idioms,
        )
        return {
            "version": "markov-forecast-1.1",
            "markov_graph": self.markov_meta,
            "query": {"event": event, "view": view, "mode": mode, "trigger": trigger, "seed_bridges": seed_bridges},
            "current_bridges": cur_bridges,
            "current_cards": cur_cards[: int(topk)],
            "next_hops": next_hops,
        }

    # ---------- 评测 ----------
    def evaluate(self, queries, modes=("m1", "m2", "m4"), rerank=False):
        rows = []
        for q in queries:
            exp = set(q.get("expected", []))
            row = {"qid": q.get("qid", ""), "split": q.get("split", "dev"), "n_expected": len(exp)}
            for mode in modes:
                res = self.search(q.get("event", ""), q.get("view"), mode=mode,
                                  topk=10, rerank=False)
                ids = [r["id"] for r in res]
                ranks = [i + 1 for i, cid in enumerate(ids) if cid in exp]
                first = min(ranks) if ranks else None
                row[f"{mode}_first"] = first
                row[f"{mode}_hit3"] = bool(first and first <= 3)
                row[f"{mode}_mrr"] = (1.0 / first) if first else 0.0
            if rerank and self.reranker is not None:
                res = self.search(q.get("event", ""), q.get("view"), mode="m4",
                                  topk=10, rerank=True)
                ids = [r["id"] for r in res]
                ranks = [i + 1 for i, cid in enumerate(ids) if cid in exp]
                first = min(ranks) if ranks else None
                row["m4rr_first"] = first
                row["m4rr_hit3"] = bool(first and first <= 3)
                row["m4rr_mrr"] = (1.0 / first) if first else 0.0
            rows.append(row)
        summary = {}
        keys = [k for k in rows[0].keys() if k.endswith("_hit3")] if rows else []
        for split in sorted(set(r["split"] for r in rows)):
            sub = [r for r in rows if r["split"] == split]
            for k in keys:
                mode = k[:-5]
                summary.setdefault(split, {})[mode] = {
                    "hit3": sum(1 for r in sub if r[k]),
                    "n": len(sub),
                    "mrr": sum(r[mode + "_mrr"] for r in sub) / len(sub),
                }
        return {"rows": rows, "summary": summary}
