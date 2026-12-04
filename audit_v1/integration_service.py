# -*- coding: utf-8 -*-
"""桥-梗框架 预生成服务（LLM 语句生成端「前面」的一层）。

接口（HTTP，JSON）：
  GET  /health
  POST /v1/pregen  {"event": "...", "view": "...(可选)", "top_k": 5, "mode": "m4"}

返回 v2（2026-11-04 接口层修复，见 audit_v1/service_fix_report.md）：
  {"ok":true, "schema_version":2, "lib_version":"<库 sha1>", "service_version":"2.0.0",
   "bridges":[{id,name,one_line,status,source,card_ids,...}],      # 先由 top cards 的 bridge 生成，routed 只补位
   "candidate_bridges":[...],                                     # 候选桥：永远不混入正式 bridges
   "cards":[{id,name,bridge,bridges,status,role,score,rank_score,fit_reason,...}],
   "routed":[...], "dropped":{...}, "context":"可直接拼进 LLM prompt 的结构化上下文",
   "meta":{...}, "latency_ms":123}

修复项：
  #1 桥/典闭合：每张返回卡必带正式 bridge；bridges 列表从 top cards 生成，routed 补位时必带代表卡；
     词条级卡（L0-lexicon）父桥进桥列表、卡本身按 LEXICON_RANK_PENALTY 降权。
  #2 BOUND/空条目：BOUND 是字段哨兵不是桥（bridge_names.pseudo_bridges），接口层过滤；
     只允许 bridge_names.bridges 的正式桥进入 bridges；候选桥单列 candidate_bridges；
     空 name/one_line 的条目丢弃并计数。
  #3 缓存键：库 sha 由 /health + 响应暴露，供上游客户端统一进 cache key。
  #4 冷启动：进程启动后后台预热（bge 加载 20–50s），/health.warm 暴露预热状态；
     --no-warm 可关闭（隔离排查用）。
  #13 fit_reason：每条命中带一句「事件/视角 ∩ 卡触发词」的可读贴合点。
  #18/#19 status/version：每张卡带 status（active/弃/词条/待补）；
     响应带 schema_version/lib_version；/health 带 loadedAt/sha/bridgeCount/cardCount/statusCounts。

启动：
  python audit_v1/integration_service.py --port 8077
  python audit_v1/integration_service.py --port 8078 --no-warm     # 隔离实例（不预热）
"""
import io, json, os, sys, time, argparse, threading, csv, hashlib, datetime as _dt
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_HERE = os.path.dirname(os.path.abspath(__file__))
TB = os.environ.get("TOPICBANK_ROOT", os.path.dirname(_HERE))
AUD = os.environ.get("TOPICBANK_AUDIT", _HERE)
sys.path.insert(0, TB)
sys.path.insert(0, AUD)
import numpy as np
from abstract_map.config import Config
from abstract_map.data import Cards, Bridges
from abstract_map.retriever import Retriever

SERVICE_VERSION = "2.0.0"
SCHEMA_VERSION = 2
SCHEMA_NAME = "pregen.v2"
DEFAULT_TOP_K = 5
MAX_TOP_K = 10
MAX_BRIDGES = 8                 # bridges 列表上限
EXTRA_CARDS_FOR_ROUTED = 2      # routed 补位代表卡最多额外加 2 张（保证桥卡闭合）
LEXICON_RANK_PENALTY = 0.70     # 词条级卡降权系数（排序用，原始 score 仍原样返回）
PSEUDO_FALLBACK = ("BOUND",)    # 字段哨兵兜底（bridge_names.pseudo_bridges 缺失时仍过滤）
UNASSIGNED_BRIDGES = ("", "BOUND", "候选池")   # 卡 bridge 字段里的非桥占位
STATUS_MAP = {"保": "active", "改": "待补", "降": "词条", "弃": "弃"}
STATUS_ORDER = ("active", "待补", "词条", "弃", "未标")
MODES = ("m1", "m2", "m4", "rrf")
GATED_SCORE = -1e6             # 检索层 relevance gate 的哨兵分（abstract_map/retriever.py GATED）

STOPWORDS = set("""
这个 那个 什么 怎么 为什么 一个 没有 就是 可以 自己 时候 因为 所以 但是 如果 他们 我们 你们
已经 还是 这样 那样 现在 今天 事情 东西 感觉 真的 不是 以及 而且 或者 然后 这种 那种 一下
一直 一起 一样 一些 有点 非常 比较 很多 更多 其实 可能 应该 需要 这里 那里 里面 外面 之后
之前 起来 出来 过来 下去 看到 看见 知道 觉得 认为 表示 成为 进行 通过 对于 关于 由于 因此
于是 然而 不过 只是 还有 这些 那些 有些 一些 如何 是否 到底 究竟 所谓 事件 视角 观点 话题
""".split())

