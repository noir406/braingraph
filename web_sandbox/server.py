# -*- coding: utf-8 -*-
"""Lightweight local server for the Interactive Mechanism Sandbox.

Reads unified configuration from web_sandbox/sandbox_config.json (git-ignored,
hot-reloaded per request; falls back to sandbox_config.example.json & env vars).
"""
import argparse
import datetime
import json
import os
import re
import sys
import threading
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HERE = os.path.dirname(os.path.abspath(__file__))
HTML_PATH = os.path.join(HERE, "sandbox_standalone.html")
SANDBOX_DATA_PATH = os.path.join(HERE, "sandbox_data.json")
DEFAULT_CFG_PATH = os.path.join(HERE, "sandbox_config.json")
EXAMPLE_CFG_PATH = os.path.join(HERE, "sandbox_config.example.json")

sys.path.insert(0, ROOT)
_AM = None
_SANDBOX_BUNDLE_CACHE = None
_BRIDGE_CATALOG_CACHE = None
_BRIDGE_DETAIL_CACHE = None
_BRIDGES_MAP_CACHE = None
_CFG_PATH = DEFAULT_CFG_PATH

_STORE_LOCK = threading.Lock()
_VIEWS = {}
_HOOKS = {}
_ROOT_ORDER = []
_EXPAND_CACHE = {}
_INFLIGHT = {}
MAX_STORE_ITEMS = 200

DEFAULT_CFG = {
    "server": {"host": "127.0.0.1", "port": 8765, "cors_origin": "*"},
    "llm": {
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "api_key": "",
        "temperature_collide": 0.75,
        "temperature_hop": 0.65,
        "max_tokens_collide": 2048,
        "max_tokens_hop": 2048,
        "timeout_sec": 60,
        "extra_body": {},
    },
    "sandbox": {
        "exclude_idioms_default": True,
        "auto_load_bge_on_start": False,
        "mascot_enabled": False,
        "mascot_img": "",
    },
    "storage": {
        "data_dir": "data",
        "ledger_file": "ledger.jsonl",
        "notes_file": "private_notes.json",
        "chains_file": "annotated_chains.jsonl",
        "custom_edges_file": "custom_edges.jsonl",
    },
}


def _deep_merge(base, over):
    out = json.loads(json.dumps(base, ensure_ascii=False))
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_cfg():
    """热加载 sandbox_config.json（改完 API Key 或参数保存即生效，无需重启服务）。"""
    cfg = json.loads(json.dumps(DEFAULT_CFG, ensure_ascii=False))
    for p in (EXAMPLE_CFG_PATH, _CFG_PATH):
        if p and os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as f:
                    cfg = _deep_merge(cfg, json.load(f))
            except Exception as exc:
                sys.stderr.write(f"[sandbox] warn: failed reading {p}: {exc}\n")
    # Env var overrides if config leaves key blank or user explicitly sets env
    llm = cfg["llm"]
    if not (llm.get("api_key") or "").strip():
        llm["api_key"] = os.environ.get("OPENAI_API_KEY", "").strip()
    if os.environ.get("OPENAI_BASE_URL", "").strip():
        llm["base_url"] = os.environ["OPENAI_BASE_URL"].strip()
    if os.environ.get("OPENAI_MODEL", "").strip():
        llm["model"] = os.environ["OPENAI_MODEL"].strip()
    return cfg


def _storage_paths(cfg=None):
    c = cfg or load_cfg()
    st = c.get("storage") or {}
    raw_dir = st.get("data_dir") or "data"
    data_dir = raw_dir if os.path.isabs(raw_dir) else os.path.join(HERE, raw_dir)
    os.makedirs(data_dir, exist_ok=True)
    notes_p = os.path.join(data_dir, st.get("notes_file") or "private_notes.json")
    if not os.path.exists(notes_p):
        with open(notes_p, "w", encoding="utf-8") as f:
            json.dump([], f, ensure_ascii=False, indent=2)
    return {
        "data_dir": data_dir,
        "ledger": os.path.join(data_dir, st.get("ledger_file") or "ledger.jsonl"),
        "notes": notes_p,
        "chains": os.path.join(data_dir, st.get("chains_file") or "annotated_chains.jsonl"),
        "custom_edges": os.path.join(data_dir, st.get("custom_edges_file") or "custom_edges.jsonl"),
        "clicks": os.path.join(data_dir, st.get("clicks_file") or "click_log.jsonl"),
    }


def _get_sandbox_bundle():
    global _SANDBOX_BUNDLE_CACHE
    if _SANDBOX_BUNDLE_CACHE is None and os.path.exists(SANDBOX_DATA_PATH):
        with open(SANDBOX_DATA_PATH, encoding="utf-8") as f:
            _SANDBOX_BUNDLE_CACHE = json.load(f)
    return _SANDBOX_BUNDLE_CACHE or {"bridges": {}, "cards": {}, "transitions": {}}


def get_am():
    global _AM
    if _AM is None:
        from abstract_map.api import AbstractMap
        _AM = AbstractMap.from_config(os.path.join(ROOT, "abstract_map", "config.json"))
    return _AM


def _get_bridges_map():
    global _BRIDGES_MAP_CACHE
    if _BRIDGES_MAP_CACHE is None and os.path.exists(SANDBOX_DATA_PATH):
        with open(SANDBOX_DATA_PATH, encoding="utf-8") as f:
            _BRIDGES_MAP_CACHE = json.load(f).get("bridges", {})
    return _BRIDGES_MAP_CACHE or {}


def get_bridge_catalog_text():
    global _BRIDGE_CATALOG_CACHE
    if _BRIDGE_CATALOG_CACHE is None:
        bdata = _get_bridges_map()
        lines = [f"{bid}:{info.get('name', bid)}" for bid, info in sorted(bdata.items())]
        _BRIDGE_CATALOG_CACHE = " / ".join(lines)
    return _BRIDGE_CATALOG_CACHE or ""


def get_bridge_catalog_detailed():
    global _BRIDGE_DETAIL_CACHE
    if _BRIDGE_DETAIL_CACHE is None:
        bdata = _get_bridges_map()
        lines = [f"{bid} {info.get('name', bid)}：{info.get('one_line', '')}" for bid, info in sorted(bdata.items())]
        _BRIDGE_DETAIL_CACHE = "\n".join(lines)
    return _BRIDGE_DETAIL_CACHE or ""


def _read_jsonl(path):
    rows = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        continue
    return rows


def read_ledger():
    return _read_jsonl(_storage_paths()["ledger"])


def read_chains():
    return _read_jsonl(_storage_paths()["chains"])


def read_custom_edges():
    return _read_jsonl(_storage_paths()["custom_edges"])


def read_notes():
    with open(_storage_paths()["notes"], encoding="utf-8") as f:
        return json.load(f)


