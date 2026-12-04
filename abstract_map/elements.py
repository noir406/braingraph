# -*- coding: utf-8 -*-
"""桥的要素化工具：提取观点要素 + 时间/条件门 + 软要素匹配。"""
import json, os

_PATH = os.path.join(os.path.dirname(__file__), "data", "bridge_elements.json")
ELEMENTS = {}
if os.path.exists(_PATH):
    ELEMENTS = json.load(open(_PATH, encoding="utf-8")).get("bridges", {})

_SENSE_PATH = os.path.join(os.path.dirname(__file__), "data", "bridge_senses.json")
SENSES = {}
if os.path.exists(_SENSE_PATH):
    SENSES = json.load(open(_SENSE_PATH, encoding="utf-8")).get("bridges", {})

_DELTA_PATH = os.path.join(os.path.dirname(__file__), "data", "card_facets_delta.json")
CARD_DELTAS = {}
if os.path.exists(_DELTA_PATH):
    CARD_DELTAS = json.load(open(_DELTA_PATH, encoding="utf-8")).get("cards", {})

CONTAINER_BRIDGES = {
    "B1", "B2", "B3", "B3a", "B3b", "B4", "B4a",
    "B7", "B8", "B12", "B17", "B31", "B37",
}
FAMILY = CONTAINER_BRIDGES
WILDCARDS = {"*", "无涉", "无", "any", "", None}
SPAN_TIMES = {"跨期", "当下/事后", "持续"}

DIRECTION_SIGNALS = {
    "宿主→工具": ["兔死狗烹", "卸磨杀驴", "鸟尽弓藏", "过河拆桥", "用完即弃", "用完就扔", "清算功臣", "抛弃工具", "裁掉老臣", "裁撤功臣"],
    "工具→宿主": ["养虎", "引狼入室", "噬主", "反噬主", "做大失控", "养大反噬", "失控反噬", "失控拆家"],
    "自设机关→自身": ["请君入瓮", "作法自毙", "玩火自焚", "作茧自缚", "搬起石头砸自己", "自设机关", "原路反噬"],
    "源头→多跳失真": ["尾大不掉", "传递有损", "传话筒", "层层加码", "以讹传讹", "电子包浆", "念歪", "指挥不动", "调度不动"],
}

ACTS = {
    "命名覆盖": ["重新定义", "改名", "称", "说成", "包装", "话术", "定义", "美化", "高情商", "委婉"],
    "暗语传讯": ["暗语", "暗号", "黑话", "狗哨", "听懂", "弦外之音", "暗示"],
    "内部泄密": ["内鬼", "泄密", "卧底", "叛徒", "二五仔", "家贼", "背刺", "木马", "走漏"],
    "结果反推": ["翻案", "成王败寇", "盖棺", "追认", "事后", "重新解释", "重新定性", "事后定性", "结果反推", "最终", "结局", "如果早", "早该"],
    "符号换主": ["冒名", "换人", "张冠李戴", "移花接木"],
    "批量复制": ["批量", "换皮", "流水线", "产能"],
    "挤出": ["劣币", "挤出", "搬运", "灌水"],
    "过度占用": ["占满", "共享", "机位", "公共资源"],
    "样本筛选": ["幸存", "只看到", "上岸", "爆款"],
    "模板回应": ["模板", "道歉", "通报", "八股"],
    "借名": ["冒充", "借", "克隆"],
    "许诺脱钩": ["承诺", "兑现", "期权", "退票"],
    "胁迫": ["下跪", "弱者", "道德", "身份"],
    "波及": ["波及", "牵连", "无辜", "外溢"],
    "反转向": ["反转", "塌房"],
}


def extract(text):
    text = text or ""
    time = "事后" if any(k in text for k in ["翻案", "成王败寇", "盖棺", "追认", "事后", "最终", "结果"]) else "当下"
    acts = [a for a, kws in ACTS.items() if any(k in text for k in kws)]
    if "结果反推" in acts:
        obj, direction = "结果性质", "实→名"
    elif "命名覆盖" in acts:
        obj, direction = "名实", "名→实"
    elif "符号换主" in acts:
        obj, direction = "指称", None
    else:
        obj, direction = None, None
    if direction is None:
        for d_val, kws in DIRECTION_SIGNALS.items():
            if any(k in text for k in kws):
                direction = d_val
                break
    return {"time": time, "acts": set(acts), "object": obj, "direction": direction}