_LOCK = threading.Lock()          # 元数据加载
_WARM_LOCK = threading.Lock()     # 模型预热（串行化，避免并发预热）
_STATE = {
    "meta_loaded": False, "warm": False, "warming": False,
    "retriever": None, "cfg": None, "cards": None, "bridges": None,
    "bn": None, "lib": {}, "tri": {},
    "formal": set(), "pseudo": set(), "candidate": {},
    "lib_version": "", "libraryUpdatedAt": "", "startedAt": "", "started_at": 0.0,
    "metaLoadedAt": "", "loadedAt": "", "warmMs": None,
    "bridgeCount": 0, "rawBridgeCount": 0, "cardCount": 0, "cardFileEntries": 0,
    "statusCounts": {},
}


def _now_iso():
    return _dt.datetime.now().isoformat(timespec="seconds")


def _library_paths(cfg):
    """真正能改变结果的库文件：桥 + 卡 + 侧表；缺文件跳过。"""
    paths = [cfg.bridges] + list(cfg.cards) + [
        os.path.join(TB, "abstract_map", "data", "alias_map.json"),
        os.path.join(TB, "abstract_map", "data", "card_status.json"),
        os.path.join(TB, "abstract_map", "data", "bridge_representatives.json"),
        os.path.join(TB, "abstract_map", "data", "bridge_elements.json"),
        os.path.join(TB, "abstract_map", "data", "bridge_chains.json"),
        os.path.join(TB, "abstract_map", "data", "card_facets_delta.json"),
        os.path.join(TB, "abstract_map", "data", "retrieval_quality.json"),
        os.path.join(AUD, "bridge_names.json"),
    ]
    return [p for p in dict.fromkeys(paths) if os.path.exists(p)]