def _call_openai_chat(messages, mode="collide", json_mode=False):
    cfg = load_cfg()
    llm = cfg["llm"]
    api_key = (llm.get("api_key") or "").strip()
    if not api_key:
        return None, f"尚未填写 api_key：请打开 web_sandbox/sandbox_config.json 填入 llm.api_key（保存即热生效，无需重启）"
    base_url = (llm.get("base_url") or "https://api.deepseek.com/v1").rstrip("/")
    model = llm.get("model") or "deepseek-chat"
    temp = float(llm.get("temperature_hop" if mode == "hop" else "temperature_collide", 0.7))
    raw_max = int(llm.get("max_tokens_hop" if mode == "hop" else "max_tokens_collide", 2048))
    # Thinking-enabled models (e.g. deepseek-flash / deepseek-reasoner) consume reasoning_tokens inside max_tokens.
    max_tok = max(raw_max, 4096) if any(k in model.lower() for k in ("flash", "reasoner", "r1", "thinking")) else raw_max
    timeout = float(llm.get("timeout_sec", 60))

    def _do_req(limit):
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temp,
            "max_tokens": limit,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        extra = llm.get("extra_body")
        if isinstance(extra, dict) and extra:
            payload.update(extra)
        req = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    raw = _do_req(max_tok)
    choice = raw["choices"][0]
    content = (choice.get("message") or {}).get("content") or ""
    if not content.strip() and choice.get("finish_reason") == "length" and max_tok < 8192:
        raw = _do_req(8192)
        choice = raw["choices"][0]
        content = (choice.get("message") or {}).get("content") or ""
    if not content.strip():
        return None, f"模型 {model} 返回空内容（finish_reason={choice.get('finish_reason')}，可能是思考 token 耗尽，请在 sandbox_config.json 提高 max_tokens 或关闭思考）"
    return {"model": model, "content": content}, None


def call_bare_llm_collision(prompt_text):
    res, err = _call_openai_chat([{"role": "user", "content": prompt_text}], mode="collide")
    if err:
        return {"ok": False, "error": err}
    return {"ok": True, "model": res["model"], "content": res["content"], "output": res["content"]}


LENS_PROMPTS = {
    "incentive": "算利益账本：抛开道德说教，拆穿各方真实激励、成本转嫁与自利算盘",
    "mask": "拆公关画皮：指出包装话术与冰冷现实之间的落差，戳穿谁在拿好听的名词掩盖代价",
    "collide": "跨界硬撞梗：把事件抽干行业名词，与给定现实/影视靶子做结构同构对比并切出本质分水岭",
    "counterfactual": "改前提打脸：顺着给定的外部扰动 Δ 推演事态会怎样反转，同时指出如果撤去该前提会怎么翻车",
}


def call_generator_card(event, lens, delta, target_name, target_event, path_hints, notes):
    lens_desc = LENS_PROMPTS.get(lens, LENS_PROMPTS["incentive"])
    note_txt = ("\n【必须服从的私有注脚】\n" + "\n".join(f"- {n}" for n in notes)) if notes else ""
    target_txt = (
        f"\n【可选参考对标案例（仅在真有结构同构时化用，不贴切直接忽略）】\n{target_name}：{target_event}"
        if target_name else ""
    )
    delta_txt = f"\n【关键前提 / 扰动 Δ】\n{delta}" if delta else ""
    path_txt = f"\n【参考演化方向（勿在正文中暴露任何编号或机械术语）】\n{' → '.join(path_hints)}" if path_hints else ""

    prompt = f"""你是「不明觉厉废话生成器」背后的冷峻评论作者。用户丢进一件现实事件，请按指定视角输出一张凝练、犀利、可截图传播的观点卡片。严格返回合法 JSON，不要 Markdown 代码块。

【现实事件】
{event}

【切入透镜】
{lens_desc}{delta_txt}{path_txt}{target_txt}{note_txt}

硬性写作纪律：
1. 禁用传统成语、禁用“一方面…另一方面…/总的来说/值得深思”、禁用夸张赞叹副词（如“极其/极具”）、严禁输出任何 Bxx 编号；
2. 不硬凑：如果参考案例不贴切，直接自己找更准的日常画面或跨界类比；
3. 严格输出以下 JSON：
{{
  "headline": "一句直击痛点的大字标题（12-22字，不标题党但有刀口）",
  "body": "正文锐评（90-150字，紧咬事件里的具体角色与账本，把底层结构或跨界类比说透）",
  "reversal": "一刀反事实反转（30-55字：只改一个前提条件，指出整件事会在哪一步失效或翻面）",
  "used_case": "实际化用的对照案例名（没有则写空字符串）"
}}"""
    res, err = _call_openai_chat([{"role": "user", "content": prompt}], mode="collide", json_mode=True)
    if err:
        return {"ok": False, "error": err}
    txt = res["content"].strip()
    m = re.search(r"\{[\s\S]*\}", txt)
    if not m:
        return {
            "ok": True,
            "model": res["model"],
            "headline": "现场拆解",
            "body": txt,
            "reversal": "",
            "used_case": target_name or "",
        }
    parsed = json.loads(m.group(0))
    return {
        "ok": True,
        "model": res["model"],
        "headline": parsed.get("headline", ""),
        "body": parsed.get("body", ""),
        "reversal": parsed.get("reversal", ""),
        "used_case": parsed.get("used_case", ""),
    }


def call_llm_route(event, topk=3):
    """LLM 前端编译器：将隐晦事件/典故/原话解压缩并映射到机制原语目录（前缀静态，命中缓存）。"""
    bmap = _get_bridges_map()
    if not bmap or not (event or "").strip():
        return None, "空事件或机制目录未就绪"
    bcount = len(bmap)
    sys_prompt = (
        f"你是社会与系统机制原语编译器（Autoformalizer）。给你一份完整的 {bcount} 个底层结构机制原语目录。\n"
        "任务：把用户输入的现实事件、原话或隐晦梗，先在脑中还原其真实语境与因果结构，再从目录中严格选出最贴合结构本质的 1 到 3 个机制编号（按结构主次排序）。\n"
        "纪律：\n"
        "1. 严禁按字面关键词或反问句式机械匹配；必须先还原原话背后的真实语境、角色激励与因果机制，再对齐原语定义。\n"
        "2. 只能填目录中真实存在的编号。\n"
        f"3. 如果确实存在 {bcount} 机制完全覆盖不了的底层原语缺口，在 missing_primitive 里用一句话写明缺什么原语；若目录已能准确覆盖则留空字符串。\n"
        "4. 严格返回合法 JSON：{\"bridges\":[{\"id\":\"Bxx\",\"reason\":\"<=25字理由\"}],\"missing_primitive\":\"\"}\n\n"
        f"【{bcount} 机制原语目录】\n" + get_bridge_catalog_detailed()
    )
    res, err = _call_openai_chat(
        [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": f"请为以下事件/原话映射最贴合的 1-{topk} 个机制原语：\n{event.strip()}"},
        ],
        mode="hop",
        json_mode=True,
    )
    if err:
        return None, err
    txt = res["content"].strip()
    m = re.search(r"\{[\s\S]*\}", txt)
    if not m:
        return None, "路由返回非 JSON"
    parsed = json.loads(m.group(0))
    raw_list = parsed.get("bridges") or []
    picked = []
    seen = set()
    for item in raw_list:
        bid = (item.get("id") if isinstance(item, dict) else str(item or "")).strip()
        if bid in bmap and bid not in seen:
            seen.add(bid)
            info = bmap[bid]
            picked.append({
                "id": bid,
                "name": info.get("name", bid),
                "one_line": info.get("one_line", ""),
                "reason": (item.get("reason", "") if isinstance(item, dict) else "").strip(),
            })
        if len(picked) >= topk:
            break
    if not picked:
        return None, "LLM 未返回有效机制编号"
    return {
        "ok": True,
        "router": "llm",
        "model": res["model"],
        "seeds": [x["id"] for x in picked],
        "current_bridges": picked,
        "missing_primitive": (parsed.get("missing_primitive") or "").strip(),
    }, None


_BRIDGE_CODE_RE = re.compile(r"(?:[BＢ]\s*[-－]?\s*[0-9０-９]+[a-zA-Z0-9]*)", re.UNICODE)


def _sanitize_public_text(text):
    if not text:
        return ""
    s = _BRIDGE_CODE_RE.sub("", str(text))
    s = re.sub(r"[ \t]{2,}", " ", s)
    return s.strip()