def time_gate(b, vf):
    e = ELEMENTS.get(b)
    if not e:
        return True
    t = e.get("time", "*")
    if t in WILDCARDS or t in SPAN_TIMES:
        return True
    return t == vf["time"]


def cond_gate(b, vf):
    e = ELEMENTS.get(b)
    if not e:
        return True
    c = e.get("conditions")
    if c:
        if "time" in c and vf["time"] not in c["time"]:
            return False
        if "act" in c and not (set(c["act"]) & vf["acts"]):
            return False
    for ex in e.get("exclusions", []) or []:
        if "time" in ex and vf["time"] in ex["time"]:
            return False
    return True


def soft_score(b, vf):
    """只比对桥上有显式填值的维度；通配符（*）维度不计入分母、不扣分。"""
    e = ELEMENTS.get(b)
    if not e:
        return 0.0
    got = tot = 0.0
    acts = [a for a in (e.get("act") or []) if a not in WILDCARDS]
    if acts:
        tot += 3
        got += 3 if (set(acts) & vf["acts"]) else 0
    if e.get("object") not in WILDCARDS:
        tot += 2
        got += 2 if e.get("object") == vf["object"] else 0
    if e.get("direction") not in WILDCARDS:
        tot += 1.5
        got += 1.5 if e.get("direction") == vf["direction"] else 0
    return got / tot if tot else 0.0


def view_sense(text):
    """观点 → 桥内义项（目前仅 B4a 有义项表）。"""
    vf = extract(text)
    if ("命名覆盖" in vf["acts"]) and vf["time"] != "事后":
        return "命名覆盖"
    if any(k in (text or "") for k in ["穷", "制度", "结构", "不公"]):
        return "制度不公"
    if any(k in (text or "") for k in ["规则", "变通", "对策", "依规"]):
        return "程序变通"
    return None


def sense_members(routed_bridges, text):
    """若路由到的桥有义项表且观点义项匹配，返回该义项下的卡 id 集合。"""
    sense = view_sense(text)
    if not sense:
        return set()
    for b in routed_bridges or []:
        table = SENSES.get(b)
        if table and sense in table:
            return set(table[sense])
    return set()


def resolve_card_reading(cid, text):
    """按查询文本的要素增量与触发词，选择多读法卡（如 L02 提灯定损）当前最匹配的观测读法。"""
    entry = CARD_DELTAS.get(cid)
    if not entry or not entry.get("readings") or not text:
        return None
    vf = extract(text)
    best = None
    best_score = 0.0
    for rd in entry["readings"]:
        sc = 0.0
        sigs = rd.get("signals") or []
        sig_hits = [w for w in sigs if w in text]
        sc += 1.5 * min(len(sig_hits), 3)
        fd = rd.get("facets_delta") or {}
        if fd.get("time") and fd["time"] not in WILDCARDS and fd["time"] not in SPAN_TIMES and fd["time"] == vf["time"]:
            sc += 1.0
        if fd.get("direction") and fd["direction"] not in WILDCARDS and fd["direction"] == vf["direction"]:
            sc += 1.5
        if fd.get("act") and fd["act"] in vf["acts"]:
            sc += 1.0
        if sc > best_score and (sig_hits or fd.get("direction") == vf["direction"]):
            best_score = sc
            best = {
                "reading_id": rd.get("reading_id"),
                "focus": rd.get("focus"),
                "bridge": rd.get("bridge"),
                "irony_pair": rd.get("irony_pair", ""),
                "matched_signals": sig_hits,
                "score": round(sc, 3),
            }
    return best


def card_delta_scores(card_order, text, scale=0.35):
    """卡级要素增量打分：当桥层维度为 '*'（如 B7 方向通配）而查询明确指定方向时，正向加分、反向降权。"""
    import numpy as np
    adj = np.zeros(len(card_order), dtype=np.float32)
    if not text or not CARD_DELTAS:
        return adj
    vf = extract(text)
    q_dir = vf.get("direction")
    b7_dirs = set(DIRECTION_SIGNALS.keys()) | {"扩散→破垄断"}
    for i, cid in enumerate(card_order):
        entry = CARD_DELTAS.get(cid)
        if not entry:
            continue
        fd = entry.get("facets_delta") or {}
        c_dir = fd.get("direction")
        if q_dir in b7_dirs and c_dir in b7_dirs:
            if c_dir == q_dir:
                adj[i] += scale
            else:
                adj[i] -= scale
        if entry.get("readings"):
            rd = resolve_card_reading(cid, text)
            if rd and rd["score"] >= 1.5:
                adj[i] += 0.4 * scale
    return adj