def _sha1_library(cfg):
    """桥/卡/侧表/模型/代码版本的内容哈希。

    旧版只哈希 bridges+cards，导致改 card_status/alias/representatives 不失效缓存；
    这里把会影响结果的输入和代码版本一起纳入，保证缓存 key 能对账。
    """
    h = hashlib.sha1()
    for p in sorted(_library_paths(cfg)):
        h.update(os.path.basename(p).encode("utf-8"))
        try:
            with io.open(p, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
        except Exception:
            h.update(b"<missing>")
    # 模型/算法版本：改模型或检索代码必须改 key。
    model_fp = json.dumps({
        "embedder": cfg.get("models", "embedder"),
        "reranker": cfg.get("models", "reranker"),
        "service_version": SERVICE_VERSION,
        "schema_version": SCHEMA_VERSION,
    }, ensure_ascii=False, sort_keys=True)
    h.update(model_fp.encode("utf-8"))
    for p in (
        os.path.join(TB, "abstract_map", "retriever.py"),
        os.path.join(TB, "abstract_map", "quality.py"),
        os.path.join(TB, "abstract_map", "elements.py"),
        os.path.join(TB, "abstract_map", "data.py"),
    ):
        try:
            with io.open(p, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
        except Exception:
            h.update(b"<missing-code>")
    return h.hexdigest()


def _library_updated_at(paths):
    stamps = []
    for p in paths:
        try:
            stamps.append(os.path.getmtime(p))
        except OSError:
            pass
    return _dt.datetime.fromtimestamp(max(stamps)).isoformat(timespec="seconds") if stamps else ""


def _load_csv_rows(path, key="id"):
    out = {}
    try:
        with io.open(path, encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                if row.get(key):
                    out[row[key]] = row
    except Exception:
        pass
    return out


def ensure_meta():
    """快速加载配置/卡/桥/名称/状态表（<1s），不做向量编码。"""
    if _STATE["meta_loaded"]:
        return _STATE
    with _LOCK:
        if _STATE["meta_loaded"]:
            return _STATE
        cfg = Config(os.path.join(TB, "abstract_map", "config.json"))
        cards = Cards(cfg.cards)
        bridges = Bridges(cfg.bridges)
        retriever = Retriever(cfg, cards, bridges)   # 只构造，不 encode（模型惰性加载）
        bn = json.load(io.open(os.path.join(AUD, "bridge_names.json"), encoding="utf-8"))
        formal = set(bn.get("bridges") or {})
        pseudo = set(bn.get("pseudo_bridges") or {}) | set(PSEUDO_FALLBACK)
        candidate = dict(bn.get("candidates") or {})
        lib = _load_csv_rows(os.path.join(AUD, "library_v2.csv"))
        tri = _load_csv_rows(os.path.join(AUD, "card_triage.csv"))
        card_status = _load_card_status_file()
        # 检索层若已落地质量层（card_weight/status_of），分数里已含词条降权，接口层不再二次扣分
        quality_layer = any(callable(getattr(retriever, n, None)) for n in ("card_weight", "status_of"))
        # 先挂上 retriever / card_status，_status_of 才能优先走检索层与状态单一来源
        _STATE["retriever"] = retriever
        _STATE["card_status"] = card_status
        statuses = Counter(_status_of(cid, tri, lib) for cid in set(cards.order))
        _STATE.update({
            "cfg": cfg, "cards": cards, "bridges": bridges, "retriever": retriever,
            "bn": bn, "lib": lib, "tri": tri, "card_status": card_status,
            "quality_layer": quality_layer,
            "formal": formal, "pseudo": pseudo, "candidate": candidate,
            "lib_version": _sha1_library(cfg),
            "libraryUpdatedAt": _library_updated_at(_library_paths(cfg)),
            "bridgeCount": len(formal),
            "rawBridgeCount": len(bridges.items),
            "pseudoBridgeCount": len(pseudo),
            "candidateBridgeCount": len(candidate),
            "cardCount": len(set(cards.order)),
            "cardFileEntries": len(cards.order),
            "statusCounts": {k: int(statuses.get(k, 0)) for k in STATUS_ORDER if statuses.get(k)},
            "metaLoadedAt": _now_iso(),
            "meta_loaded": True,
        })
    return _STATE


def warm():
    """加载 bge 向量（冷启动 20–50s），幂等。供启动后台预热和首次请求复用。"""
    st = ensure_meta()
    if st["warm"]:
        return st
    with _WARM_LOCK:
        if st["warm"]:
            return st
        st["warming"] = True
        t0 = time.time()
        try:
            st["retriever"]._ensure()
            try:
                _tokens("预热")   # 提前构建 jieba 词典（~0.7s），把冷启动成本移进 warm
            except Exception:
                pass
            st.update({
                "warm": True, "warming": False,
                "loadedAt": _now_iso(), "warmMs": int((time.time() - t0) * 1000),
            })
        except Exception:
            st["warming"] = False
            raise
    return st


# ---------- 状态 / 桥 / 贴合点 ----------

_STATUS_CODE_MAP = {
    "active": "active", "deprecated": "弃", "lexicon": "词条", "pending": "待补",
    "保": "active", "改": "待补", "降": "词条", "弃": "弃",
    "active（保）": "active", "未标": "未标", "": "未标",
}


def _load_card_status_file():
    """retrieval-auditor 的卡片状态单一来源（abstract_map/data/card_status.json，可能尚未生成）。"""
    path = os.path.join(TB, "abstract_map", "data", "card_status.json")
    if not os.path.exists(path):
        return {}
    try:
        raw = json.load(io.open(path, encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    return raw


def _status_code_to_cn(value):
    if isinstance(value, dict):
        value = value.get("status", "")
    return _STATUS_CODE_MAP.get(str(value or "").strip(), "未标")


def _status_of(cid, tri=None, lib=None):
    """状态优先级：检索层 r.status_of（若已实现）> card_status.json > card_triage.csv > library_v2.csv。
    输出统一为任务契约的 active/弃/词条/待补（未标=无状态记录）。"""
    tri = _STATE["tri"] if tri is None else tri
    lib = _STATE["lib"] if lib is None else lib
    r = _STATE.get("retriever")
    fn = getattr(r, "status_of", None) if r is not None else None
    if callable(fn):
        try:
            got = fn(cid)
            mapped = _status_code_to_cn(got)
            if mapped != "未标":
                return mapped
        except Exception:
            pass
    raw = (_STATE.get("card_status") or {}).get(cid)
    mapped = _status_code_to_cn(raw)
    if mapped != "未标":
        return mapped
    raw = (tri.get(cid, {}) or {}).get("verdict") or (lib.get(cid, {}) or {}).get("verdict") or ""
    return STATUS_MAP.get(str(raw).strip(), "未标")


def _routed_ids(channels):
    """兼容 retrieval-auditor 的 channels 扩展：routed 可能是 id 列表或 [{id,...}]。"""
    out = []
    for b in (channels or {}).get("routed") or []:
        bid = b.get("id") if isinstance(b, dict) else b
        if bid:
            out.append(str(bid))
    return out


def _is_container(r, st, bid):
    q = getattr(r, "quality", None)
    fn = getattr(q, "is_container", None)
    if callable(fn):
        return bool(fn(bid))
    info = ((st.get("bn") or {}).get("bridges") or {}).get(bid) or {}
    return bool(info.get("container", False))


def _resolve_card_bridge(st, cid, qvec=None):
    """返回 (primary_bridge, primary_source, formal_bridges)。

    只认 bridge_names.bridges 的正式桥；优先在非容器叶桥中选取（避免容器父桥抢占展示标签）：
    1. 多成员叶桥 + 有查询向量：按查询与叶桥文本的余弦选（RANK-001）；
    2. 检索质量层 canonical_bridge（若为非容器正式桥）；
    3. 非容器正式成员叶桥；
    4. library_v2.bridge_v3 兜底（若以上均无，最后才回退容器正式桥）。
    """
    formal = st["formal"]
    lib = st["lib"]
    r = st["retriever"]
    all_found = [b for b in r.bridges.of(cid) if b in formal]
    leaf_found = [b for b in all_found if not _is_container(r, st, b)]
    pool = leaf_found if leaf_found else all_found
    if len(pool) > 1 and qvec is not None:
        try:
            order = list(r.bridges.order)
            idx = {b: order.index(b) for b in pool if b in order}
            if idx:
                best = max(idx, key=lambda b: float(r.bridge_vecs[idx[b]] @ qvec))
                return best, "query_members", [best] + [b for b in pool if b != best]
        except Exception:
            pass
    canon = getattr(r, "canonical_bridge", None)
    if callable(canon):
        try:
            cb = str(canon(cid) or "").strip()
            if cb in formal and (not leaf_found or not _is_container(r, st, cb)):
                return cb, "canonical", [cb] + [b for b in pool if b != cb]
        except Exception:
            pass
    if pool:
        return pool[0], "members", pool
    raw = str((lib.get(cid, {}) or {}).get("bridge_v3", "") or "")
    for b in raw.replace("；", ";").split(";"):
        b = b.strip()
        if b in formal and not _is_container(r, st, b):
            return b, "library", [b]
    if all_found:
        return all_found[0], "container_fallback", all_found
    return "", "", []


def _bridge_meta(st, bid):
    """正式桥元数据；非正式/空名返回 None（接口层 allowlist 校验）。
    优先检索质量层 bridge_meta（自动排除 BOUND/候选池），再回退 bridge_names.json。"""
    if bid not in st["formal"]:
        return None
    r = st["retriever"]
    fn = getattr(r, "bridge_meta", None)
    if callable(fn):
        try:
            m = fn(bid)
            if isinstance(m, dict):
                name = str(m.get("name", "") or "").strip()
                one_line = str(m.get("one_line", "") or "").strip()
                if name and one_line:
                    info0 = (st["bn"].get("bridges") or {}).get(bid, {}) or {}
                    return {
                        "id": bid,
                        "name": name,
                        "one_line": one_line,
                        "domain": info0.get("domain", ""),
                        "level": m.get("level", "") or info0.get("level", ""),
                        "active": bool(m.get("active", True)),
                    }
        except Exception:
            pass
    info = (st["bn"].get("bridges") or {}).get(bid, {}) or {}
    name = str(info.get("name", "") or "").strip()
    if not name:
        return None
    one_line = str(info.get("one_line", "") or "").strip()
    if not one_line:
        one_line = str((st["bridges"].items.get(bid, {}) or {}).get("text", "") or "").strip()
    return {
        "id": bid,
        "name": name,
        "one_line": one_line,
        "domain": info.get("domain", ""),
        "level": info.get("level", ""),
        "active": bool(info.get("active", True)),
    }


def _candidate_meta(st, bid):
    """候选桥元数据（bridge_names.candidates 无 ID，按 name/id 匹配；仅用于单列展示）。"""
    pool = st["candidate"]
    info = pool.get(bid)
    if info is None:
        for key, val in pool.items():
            if val.get("id") == bid:
                info = val
                break
    if info is None:
        return None
    return {
        "id": bid,
        "name": str(info.get("name", "") or bid),
        "one_line": str(info.get("one_line", "") or ""),
        "status": "candidate",
        "reason": "候选桥（未转正），不进入正式 bridges 列表",
    }


_JP = {"ok": None}


def _tokens(text):
    """检索/触发词切分：jieba 可用则分词，否则退化字符二元组；去停用词与单字。"""
    s = str(text or "")
    if not s.strip():
        return set()
    if _JP["ok"] is None:
        try:
            import jieba  # noqa: F401
            _JP["ok"] = True
        except Exception:
            _JP["ok"] = False
    words = []
    if _JP["ok"]:
        import jieba
        words = jieba.lcut(s)
    else:
        words = [s[i:i + 2] for i in range(max(0, len(s) - 1))]
    return {w.strip() for w in words if len(w.strip()) >= 2 and w.strip() not in STOPWORDS}


def _first_clause(text, limit=48):
    s = str(text or "").strip()
    for sep in ("。", "；", "\n"):
        if sep in s:
            s = s.split(sep)[0]
            break
    return s[:limit]


def _fit_reason(event, view, card, bridge_meta, score):
    """#13：一句「事件/视角 ∩ 卡触发词」的可读贴合点；无字面重合时明确标注语义召回。"""
    q = _tokens(str(event or "") + "。" + str(view or ""))
    ctext = "。".join(str(card.get(k, "") or "") for k in ("name", "application", "irony_slot", "event"))
    ct = _tokens(ctext)
    hits = [t for t in q & ct if t]
    name = str(card.get("name", "") or "")
    hits.sort(key=lambda t: (0 if t in name else 1, -len(t), t))
    structure = str(card.get("structure", "") or "正接")
    if hits:
        kws = "、".join(hits[:3])
        reason = f"事件/视角中的「{kws}」与卡「{name}」触发词重合（{structure}）：{_first_clause(card.get('application', ''))}"
        return reason, hits[:5], "lexical"
    bname = f"{bridge_meta['id']} {bridge_meta['name']}" if bridge_meta else "结构桥"
    reason = f"无字面触发词重合，按语义相似度召回（{score:.2f}）——可作「{name}」的结构参考：{bname}，{_first_clause(card.get('application', ''))}"
    return reason, [], "semantic"


def _context(bridges_out, cards_out):
    ctx = []
    if bridges_out:
        ctx.append("【结构桥】")
        for b in bridges_out:
            src = "卡 " + "、".join(b.get("card_ids") or []) if b.get("source", "").startswith("card") else "路由"
            ctx.append(f"- {b['id']} {b['name']}（来自{src}）：{b['one_line']}")
    if cards_out:
        ctx.append("【可引用典卡】")
        for c in cards_out:
            tag = {"active": "", "弃": " · 弃用", "词条": " · 词条级", "待补": " · 待补", "未标": ""}.get(c["status"], "")
            sel = "补位·" if c.get("selected_by", "score") != "score" else ""
            # context 只放「为什么贴」+ 结构信息 + 原梗短句；application 全文仍在 JSON。
            snippet = _first_clause(c.get("event", ""), 36)
            ctx.append(f"- {c['id']} {c['name']}（{sel}{c['bridge']}{tag} · {c['score']:.2f}）｜贴：{c['fit_reason']}"
                       + (f"｜原梗：{snippet}" if snippet else ""))
    return "\n".join(ctx)


# ---------- 主流程 ----------

def pregen(event, view=None, top_k=DEFAULT_TOP_K, mode="m4"):
    t0 = time.time()
    st = warm()
    r = st["retriever"]
    top_k = max(1, min(MAX_TOP_K, int(top_k or DEFAULT_TOP_K)))
    mode = mode if mode in MODES else "m4"
    event = str(event or "").strip()
    view = (str(view).strip() or None) if view is not None else None
    dropped = Counter()

    # 不要把无 view 的事件硬塞进 view 通道；否则 pregen 会走 m4 双通道，
    # 而 CLI/API 的同一事件走 event-only 分支，两边不可对账。
    s, channels = r.scores(event, view, mode)
    routed_raw = [b for b in _routed_ids(channels) if b not in st["pseudo"]]
    rank_penalty = 1.0 if st.get("quality_layer") else LEXICON_RANK_PENALTY
    # #8 relevance gate：尊重检索层的 gate（allowed_ids=保留卡；排除项=被截断的低分尾巴）
    gate = channels.get("gate") or {}
    gate_enabled = bool(gate.get("enabled"))
    gate_allowed = set(gate.get("allowed_ids") or []) if (gate_enabled and gate.get("allowed_ids")) else None
    gate_excluded, gate_scores = {}, {}
    for e in gate.get("excluded") or []:
        if isinstance(e, dict) and e.get("id"):
            gate_excluded[e["id"]] = e
            gate_scores[e["id"]] = e.get("score")
    gate_kept = int(gate.get("kept") or 0) if gate_enabled else 0

    # 1) 候选：去重/过滤空名/过滤无正式桥卡（BF-D3：卡命中必带 bridge）；gate 截断的卡标记 gated
    ranked = []
    excluded = []          # 未进入结果的卡（给 miss 诊断用）
    seen = set()
    for i in np.argsort(-s):
        cid = r.cards.order[int(i)]
        if cid in seen:
            dropped["duplicate_card"] += 1
            continue
        seen.add(cid)
        raw_score = float(s[int(i)])
        gated = raw_score <= GATED_SCORE / 2 or (gate_allowed is not None and cid not in gate_allowed)
        if gated:
            dropped["relevance_gate"] += 1
        card = r.cards.get(cid)
        name = str(card.get("name", "") or "").strip()
        gscore = gate_scores.get(cid)
        display_score = float(gscore) if (gated and gscore is not None) else raw_score
        if not name:
            dropped["empty_name"] += 1
            excluded.append({"id": cid, "score": round(display_score, 4), "why": "empty_name", "gated": gated})
            continue
        bridge, bridge_source, formal_bridges = _resolve_card_bridge(st, cid, channels.get("query_vec"))
        if not bridge:
            dropped["unbridged_card"] += 1
            excluded.append({"id": cid, "score": round(display_score, 4), "why": "unbridged_card", "gated": gated})
            continue
        status = _status_of(cid)
        rank_score = display_score * (rank_penalty if status == "词条" else 1.0)
        ranked.append({
            "id": cid, "name": name, "card": card, "status": status,
            "bridge": bridge, "bridge_source": bridge_source, "bridges": formal_bridges,
            "score": display_score, "raw_score": raw_score,
            "rank_score": rank_score, "rank_penalty": rank_penalty if status == "词条" else 1.0,
            "role": "lexicon" if status == "词条" else "standard",
            "is_active": status == "active", "gated": gated,
            "gate_reason": (gate_excluded.get(cid, {}) or {}).get("why") or "",
            "selected_by": "score",
        })
    nongated = sorted([x for x in ranked if not x["gated"]], key=lambda x: -x["rank_score"])
    gated_ok = sorted([x for x in ranked if x["gated"]], key=lambda x: -x["rank_score"])
    ordered_all = nongated + gated_ok

    # 主选名额：有 gate 时按 gate.kept（不塞低分尾巴）；接口层过滤（无桥卡）腾出的名额用
    # gated 里的可桥接卡补位，并显式标注 selected_by=gate_backfill（不静默、不虚报）
    target = top_k if not gate_enabled else max(0, min(top_k, gate_kept))
    cards_sel = nongated[:target]
    # gate 明确排除的卡不再回填；宁少不塞，避免把 gate 排除项重新塞回结果。
    n_backfill = 0
    if not gate_enabled:
        n_backfill = min(max(0, target - len(cards_sel)), len(gated_ok))
        for x in gated_ok[:n_backfill]:
            x["selected_by"] = "gate_backfill"
            cards_sel.append(x)

    # 2) 桥列表：先由 top cards 的 bridge 生成（按卡分数序），routed 只补位
    bridge_order, bmap = [], {}
    for c in cards_sel:
        bid = c["bridge"]
        if bid not in bmap:
            meta = _bridge_meta(st, bid)
            if meta is None:
                dropped["invalid_bridge"] += 1
                continue
            meta.update({"status": "active", "source": "card", "card_ids": []})
            bmap[bid] = meta
            bridge_order.append(bid)
        bmap[bid]["card_ids"].append(c["id"])
    used_card_ids = {c["id"] for c in cards_sel}
    candidate_out = []
    used_routed = []
    cards_max = target + EXTRA_CARDS_FOR_ROUTED
    for bid in routed_raw:
        if len(bridge_order) >= MAX_BRIDGES:
            break
        if bid in bmap:
            continue
        if bid not in st["formal"]:
            cand = _candidate_meta(st, bid)
            if cand and cand["id"] not in [x["id"] for x in candidate_out]:
                candidate_out.append(cand)
            continue
        rep = next((x for x in ordered_all
                    if x["bridge"] == bid and x["id"] not in used_card_ids
                    and not (gate_enabled and x["gated"])), None)
        if rep is None or len(cards_sel) >= cards_max:
            # 没有代表卡就不进桥列表（保持「桥必能在返回卡上找到」的闭合约束）
            dropped["routed_without_rep"] += 1
            continue
        meta = _bridge_meta(st, bid)
        if meta is None:
            continue
        meta.update({"status": "active", "source": "routed", "card_ids": [rep["id"]]})
        bmap[bid] = meta
        bridge_order.append(bid)
        rep["selected_by"] = "routed_rep"
        cards_sel.append(rep)
        used_card_ids.add(rep["id"])
        used_routed.append(bid)

    # 3) 组装 cards（fit_reason / schema 校验）
    cards_out = []
    for c in cards_sel:
        bmeta = bmap.get(c["bridge"])
        reason, terms, fit_type = _fit_reason(event, view, c["card"], bmeta, c["score"])
        application = str(c["card"].get("application", "") or "")
        structure = str(c["card"].get("structure", "") or "").strip() or "未标"
        item = {
            "id": c["id"], "name": c["name"], "bridge": c["bridge"], "bridges": c["bridges"],
            "bridge_source": c["bridge_source"],
            "status": c["status"], "role": c["role"],
            "selected_by": c.get("selected_by", "score"),
            "application": application, "application_len": len(application),
            "structure": structure,
            # 原梗语境：不只给 application，避免消费者只拿短 context 时丢事实/立场。
            "event": str(c["card"].get("event", "") or ""),
            "stance": c["card"].get("stance"),
            "irony": c["card"].get("irony"),
            # DATA-005：只做显示层 fallback 标记，不把 irony 写回检索字段 irony_slot。
            "irony_slot": c["card"].get("irony_slot", ""),
            "irony_display": c["card"].get("irony_slot") or c["card"].get("irony") or "",
            "irony_slot_source": ("irony_slot" if c["card"].get("irony_slot")
                                  else ("irony_fallback" if c["card"].get("irony") else "")),
            "known_use": c["card"].get("known_use"),
            "source": c["card"].get("source", ""),
            "score": round(c["score"], 4), "rank_score": round(c["rank_score"], 4),
            "rank_penalty": c["rank_penalty"],
            "fit_reason": reason, "fit_type": fit_type, "matched_terms": terms,
        }
        if not item["id"] or not item["name"] or not item["bridge"]:
            dropped["invalid_card"] += 1
            continue
        cards_out.append(item)

    bridges_out = []
    for bid in bridge_order:
        b = bmap[bid]
        if not b.get("id") or not b.get("name") or not b.get("one_line"):
            dropped["invalid_bridge"] += 1
            continue
        b = dict(b)
        b["card_ids"] = [cid for cid in b["card_ids"] if cid in {x["id"] for x in cards_out}]
        if not b["card_ids"]:
            dropped["invalid_bridge"] += 1
            continue
        bridges_out.append(b)

    card_ids_out = {c["id"] for c in cards_out}
    bridge_ids_out = {b["id"] for b in bridges_out}
    closure_ok = bool(
        cards_out and bridges_out
        and all(c["bridge"] in bridge_ids_out for c in cards_out)
        and all(b["card_ids"] and set(b["card_ids"]) <= card_ids_out for b in bridges_out)
    )

    # 未召回诊断（#16 的服务端部分；expected_missing 由客户端按 --expect 补充）
    out_ids = {c["id"] for c in cards_out}
    closest = [{"id": x["id"], "name": x["name"], "score": round(x["score"], 4),
                "rank_score": round(x["rank_score"], 4), "status": x["status"],
                "bridge": x["bridge"],
                "why": ("relevance_gate" if x["gated"] else "low_score"),
                "gate_reason": x.get("gate_reason", "")}
               for x in ordered_all if x["id"] not in out_ids][:5]
    for e in excluded[:5]:
        item = {"id": e["id"], "score": e["score"], "why": e["why"], "status": _status_of(e["id"])}
        if e.get("gate_reason"):
            item["gate_reason"] = e["gate_reason"]
        closest.append(item)
    closest.sort(key=lambda x: -float(x.get("score") or 0))
    closest = closest[:6]
    if not cards_out:
        miss_reason = "empty_result"
    elif gate_enabled and len(cards_out) <= target < top_k:
        miss_reason = "gate_limited"     # gate 主动截断（不是服务失败；codes 里给细节）
    elif len(cards_out) < min(top_k, target):
        miss_reason = "below_topk"       # 接口过滤（无桥/空名/去重）导致不足
    else:
        miss_reason = ""
    miss = {
        "reason": miss_reason,
        "returned": len(cards_out),
        "requested": top_k,
        "target": target,
        "gate_limited": bool(gate_enabled and len(cards_out) < top_k),
        "codes": sorted([k for k, v in dropped.items() if v]) + (["low_score"] if closest else []),
        "closest_misses": closest,
    }

    ctx = _context(bridges_out, cards_out)
    next_hops = []
    if hasattr(r, "predict_next_hops") and bridges_out:
        next_hops = r.predict_next_hops(
            [b["id"] for b in bridges_out[:3]],
            query_vec=channels.get("query_vec"),
            topk=3,
            hops=1,
        )
    latency_ms = int((time.time() - t0) * 1000)
    return {
        "ok": True,
        "schema_version": SCHEMA_VERSION,
        "schema_name": SCHEMA_NAME,
        "service_version": SERVICE_VERSION,
        "lib_version": st["lib_version"],
        # 兼容旧消费方（直接读顶层字段）
        "bridges": bridges_out,
        "candidate_bridges": candidate_out,
        "cards": cards_out,
        "next_hops": next_hops,
        "context": ctx,
        "routed": routed_raw,
        "routed_used": used_routed,
        "dropped": dict(dropped),
        "miss": miss,
        "meta": {
            "top_k": top_k, "mode": mode, "view": view or "",
            "warm": bool(st["warm"]), "closure_ok": closure_ok,
            "bridge_count": len(bridges_out), "card_count": len(cards_out),
            "miss_reason": miss_reason,
            "lexicon_rank_penalty": rank_penalty,
            "quality_layer": bool(st.get("quality_layer")),
            "gate": {
                "enabled": gate_enabled,
                "kept": gate_kept,
                "target": target,
                "gated_cards": int(dropped["relevance_gate"]),
                "backfill": n_backfill,
                "routed_rep_cards": len(used_routed),
                "rules": {k: gate.get(k) for k in ("delta", "min_keep", "min_abs_cos") if gate.get(k) is not None},
            },
            "selected_by": dict(Counter(c.get("selected_by", "score") for c in cards_out)),
            "latency_ms": latency_ms,
        },
        "latency_ms": latency_ms,
    }


def health_payload():
    st = _STATE
    out = {
        "ok": True,
        "service": "topicbank-pregen",
        "service_version": SERVICE_VERSION,
        "schema_version": SCHEMA_VERSION,
        "schema_name": SCHEMA_NAME,
        "warm": bool(st.get("warm")),
        "loaded": bool(st.get("warm")),      # 向后兼容旧字段
        "warming": bool(st.get("warming")),
        "startedAt": st.get("startedAt", ""),
        "uptime_s": int(time.time() - st["started_at"]) if st.get("started_at") else 0,
    }
    if st.get("meta_loaded"):
        out.update({
            "metaLoadedAt": st["metaLoadedAt"],
            "loadedAt": st.get("loadedAt", ""),
            "warmMs": st.get("warmMs"),
            "lib_version": st["lib_version"],
            "sha": st["lib_version"],            # 别名：#18 要求 lib sha
            "libraryUpdatedAt": st["libraryUpdatedAt"],
            "bridgeCount": st["bridgeCount"],
            "rawBridgeCount": st["rawBridgeCount"],
            "pseudoBridgeCount": st["pseudoBridgeCount"],
            "candidateBridgeCount": st["candidateBridgeCount"],
            "cardCount": st["cardCount"],
            "cardFileEntries": st["cardFileEntries"],
            "statusCounts": st["statusCounts"],
            "statusSource": ("abstract_map/data/card_status.json（检索质量层 r.status_of）"
                             if st.get("quality_layer") else "card_triage.csv + library_v2.csv（接口层回退推导）"),
            "qualityLayer": bool(st.get("quality_layer")),
            "relevanceGate": (getattr(st["retriever"], "qcfg", {}) or {}).get("relevance_gate"),
        })
    else:
        out.update({"bridgeCount": 0, "cardCount": 0, "lib_version": "", "sha": ""})
    return out


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] == "/health":
            self._send(200, health_payload())
        else:
            self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if self.path.split("?")[0] != "/v1/pregen":
            return self._send(404, {"ok": False, "error": "not found"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
            event = str(req.get("event", "")).strip()
            if not event:
                return self._send(400, {"ok": False, "error": "event required"})
            mode = str(req.get("mode", "m4"))
            if mode not in MODES:
                return self._send(400, {"ok": False, "error": f"mode must be one of {MODES}"})
            top_k = int(req.get("top_k", DEFAULT_TOP_K))
            out = pregen(event, req.get("view") or None, top_k, mode)
            self._send(200, out)
        except Exception as e:
            self._send(500, {"ok": False, "error": f"{type(e).__name__}: {e}"})

    def log_message(self, fmt, *args):
        sys.stderr.write("[svc] " + fmt % args + "\n")


def _bg_warm():
    t0 = time.time()
    try:
        warm()
        sys.stderr.write(f"[svc] warm done in {int((time.time() - t0) * 1000)}ms\n")
        sys.stderr.flush()
    except Exception as e:  # 预热失败不退出，首次请求会再试
        sys.stderr.write(f"[svc] warm failed: {type(e).__name__}: {e}\n")
        sys.stderr.flush()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8077)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--selfcheck", action="store_true")
    ap.add_argument("--no-warm", action="store_true", help="不在启动后后台预热（隔离/冷启动排查用）")
    a = ap.parse_args()

    _STATE["startedAt"] = _now_iso()
    _STATE["started_at"] = time.time()

    if a.selfcheck:
        out = pregen("公司把员工当牛马用完就裁", "卸磨杀驴", top_k=5)
        print(json.dumps({k: out[k] for k in
                          ("ok", "schema_version", "service_version", "lib_version", "bridges",
                           "cards", "routed", "dropped", "miss", "meta", "latency_ms")},
                         ensure_ascii=False, indent=1)[:5000])
        sys.exit(0)

    if not a.no_warm:
        threading.Thread(target=_bg_warm, daemon=True).start()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"[svc] listening http://{a.host}:{a.port}  (v{SERVICE_VERSION} schema={SCHEMA_VERSION}; "
          f"warm={'background' if not a.no_warm else 'disabled'})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