def _new_id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _evict_if_needed_locked():
    while (len(_VIEWS) + len(_HOOKS)) > MAX_STORE_ITEMS and len(_ROOT_ORDER) > 1:
        old_root = _ROOT_ORDER.pop(0)
        drop_views = [vid for vid, v in _VIEWS.items() if v.get("root_id") == old_root]
        drop_set = set(drop_views)
        for vid in drop_views:
            _VIEWS.pop(vid, None)
        drop_hooks = [hid for hid, h in _HOOKS.items() if h.get("view_id") in drop_set]
        for hid in drop_hooks:
            _HOOKS.pop(hid, None)
        for key in list(_EXPAND_CACHE.keys()):
            if key[0] in drop_set:
                _EXPAND_CACHE.pop(key, None)


def _pick_modern_card(bridge_id, exclude_idioms=True, skip_cards=None):
    bundle = _get_sandbox_bundle()
    b = (bundle.get("bridges") or {}).get(bridge_id) or {}
    cards = bundle.get("cards") or {}
    skip = set(skip_cards or [])
    for cid in b.get("cards") or []:
        c = cards.get(cid)
        if not c or cid in skip:
            continue
        if exclude_idioms and c.get("is_idiom"):
            continue
        return cid, c
    return "", None


def _pick_markov_edge(bridge_id, delta="", visited_bridges=None):
    bundle = _get_sandbox_bundle()
    edges = (bundle.get("transitions") or {}).get(bridge_id) or []
    visited = set(visited_bridges or [])
    cands = [ed for ed in edges if ed.get("to") and ed.get("to") not in visited]
    if not cands:
        return None
    if delta:
        dchars = set(delta)
        cands.sort(
            key=lambda ed: (
                len(dchars & set((ed.get("trigger") or "") + (ed.get("to_name") or ""))),
                float(ed.get("prob") or 0.0),
            ),
            reverse=True,
        )
    else:
        cands.sort(key=lambda ed: float(ed.get("prob") or 0.0), reverse=True)
    return cands[0]


def _hook_dedup_key(h):
    return (h.get("kind", ""), h.get("bridge_id", ""), h.get("card_id", ""), (h.get("edge") or {}).get("to", ""))


def _char_bigrams(s):
    clean = re.sub(r"[^\w\u4e00-\u9fff]+", "", (s or "").lower())
    return {clean[i:i + 2] for i in range(len(clean) - 1)} if len(clean) >= 2 else set()


def _title_too_similar(t1, t2):
    g1, g2 = _char_bigrams(t1), _char_bigrams(t2)
    if not g1 or not g2:
        return False
    return (len(g1 & g2) / min(len(g1), len(g2))) >= 0.45


def call_generate_angles(event, delta="", exclude_idioms=True, notes=None, force_bridge="", force_card_id=""):
    """阶段 1：单次轻量调用，先做输入分型与 Soft 倾向判定，再出 2–4 条正交说法概括（真乱码直接拒答）。"""
    ev = (event or "").strip()
    if not ev:
        return {"ok": False, "error": "请先输入一件现实事件或一句原话。"}
    bundle = _get_sandbox_bundle()
    bmap = bundle.get("bridges") or {}
    cards = bundle.get("cards") or {}
    if not bmap:
        return {"ok": False, "error": "机制目录未加载，请先运行 build_bundle.py。"}

    extra_ctx = []
    if delta:
        extra_ctx.append(f"当前关注前提 Δ：{delta}")
    if force_bridge and force_bridge in bmap:
        fb = bmap[force_bridge]
        extra_ctx.append(f"优先围绕机制：{force_bridge} {fb.get('name', '')}（{fb.get('one_line', '')}）")
    if force_card_id and force_card_id in cards:
        fc = cards[force_card_id]
        extra_ctx.append(f"指定跨界对撞案例：{fc.get('name', '')}（{fc.get('event', '')}）")
    if notes:
        extra_ctx.append("私有纠偏注脚：" + "；".join(str(n) for n in notes if str(n).strip()))

    bcount = len(bmap)
    sys_prompt = (
        f"你是社会与系统机制原语编译器与选题编辑。下面给你一份完整的 {bcount} 个底层结构机制原语目录。\n"
        "你必须分两步思考，只输出一次严格合法的 JSON：\n\n"
        "【第一步：输入分型（input_mode）】\n"
        "- gibberish：仅限完全没有语境线索、也没有文化/故障梗特征的纯键盘乱敲或无意义测试串（如“asdfghjkl”“111111”“测试”）→ 不硬套机制，angles 留空数组，在 reject_note 里写一句冷幽默短拒答（<=30字）。\n"
        "  注意：如果“乱码/异常重复/损坏字符”本身就是梗的一部分（例如超长复读串“其极其极其极…猫”、编码乱码“锟斤拷/烫烫烫”、Zalgo 损坏文字如变形的“Just Monika”、防屏蔽变形字），**绝不能判为 gibberish**，也不能忽略异常前缀只看末尾一两个字，必须归入 ambiguous_term 或 opinionated，把“这种异常文本/复读/乱码形式本身”当作关键切口来拆！\n"
        "- ambiguous_term：高压缩短词、多义专名、亚文化梗或“乱码即梗”输入（如“盖尔”“哈基米”“又是类魂”“其极其极…猫”“J̶u̶s̶t̶ M̶o̶n̶i̶k̶a̶”）→ 做**最大正交扇出**：3-4 条说法分别指向完全不同的语境/义项/圈层切面（含异常文本形式本身），供用户点击消歧。\n"
        "- opinionated：已经带明确倾向、情绪或“主事件 + 附带玩梗吐槽”的混合输入 → 做 **Soft 倾向收束 + 主体锁死**：\n"
        "  (a) 所有说法必须始终咬住原事件的核心主体，附带的玩梗/比喻词只能作为切入刀口，**严禁脱离主体去单独评价比喻物本身**；\n"
        "  (b) 前 1-2 条顺着流露的倾向扎深（其中 1 条可以把附带玩梗与主事件咬合写透）；\n"
        "  (c) 必留 1 条切向**当事方/公司/决策者的进退维谷或路径锁定困局**；\n"
        "  (d) 可留 1 条改前提破局/反事实。\n"
        "- neutral：中性完整事件 → 2-4 条互不重叠的不同主体/不同机制切口，宁缺毋滥，绝不把同一个意思换词写两遍。\n\n"
        "【硬性纪律】\n"
        "1. 严禁两条 angle 表达同一个意思或换壳复读；宁可只给 3 条真正正交的，不要为了凑满 4 条注水。\n"
        "2. angles 里的 title（12-26字）**严禁**出现任何 Bxx 编号、机制术语、学术名词或传统成语，必须是大白话观点句。\n"
        "3. 允许大胆猜具体分体/近形词（例如碰到多义名或疑似拼错的专名，直接在各条 title 里点出具体猜测对象让用户选），**严禁**不点具体对象、只套抽象机制定义写“同名副本多/被商家接管”之类的空话。\n"
        "4. 每条 angle 尽量映射到不同的 bridge_id（多义专名无法细分不同桥时可用同一桥但 title 必须明确区分不同具体对象）。\n"
        "5. 严格返回 JSON：\n"
        "{\"input_mode\":\"gibberish|ambiguous_term|opinionated|neutral\","
        "\"stance_hint\":\"<=20字总结输入流露的倾向，无则空串\","
        "\"reject_note\":\"仅 gibberish 时填写，否则空串\","
        "\"bridges\":[{\"id\":\"Bxx\",\"reason\":\"<=20字\"}],"
        "\"angles\":[{\"bridge_id\":\"Bxx\",\"kind\":\"alt_bridge|meme_collide|markov_hop\",\"title\":\"12-26字大白话观点概括\"}],"
        "\"missing_primitive\":\"\"}\n\n"
        f"【{bcount} 机制原语目录】\n" + get_bridge_catalog_detailed()
    )
    user_msg = f"【输入】\n{ev}" + (("\n\n" + "\n".join(extra_ctx)) if extra_ctx else "")
    res, err = _call_openai_chat(
        [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_msg},
        ],
        mode="hop",
        json_mode=True,
    )
    if err:
        return {"ok": False, "error": err}

    txt = res["content"].strip()
    m = re.search(r"\{[\s\S]*\}", txt)
    if not m:
        return {"ok": False, "error": "阶段 1 返回非 JSON 格式"}
    parsed = json.loads(m.group(0))

    input_mode = (parsed.get("input_mode") or "neutral").strip()
    if input_mode not in ("gibberish", "ambiguous_term", "opinionated", "neutral"):
        input_mode = "neutral"
    stance_hint = _sanitize_public_text(parsed.get("stance_hint") or "")
    reject_note = _sanitize_public_text(parsed.get("reject_note") or "")

    # Noise gate: real gibberish / zero-signal test string -> reject cleanly without hallucinating bridges
    if input_mode == "gibberish" and not force_bridge and not force_card_id:
        return {
            "ok": True,
            "model": res["model"],
            "input_mode": "gibberish",
            "reject_note": reject_note or "这串输入里没有具体事件或梗，丢句人话进来再拆。",
            "view_id": "",
            "depth": 0,
            "angles": [],
            "hood": {"bridge_id": "", "seeds": [], "route_candidates": [], "delta": delta, "missing_primitive": ""},
        }

    picked_bridges = []
    seen_b = set()
    if force_bridge and force_bridge in bmap:
        seen_b.add(force_bridge)
        fb = bmap[force_bridge]
        picked_bridges.append({"id": force_bridge, "name": fb.get("name", force_bridge), "one_line": fb.get("one_line", ""), "reason": "里子指定起点"})
    for item in (parsed.get("bridges") or []):
        bid = (item.get("id") if isinstance(item, dict) else str(item or "")).strip()
        if bid in bmap and bid not in seen_b:
            seen_b.add(bid)
            info = bmap[bid]
            picked_bridges.append({
                "id": bid,
                "name": info.get("name", bid),
                "one_line": info.get("one_line", ""),
                "reason": (item.get("reason", "") if isinstance(item, dict) else "").strip(),
            })
        if len(picked_bridges) >= 3:
            break
    if not picked_bridges:
        return {"ok": False, "error": "未能为该事件匹配到有效机制桥。"}

    primary_bid = picked_bridges[0]["id"]
    raw_angles = parsed.get("angles") or []
    hooks_spec = []
    seen_keys = set()
    seen_titles = []
    used_cards = set()
    used_alt_bridges = set()

    if force_card_id and force_card_id in cards:
        fc = cards[force_card_id]
        used_cards.add(force_card_id)
        t0 = _sanitize_public_text(f"把这事跟「{fc.get('name', '')}」硬撞一下，哪儿一模一样？")
        spec = {
            "kind": "meme_collide",
            "bridge_id": fc.get("bridge") if fc.get("bridge") in bmap else primary_bid,
            "card_id": force_card_id,
            "edge": None,
            "delta": delta,
            "title": t0,
        }
        seen_keys.add(_hook_dedup_key(spec))
        seen_titles.append(t0)
        hooks_spec.append(spec)

    for item in raw_angles:
        if not isinstance(item, dict):
            continue
        title = _sanitize_public_text(item.get("title", ""))
        if not title or any(_title_too_similar(title, prev) for prev in seen_titles):
            continue
        bid = (item.get("bridge_id") or "").strip()
        if bid not in bmap:
            bid = primary_bid
        kind = (item.get("kind") or "alt_bridge").strip()
        if kind not in ("alt_bridge", "meme_collide", "markov_hop"):
            kind = "alt_bridge"
        cid = ""
        edge = None
        if kind == "meme_collide":
            cid, _c = _pick_modern_card(bid, exclude_idioms=exclude_idioms, skip_cards=used_cards)
            if not cid:
                for pb in picked_bridges:
                    cid, _c = _pick_modern_card(pb["id"], exclude_idioms=exclude_idioms, skip_cards=used_cards)
                    if cid:
                        bid = pb["id"]
                        break
            if cid:
                used_cards.add(cid)
            else:
                kind = "alt_bridge"
        elif kind == "markov_hop":
            edge = _pick_markov_edge(bid, delta=delta, visited_bridges=[])
            if not edge:
                edge = _pick_markov_edge(primary_bid, delta=delta, visited_bridges=[])
                if edge:
                    bid = primary_bid

        # Prevent same-bridge alt_bridge repetition except for multi-sense ambiguous terms (e.g. "盖尔")
        if kind == "alt_bridge" and input_mode != "ambiguous_term":
            if bid in used_alt_bridges:
                alt = next((pb["id"] for pb in picked_bridges if pb["id"] not in used_alt_bridges), None)
                if alt:
                    bid = alt
                else:
                    continue
            used_alt_bridges.add(bid)

        spec = {
            "kind": kind,
            "bridge_id": bid,
            "card_id": cid,
            "edge": edge,
            "delta": delta,
            "title": title,
        }
        dkey = _hook_dedup_key(spec)
        if dkey in seen_keys:
            continue
        seen_keys.add(dkey)
        seen_titles.append(title)
        hooks_spec.append(spec)
        if len(hooks_spec) >= 4:
            break

    # Only backfill if fewer than 2 valid hooks survived (never pad to 4 with fluff)
    if len(hooks_spec) < 2:
        for pb in picked_bridges:
            if len(hooks_spec) >= 2:
                break
            t = _sanitize_public_text(pb.get("reason") or "")
            if not t or any(_title_too_similar(t, prev) for prev in seen_titles):
                continue
            spec = {
                "kind": "alt_bridge",
                "bridge_id": pb["id"],
                "card_id": "",
                "edge": None,
                "delta": delta,
                "title": t,
            }
            if _hook_dedup_key(spec) not in seen_keys:
                seen_keys.add(_hook_dedup_key(spec))
                seen_titles.append(t)
                hooks_spec.append(spec)

    view_id = _new_id("v")
    hood = {
        "bridge_id": primary_bid,
        "seeds": [x["id"] for x in picked_bridges],
        "route_candidates": picked_bridges,
        "edge": None,
        "delta": delta,
        "input_mode": input_mode,
        "stance_hint": stance_hint,
        "missing_primitive": (parsed.get("missing_primitive") or "").strip(),
    }
    public_angles = []
    with _STORE_LOCK:
        _ROOT_ORDER.append(view_id)
        hook_ids = []
        for spec in hooks_spec:
            hid = _new_id("h")
            hook_ids.append(hid)
            _HOOKS[hid] = {
                "id": hid,
                "view_id": view_id,
                "root_id": view_id,
                **spec,
            }
            public_angles.append({"id": hid, "title": spec["title"]})
        _VIEWS[view_id] = {
            "view_id": view_id,
            "root_id": view_id,
            "parent_view_id": "",
            "depth": 0,
            "event": ev,
            "delta": delta,
            "exclude_idioms": bool(exclude_idioms),
            "notes": list(notes or []),
            "hook_ids": hook_ids,
            "visited_keys": [],
            "bridge_path": [primary_bid],
            "prev_headline": "",
            "input_mode": input_mode,
            "stance_hint": stance_hint,
            "hood": hood,
            "model": res["model"],
        }
        _evict_if_needed_locked()

    return {
        "ok": True,
        "model": res["model"],
        "input_mode": input_mode,
        "reject_note": "",
        "view_id": view_id,
        "depth": 0,
        "angles": public_angles,
        "hood": hood,
    }


MAX_EXPAND_DEPTH = 3

_DOMAIN_FOCUS = {
    "D1": "信息差、信号真伪、筛选成本与多方协调瓶颈（讲清谁看得见、谁被蒙在鼓里、为什么信号失真）",
    "D2": "具体角色的收益公式、成本转嫁与委托-代理激励错位（讲清谁出钱、谁出力、谁坐收渔利）",
    "D3": "系统正负反馈、生态选择压与资源硬边界（讲清为什么劣币驱逐良币或卷死原创）",
    "D4": "群体观望、认知偏差与个体理性如何合力推向荒诞均衡（讲清每个人的小算盘怎么凑出集体的僵局）",
    "D5": "圈层狗哨、语境漂移与名实定义攻防（先接准原语境，一句话带过词义源头怎么被洗掉或改写，讲透两拨人为什么鸡同鸭讲；不要强行硬算金钱账本，也不要写百科长文）",
    "D6": "规则顺序与激励相容巧解（讲清为什么改一条小规则比道德呼吁或加监工更管用）",
    "D7": "数理统计、系统架构、权源承认与逻辑边界硬约束（直指存量自噬、权源吊销、先验概率、聚合翻转、目标互斥或定义外延归零等硬结构，用人话讲清前提怎么崩或怎么翻转；严禁滑回‘劣币驱逐良币’或硬算金钱账本）",
}


def _select_next_edges(view, hook, limit=2):
    bundle = _get_sandbox_bundle()
    bmap = bundle.get("bridges") or {}
    active_bid = hook.get("bridge_id") or (view.get("hood") or {}).get("bridge_id") or ""
    if hook.get("kind") == "markov_hop" and (hook.get("edge") or {}).get("to") in bmap:
        active_bid = hook["edge"]["to"]
    if not active_bid:
        return []
    visited_bids = set(view.get("bridge_path") or []) | {k[1] for k in (view.get("visited_keys") or []) if k[1]} | {active_bid}
    edges = (bundle.get("transitions") or {}).get(active_bid) or []
    cands = [ed for ed in edges if ed.get("to") and ed.get("to") not in visited_bids]
    cands.sort(key=lambda ed: (1 if ed.get("trigger") else 0, float(ed.get("prob") or 0.0)), reverse=True)
    return cands[:limit]


def _build_expand_prompt(view, hook, fmt="card"):
    bundle = _get_sandbox_bundle()
    bmap = bundle.get("bridges") or {}
    cards = bundle.get("cards") or {}
    target_bid = hook.get("bridge_id") or ""
    if hook.get("kind") == "markov_hop" and (hook.get("edge") or {}).get("to") in bmap:
        target_bid = hook["edge"]["to"]
    b = bmap.get(target_bid) or bmap.get(hook.get("bridge_id") or "") or {}
    domain_id = b.get("domain_id") or ""
    focus_rule = _DOMAIN_FOCUS.get(domain_id, "紧咬事件里的具体角色、互动结构与核心矛盾，把底层逻辑写透")

    cid = hook.get("card_id") or ""
    c = cards.get(cid) if cid else None
    edge = hook.get("edge")
    notes = view.get("notes") or []
    next_depth = int(view.get("depth", 0)) + 1
    input_mode = view.get("input_mode") or "neutral"
    stance_hint = view.get("stance_hint") or ""

    ctx_lines = [
        f"【原始输入】\n{view.get('event', '')}",
        f"【本篇必须围绕的切口说法】\n{hook.get('title', '')}",
        f"【本篇所属分析焦点】\n{focus_rule}",
    ]
    if stance_hint:
        ctx_lines.append(f"【原始输入流露的倾向参考】\n{stance_hint}")
    if input_mode == "ambiguous_term":
        ctx_lines.append("【多义词消歧定位】本篇只针对上面选中的那个具体语境/义项展开，不把别的义项混进来，保持信息粒度克制。")
    elif next_depth == 1:
        ctx_lines.append("【第 1 跳定位】紧咬原事件的核心主体，把这一面写透；若输入带玩梗比喻词，把它和原主体咬合起来写，绝不脱离主体去单独评价比喻物。")
    else:
        prev_hl = view.get("prev_headline") or ""
        bridge_hint = f"承接上一篇「{prev_hl}」，" if prev_hl else ""
        ctx_lines.append(f"【第 {next_depth} 跳深挖】{bridge_hint}顺着当前切口把推演再往前推一层（允许自然引入演化后果或跨域同构类比）。")

    if b:
        ctx_lines.append(f"【底层机制参考（严禁在正文中写出编号或术语名称）】\n{b.get('one_line', '')}")
    if c:
        ctx_lines.append(
            f"【可化用的现实/影视对标案例（仅在贴合时自然化用，不硬凑）】\n{c.get('name', '')}：{c.get('event', '')}"
        )
    if edge:
        to_b = bmap.get(edge.get("to") or "") or {}
        trig_hint = _sanitize_public_text(edge.get("trigger") or "")
        ctx_lines.append(
            "【演化走向参考】\n"
            + (f"触发条件：{trig_hint}\n" if trig_hint else "")
            + f"下一层结构：{to_b.get('one_line', '')}"
        )
    if hook.get("delta") or view.get("delta"):
        ctx_lines.append(f"【关注的前提 Δ】\n{hook.get('delta') or view.get('delta')}")
    if notes:
        ctx_lines.append("【必须服从的私有纠偏注脚】\n" + "\n".join(f"- {n}" for n in notes))

    followup_rule = ""
    if next_depth < MAX_EXPAND_DEPTH:
        next_edges = _select_next_edges(view, hook, limit=2)
        if next_edges:
            edge_hints = []
            for idx, ed in enumerate(next_edges, 1):
                tb = bmap.get(ed.get("to") or "") or {}
                cue = _sanitize_public_text(ed.get("trigger") or tb.get("one_line") or "")
                edge_hints.append(f"{idx}. {cue}")
            ctx_lines.append(
                "【下一跳隐式延伸素材（仅用于写末尾“延伸：”行，严禁照抄其中学术词；若原始输入属于虚构作品/概念辨析，延伸必须紧贴原作品或概念语境，禁止硬拉去现实职场流程）】\n"
                + "\n".join(edge_hints)
            )
            followup_rule = (
                "\n延伸：<14-24字结合本事件的大白话延伸钩子，对应延伸素材 1，像“你可能还想看”的标题，禁止学术词>\n"
                + ("延伸：<14-24字结合本事件的大白话延伸钩子，对应延伸素材 2，禁止学术词>" if len(next_edges) > 1 else "")
            )

    if fmt == "script":
        format_spec = (
            "标题：<12-22字适合视频号/B站封面的强钩子标题>\n\n"
            "[0-3s 钩子]\n<25-45字开场口播词，第一秒直切痛点或荒诞感，不废话不问好>\n\n"
            "[主体拆解 · 同构二创]\n<320-480字口语化短句口播稿：把核心机制拆透，自然穿插经典影视/历史/日常同构对照，在关键转折处用 2-3 处简短 [画面：...] 提示配图或剪辑素材；句短有节奏，念出来顺口，不写书面长难句>\n\n"
            "[结尾留评]\n<40-70字收束口播：顺势抛一个能引发评论区站队讨论的具体问题>\n\n"
            "反事实：<30-60字，只改一个前提条件，指出整件事会在哪一步反转或失效>"
            + followup_rule
        )
        role_line = "你是擅长“同构二创 + 犀利口播”的短视频编导（视频号 / B站 60–90 秒风格）。请围绕指定切口，直接写出可念可拍的口播脚本。"
    else:
        format_spec = (
            "标题：<12-24字直击痛点的大字标题>\n\n"
            "<95-160字正文锐评，紧贴本篇分析焦点，把这一面写透、信息粒度克制不塞爆>\n\n"
            "反事实：<30-60字，只改一个前提条件或传播节点，指出局面会在哪一步反转或失效>"
            + followup_rule
        )
        role_line = "你是冷峻、凝练的现实拆解作者。请围绕指定切口与分析焦点，把这一层观点写透。"

    prompt = (
        role_line + "\n\n"
        + "\n\n".join(ctx_lines)
        + "\n\n硬性输出格式与写作纪律：\n"
        "1. 不要输出 JSON，不要 Markdown 代码块，不要任何 Bxx 编号或机制术语。\n"
        "2. 禁用传统成语、禁用“一方面…另一方面…/总的来说/值得深思”、禁用“极其/极具/极强”等夸张副词。\n"
        "3. 禁止拿抽象机制定义打空拳：涉及多义/同名/疑似拼错专名时，必须点出具体对象或可能原词再评；严禁凭空虚构“原本有固定用法、后来被商家/平台接管”之类的万能套话。\n"
        "4. 严格按以下纯文本格式输出：\n"
        + format_spec
    )
    return [{"role": "user", "content": prompt}]


def _parse_expand_text(raw_text, fallback_title=""):
    txt = _sanitize_public_text((raw_text or "").replace("\r\n", "\n").strip())
    if not txt:
        return None
    lines = [ln.strip() for ln in txt.split("\n") if ln.strip()]
    headline = ""
    reversal = ""
    followups = []
    body_lines = []

    for idx, ln in enumerate(lines):
        if idx == 0 and re.match(r"^(?:标题|主标题)[：:]\s*", ln):
            headline = re.sub(r"^(?:标题|主标题)[：:]\s*", "", ln).strip()
        elif idx == 0 and len(lines) >= 2 and len(ln) <= 36 and not re.match(r"^(?:反事实|反转|延伸)", ln):
            headline = ln.strip("#* 《》\"'")
        elif re.match(r"^(?:反事实一刀|反事实|反转)[：:]\s*", ln):
            reversal = re.sub(r"^(?:反事实一刀|反事实|反转)[：:]\s*", "", ln).strip()
        elif re.match(r"^(?:延伸|你可能还想看)[0-9０-９]*[：:]\s*", ln):
            ft = re.sub(r"^(?:延伸|你可能还想看)[0-9０-９]*[：:]\s*", "", ln).strip()
            if ft:
                followups.append(ft)
        else:
            body_lines.append(ln)

    body = "\n\n".join(body_lines).strip()
    if not body and headline:
        body = headline
        headline = _sanitize_public_text(fallback_title) or "观点拆解"
    if not headline:
        headline = _sanitize_public_text(fallback_title) or "观点拆解"
    if not body:
        return None
    return {
        "headline": headline,
        "body": body,
        "reversal": reversal,
        "followups": followups[:2],
    }


def _register_child_view(parent_view, hook, parsed, model, fmt="card"):
    bundle = _get_sandbox_bundle()
    bmap = bundle.get("bridges") or {}
    cards = bundle.get("cards") or {}

    child_id = _new_id("v")
    depth = int(parent_view.get("depth", 0)) + 1
    visited_keys = list(parent_view.get("visited_keys") or [])
    cur_key = _hook_dedup_key(hook)
    if cur_key not in visited_keys:
        visited_keys.append(cur_key)

    active_bid = hook.get("bridge_id") or (parent_view.get("hood") or {}).get("bridge_id") or ""
    if hook.get("kind") == "markov_hop" and (hook.get("edge") or {}).get("to") in bmap:
        active_bid = hook["edge"]["to"]

    bridge_path = list(parent_view.get("bridge_path") or [])
    if active_bid and (not bridge_path or bridge_path[-1] != active_bid):
        bridge_path.append(active_bid)

    hood = {
        "bridge_id": active_bid,
        "bridge_path": bridge_path,
        "seeds": (parent_view.get("hood") or {}).get("seeds") or ([active_bid] if active_bid else []),
        "route_candidates": (parent_view.get("hood") or {}).get("route_candidates") or [],
        "edge": hook.get("edge"),
        "card_id": hook.get("card_id") or "",
        "delta": hook.get("delta") or parent_view.get("delta") or "",
        "input_mode": parent_view.get("input_mode") or "neutral",
        "stance_hint": parent_view.get("stance_hint") or "",
        "missing_primitive": (parent_view.get("hood") or {}).get("missing_primitive") or "",
    }

    related_specs = []
    seen_keys = set(visited_keys)
    seen_titles = [parsed["headline"]]
    used_cards = {hook.get("card_id") or ""}

    if depth < MAX_EXPAND_DEPTH:
        # 1) Inherit remaining unclicked sibling angles from parent
        sibling_cap = 2 if depth == 1 else 1
        for shid in parent_view.get("hook_ids") or []:
            if len(related_specs) >= sibling_cap:
                break
            if shid == hook["id"]:
                continue
            sh = _HOOKS.get(shid)
            if not sh:
                continue
            skey = _hook_dedup_key(sh)
            stitle = _sanitize_public_text(sh.get("title", ""))
            if skey in seen_keys or not stitle or any(_title_too_similar(stitle, p) for p in seen_titles):
                continue
            seen_keys.add(skey)
            seen_titles.append(stitle)
            if sh.get("card_id"):
                used_cards.add(sh["card_id"])
            related_specs.append({
                "kind": sh.get("kind", "alt_bridge"),
                "bridge_id": sh.get("bridge_id", active_bid),
                "card_id": sh.get("card_id", ""),
                "edge": sh.get("edge"),
                "delta": sh.get("delta", ""),
                "title": stitle,
            })

        # 2) Bind LLM-written fluent follow-up hooks directly onto real next-hop Markov edges (zero academic paste!)
        next_edges = _select_next_edges(parent_view, hook, limit=2)
        llm_followups = parsed.get("followups") or []
        for idx, ft in enumerate(llm_followups):
            if len(related_specs) >= 4:
                break
            title = _sanitize_public_text(ft)
            if not title or any(_title_too_similar(title, p) for p in seen_titles):
                continue
            ed = next_edges[idx] if idx < len(next_edges) else None
            spec = {
                "kind": "markov_hop" if ed else "alt_bridge",
                "bridge_id": active_bid,
                "card_id": "",
                "edge": ed,
                "delta": hood["delta"],
                "title": title,
            }
            if _hook_dedup_key(spec) not in seen_keys:
                seen_keys.add(_hook_dedup_key(spec))
                seen_titles.append(title)
                related_specs.append(spec)

        # 3) Optional unused modern meme/case analogy if we still have fewer than 3 hooks
        if len(related_specs) < 3 and active_bid:
            cid, cobj = _pick_modern_card(active_bid, exclude_idioms=parent_view.get("exclude_idioms", True), skip_cards=used_cards)
            if cid and cobj:
                active_dom = (bmap.get(active_bid) or {}).get("domain_id") or ""
                title_tpl = (
                    f"这和「{cobj.get('name', '')}」的跑偏路数怎么一模一样？"
                    if active_dom == "D5"
                    else f"这和「{cobj.get('name', '')}」背后是同一套账本？"
                )
                title = _sanitize_public_text(title_tpl)
                spec = {
                    "kind": "meme_collide",
                    "bridge_id": active_bid,
                    "card_id": cid,
                    "edge": None,
                    "delta": hood["delta"],
                    "title": title,
                }
                if _hook_dedup_key(spec) not in seen_keys and not any(_title_too_similar(title, p) for p in seen_titles):
                    seen_keys.add(_hook_dedup_key(spec))
                    seen_titles.append(title)
                    used_cards.add(cid)
                    related_specs.append(spec)

    public_related = []
    with _STORE_LOCK:
        child_hids = []
        for spec in related_specs[:4]:
            nhid = _new_id("h")
            child_hids.append(nhid)
            _HOOKS[nhid] = {
                "id": nhid,
                "view_id": child_id,
                "root_id": parent_view["root_id"],
                **spec,
            }
            public_related.append({"id": nhid, "title": spec["title"]})

        _VIEWS[child_id] = {
            "view_id": child_id,
            "root_id": parent_view["root_id"],
            "parent_view_id": parent_view["view_id"],
            "depth": depth,
            "event": parent_view["event"],
            "delta": hood["delta"],
            "exclude_idioms": parent_view.get("exclude_idioms", True),
            "notes": list(parent_view.get("notes") or []),
            "hook_ids": child_hids,
            "visited_keys": visited_keys,
            "bridge_path": bridge_path,
            "prev_headline": parsed["headline"],
            "input_mode": parent_view.get("input_mode") or "neutral",
            "stance_hint": parent_view.get("stance_hint") or "",
            "hood": hood,
            "model": model,
        }
        payload = {
            "ok": True,
            "view_id": child_id,
            "parent_view_id": parent_view["view_id"],
            "source_view_id": parent_view["view_id"],
            "source_hook_id": hook["id"],
            "format": fmt,
            "depth": depth,
            "model": model,
            "card": {
                "headline": parsed["headline"],
                "body": parsed["body"],
                "reversal": parsed["reversal"],
                "used_case": (cards.get(hook.get("card_id") or "") or {}).get("name", ""),
            },
            "related": public_related,
            "hood": hood,
        }
        _EXPAND_CACHE[(parent_view["view_id"], hook["id"], fmt)] = payload
        _evict_if_needed_locked()
    return payload


def call_expand_hook(view_id, hook_id, fmt="card"):
    """统一整段展开接口：支持短卡（card）与 60-90s 视频号口播脚本（script），按 (view_id, hook_id, fmt) 缓存与并发去重。"""
    fmt = "script" if fmt == "script" else "card"
    key = (view_id, hook_id, fmt)
    with _STORE_LOCK:
        view = _VIEWS.get(view_id)
        hook = _HOOKS.get(hook_id)
        if not view or not hook or hook.get("view_id") != view_id:
            return {"ok": False, "error": "该说法已过期或不存在，请重新点击「出说法」。"}
        cached = _EXPAND_CACHE.get(key)
        if cached:
            return cached
        inflight = _INFLIGHT.get(key)
        if inflight is None:
            inflight = threading.Event()
            _INFLIGHT[key] = inflight
            is_owner = True
        else:
            is_owner = False
        view_copy, hook_copy = dict(view), dict(hook)

    if not is_owner:
        inflight.wait(timeout=90)
        with _STORE_LOCK:
            cached = _EXPAND_CACHE.get(key)
        if cached:
            return cached
        return call_expand_hook(view_id, hook_id, fmt=fmt)

    try:
        msgs = _build_expand_prompt(view_copy, hook_copy, fmt=fmt)
        res, err = _call_openai_chat(msgs, mode="collide", json_mode=False)
        if err:
            return {"ok": False, "error": err}
        parsed = _parse_expand_text(res["content"], fallback_title=hook_copy.get("title", ""))
        if not parsed:
            return {"ok": False, "error": "模型未返回有效论述内容。"}
        return _register_child_view(view_copy, hook_copy, parsed, res["model"], fmt=fmt)
    finally:
        with _STORE_LOCK:
            ev_obj = _INFLIGHT.pop(key, None)
        if ev_obj:
            ev_obj.set()


def log_click_event(data, now):
    view_id = (data.get("view_id") or "").strip()
    hook_id = (data.get("hook_id") or "").strip()
    with _STORE_LOCK:
        hook = dict(_HOOKS.get(hook_id) or {})
        view = dict(_VIEWS.get(view_id) or {})
    rec = {
        "ts": now,
        "interaction_id": (data.get("interaction_id") or "").strip(),
        "view_id": view_id,
        "hook_id": hook_id,
        "depth": int(view.get("depth", 0)) + 1,
        "bridge_path": list(view.get("bridge_path") or []),
        "cached": bool(data.get("cached", False)),
        "event": view.get("event", ""),
        "kind": hook.get("kind", ""),
        "bridge_id": hook.get("bridge_id", ""),
        "card_id": hook.get("card_id", ""),
        "edge_to": (hook.get("edge") or {}).get("to", ""),
        "title": hook.get("title", ""),
    }
    with open(_storage_paths()["clicks"], "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return {"ok": True}


def call_llm_hop(event, cur_bridge, cur_name, cur_one_line, delta, visited):
    catalog = get_bridge_catalog_text()
    prompt = f"""你在为一个反事实社会机制沙盘补齐缺失的单跳演化边。请严格输出合法 JSON，不要任何 Markdown 代码块或多余解释。

【当前事件 S0】
{event or '（未提供具体事件，按当前机制一般结构推演）'}

【当前所处节点】
{cur_bridge} {cur_name}：{cur_one_line}
（已走过节点，禁止重复：{', '.join(visited or [])}）

【用户施加的扰动 / 前提 Δ】
{delta or '未指定具体 Δ，请自行构造一对最尖锐的“规则修复(+Δ) vs 放任恶化(-Δ)”反事实分叉'}

【可选的已知机制编号（若高度贴合请选用其编号，若确实落不进则填 "NEW"）】
{catalog}

请输出如下 JSON（每条 trigger ≤ 45 字，严禁成语套话和“信息茧房/信任崩塌”万能废话）：
{{
  "plus": {{
    "to": "已知桥编号或NEW",
    "to_name": "下一跳机制名（6-12字）",
    "edge_type": "remediation / deterioration / retaliation / narrative / same_structure 五选一",
    "trigger": "在 +Δ 成立时为什么会跳向这一步的具体因果（≤45字）",
    "one_line": "该机制的一句话定义（≤35字）"
  }},
  "minus": {{
    "to": "已知桥编号或NEW",
    "to_name": "撤去或反转 Δ 后的下一跳机制名（6-12字）",
    "edge_type": "remediation / deterioration / retaliation / narrative / same_structure 五选一",
    "trigger": "撤去或反转 Δ 后为什么会跳向这一步的具体因果（≤45字）",
    "one_line": "该机制的一句话定义（≤35字）"
  }}
}}"""
    res, err = _call_openai_chat([{"role": "user", "content": prompt}], mode="hop", json_mode=True)
    if err:
        return {"ok": False, "error": err}
    txt = res["content"].strip()
    m = re.search(r"\{[\s\S]*\}", txt)
    if not m:
        return {"ok": False, "error": "LLM 返回非 JSON 格式", "raw": txt}
    parsed = json.loads(m.group(0))
    return {"ok": True, "model": res["model"], "plus": parsed.get("plus"), "minus": parsed.get("minus")}


class SandboxHandler(BaseHTTPRequestHandler):
    def _cors_headers(self):
        origin = (load_cfg().get("server") or {}).get("cors_origin", "*")
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_json(self, obj, code=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self):
        n = int(self.headers.get("Content-Length", "0") or 0)
        return json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}

    def log_message(self, fmt, *args):
        sys.stderr.write("[sandbox] " + (fmt % args) + "\n")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors_headers()
        self.end_headers()

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            if not os.path.exists(HTML_PATH):
                self._send_json({"error": "sandbox_standalone.html not built; run build_bundle.py"}, 500)
                return
            raw = open(HTML_PATH, "rb").read()
            self.send_response(200)
            self._cors_headers()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        elif self.path == "/api/health":
            cfg = load_cfg()
            llm = cfg["llm"]
            self._send_json({
                "ok": True,
                "mode": "server",
                "has_llm_key": bool((llm.get("api_key") or "").strip()),
                "provider": llm.get("provider", ""),
                "model": llm.get("model", ""),
                "config_file": os.path.basename(_CFG_PATH),
                "sandbox": cfg.get("sandbox") or {},
            })
        elif self.path == "/api/state":
            self._send_json({
                "ledger": read_ledger(),
                "notes": read_notes(),
                "chains": read_chains(),
                "custom_edges": read_custom_edges(),
            })
        elif self.path == "/api/data":
            if os.path.exists(SANDBOX_DATA_PATH):
                with open(SANDBOX_DATA_PATH, encoding="utf-8") as f:
                    self._send_json(json.load(f))
            else:
                self._send_json({"error": "sandbox_data.json missing"}, 404)
        else:
            self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        try:
            data = self._read_body()
            now = datetime.datetime.now().isoformat(timespec="seconds")
            paths = _storage_paths()
            if self.path == "/api/ledger":
                rec = dict(data) if isinstance(data, dict) else {}
                rec.setdefault("ts", now)
                rec.setdefault("created_at", now)
                with open(paths["ledger"], "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                self._send_json({"ok": True, "count": len(read_ledger())})
            elif self.path == "/api/chains":
                rec = dict(data) if isinstance(data, dict) else {}
                rec.setdefault("ts", now)
                rec.setdefault("created_at", now)
                with open(paths["chains"], "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                self._send_json({"ok": True, "count": len(read_chains())})
            elif self.path == "/api/custom_edges":
                rec = dict(data) if isinstance(data, dict) else {}
                rec.setdefault("ts", now)
                rec.setdefault("created_at", now)
                with open(paths["custom_edges"], "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                self._send_json({"ok": True, "count": len(read_custom_edges())})
            elif self.path == "/api/angles":
                out = call_generate_angles(
                    event=data.get("event", ""),
                    delta=data.get("delta", ""),
                    exclude_idioms=bool(data.get("exclude_idioms", True)),
                    notes=data.get("notes") or [],
                    force_bridge=(data.get("force_bridge") or "").strip(),
                    force_card_id=(data.get("force_card_id") or "").strip(),
                )
                self._send_json(out, 200 if out.get("ok") else 400)
            elif self.path == "/api/expand":
                out = call_expand_hook(
                    view_id=(data.get("view_id") or "").strip(),
                    hook_id=(data.get("hook_id") or "").strip(),
                    fmt=(data.get("format") or "card").strip(),
                )
                self._send_json(out, 200 if out.get("ok") else 400)
            elif self.path == "/api/click":
                out = log_click_event(data if isinstance(data, dict) else {}, now)
                self._send_json(out)
            elif self.path == "/api/generate":
                out = call_generator_card(
                    event=data.get("event", ""),
                    lens=data.get("lens", "incentive"),
                    delta=data.get("delta", ""),
                    target_name=data.get("target_name", ""),
                    target_event=data.get("target_event", ""),
                    path_hints=data.get("path_hints") or [],
                    notes=data.get("notes") or [],
                )
                self._send_json(out, 200 if out.get("ok") else 400)
            elif self.path == "/api/notes":
                notes = read_notes()
                nid = (data.get("id") or "").strip()
                ent = (data.get("keyword") or data.get("entity") or "").strip()
                txt = (data.get("note") or "").strip()
                deleted = bool(data.get("deleted", False))
                if nid or (ent and txt):
                    key = nid or ent
                    notes = [n for n in notes if (n.get("id") or n.get("entity") or n.get("keyword")) != key]
                    if not deleted:
                        notes.insert(0, {
                            "id": nid or key,
                            "keyword": ent,
                            "entity": ent,
                            "note": txt,
                            "ts": now,
                            "updated_at": data.get("updated_at") or now,
                        })
                    with open(paths["notes"], "w", encoding="utf-8") as f:
                        json.dump(notes, f, ensure_ascii=False, indent=2)
                self._send_json({"ok": True, "notes": notes})
            elif self.path == "/api/route":
                ev = data.get("event", "")
                vw = data.get("view") or None
                ex = data.get("exclude_idioms", True)
                use_bge_only = bool(data.get("bge_only", False))
                routed = None
                if not use_bge_only:
                    routed, _err = call_llm_route(ev, topk=3)
                if routed:
                    self._send_json(routed)
                else:
                    am = get_am()
                    fc = am.forecast(ev, vw, topk=3, hops=1, exclude_idioms=ex)
                    self._send_json({
                        "ok": True,
                        "router": "bge",
                        "seeds": [b["id"] for b in fc["current_bridges"]],
                        "current_bridges": fc["current_bridges"],
                        "current_cards": fc["current_cards"],
                        "missing_primitive": "",
                    })
            elif self.path == "/api/hop":
                am = get_am()
                seeds = data.get("seeds") or []
                trig = data.get("trigger") or None
                ex = data.get("exclude_idioms", True)
                res = am.retriever.predict_next_hops(seeds, topk=6, hops=1, trigger=trig, exclude_idioms=ex)
                hops = []
                for h in res:
                    v0 = (h.get("via") or [{}])[0]
                    hops.append({
                        "to": h["bridge"],
                        "to_name": h["name"],
                        "prob": h["prob"],
                        "edge_type": v0.get("edge_type", ""),
                        "trigger": v0.get("trigger") or ((v0.get("operators") or [""])[0]),
                        "operators": v0.get("operators") or [],
                        "cond_score": h.get("cond_score"),
                    })
                self._send_json({"ok": True, "hops": hops, "next_hops": res})
            elif self.path == "/api/llm_hop":
                out = call_llm_hop(
                    event=data.get("event", ""),
                    cur_bridge=data.get("current_bridge", ""),
                    cur_name=data.get("current_name", ""),
                    cur_one_line=data.get("current_one_line", ""),
                    delta=data.get("delta", ""),
                    visited=data.get("visited") or [],
                )
                self._send_json(out, 200 if out.get("ok") else 400)
            elif self.path == "/api/collide":
                out = call_bare_llm_collision(data.get("prompt", ""))
                self._send_json(out, 200 if out.get("ok") else 400)
            else:
                self._send_json({"error": "not found"}, 404)
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)}, 500)


def main():
    global _CFG_PATH
    ap = argparse.ArgumentParser(description="Interactive Mechanism Sandbox Server")
    ap.add_argument("--config", default=DEFAULT_CFG_PATH, help="sandbox_config.json 路径")
    ap.add_argument("--host", default=None)
    ap.add_argument("--port", type=int, default=None)
    args = ap.parse_args()
    _CFG_PATH = args.config
    cfg = load_cfg()
    host = args.host or (cfg.get("server") or {}).get("host", "127.0.0.1")
    port = args.port or int((cfg.get("server") or {}).get("port", 8765))
    _storage_paths(cfg)
    if (cfg.get("sandbox") or {}).get("auto_load_bge_on_start"):
        get_am()
    srv = ThreadingHTTPServer((host, port), SandboxHandler)
    print(f"Sandbox server listening on http://{host}:{port} (config={_CFG_PATH})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
