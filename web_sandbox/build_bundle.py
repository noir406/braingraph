# -*- coding: utf-8 -*-
"""Compile frozen abstract-map-v2 assets into web_sandbox/sandbox_data.json and standalone HTML."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from abstract_map.config import Config
from abstract_map.data import Cards, Bridges
from abstract_map.quality import Quality


def build_data():
    cfg = Config(os.path.join(ROOT, "abstract_map", "config.json"))
    cards = Cards(cfg.cards)
    bridges = Bridges(cfg.bridges)
    quality = Quality(cfg, cfg.bridges)

    with open(os.path.join(ROOT, "audit_v1", "experiments", "theoretical_matrix", "backbone_matrix_v2.json"), encoding="utf-8") as f:
        matrix = json.load(f)
    with open(os.path.join(ROOT, "abstract_map", "data", "bridge_chains.json"), encoding="utf-8") as f:
        chains_doc = json.load(f)
    with open(os.path.join(ROOT, "audit_v1", "bridge_names.json"), encoding="utf-8") as f:
        bnames = json.load(f)["bridges"]
    with open(cfg.bridges, encoding="utf-8") as f:
        braw = json.load(f)

    # Map each leaf bridge -> domain_id, domain_name, cell_theory
    bridge_domain = {}
    domains_out = []
    for dom in matrix.get("domains", []):
        did = dom["domain_id"]
        dname = dom["name"].split("（")[0]
        domains_out.append({"id": did, "name": dname, "full_name": dom["name"]})
        for ax in dom.get("axes", []):
            for cell in ax.get("cells", []):
                bids = []
                if cell.get("target_bridge"):
                    bids.append(cell["target_bridge"])
                for eb in cell.get("existing_bridges") or []:
                    if isinstance(eb, str):
                        bids.append(eb.split()[0])
                for sb in cell.get("sub_bridges") or []:
                    if isinstance(sb, str):
                        bids.append(sb.split()[0])
                    elif isinstance(sb, dict) and sb.get("id"):
                        bids.append(sb["id"])
                for b in bids:
                    if b and b not in bridge_domain:
                        bridge_domain[b] = {
                            "domain_id": did,
                            "domain_name": dname,
                            "axis": ax.get("axis_name", ""),
                            "theory": cell.get("theory_name", ""),
                            "direction_pole": cell.get("direction_pole", ""),
                        }

    # Build active leaf bridges + their cards (marking is_idiom)
    leaf_ids = [
        b for b, info in braw.items()
        if isinstance(info, dict) and not info.get("container") and b != "BOUND"
    ]
    bridges_out = {}
    cards_out = {}
    for cid in cards.order:
        c = cards.get(cid)
        if not c or quality.is_deprecated(cid):
            continue
        is_idiom = quality.is_idiom_card(cid, c)
        cards_out[cid] = {
            "id": cid,
            "name": c.get("name", cid),
            "bridge": quality.canonical_bridge(cid),
            "source_type": c.get("source_type", ""),
            "application": c.get("application", ""),
            "irony_slot": c.get("irony_slot", ""),
            "event": c.get("event", ""),
            "status": quality.status(cid),
            "is_idiom": is_idiom,
        }

    for b in sorted(leaf_ids):
        bm = bnames.get(b, {})
        mems = [cid for cid in bridges.members(b) if cid in cards_out]
        reps = [cid for cid in quality.representatives(b, 5) if cid in mems]
        ordered_mems = reps + [cid for cid in mems if cid not in reps]
        dinfo = bridge_domain.get(b, {"domain_id": "OTHER", "domain_name": "其他", "axis": "", "theory": "", "direction_pole": ""})
        bridges_out[b] = {
            "id": b,
            "name": bm.get("name", b),
            "one_line": bm.get("one_line", ""),
            "domain_id": dinfo["domain_id"],
            "domain_name": dinfo["domain_name"],
            "theory": dinfo["theory"],
            "direction_pole": dinfo["direction_pole"],
            "cards": ordered_mems,
            "modern_count": sum(1 for cid in ordered_mems if not cards_out[cid]["is_idiom"]),
        }

    # Markov transitions (only active leaf -> active leaf)
    leaf_set = set(bridges_out.keys())
    raw_tr = (chains_doc.get("markov_graph") or {}).get("transitions") or {}
    transitions = {}
    edge_count = 0
    for u, edges in raw_tr.items():
        if u not in leaf_set:
            continue
        clean_edges = []
        for e in edges:
            v = e.get("to")
            if v not in leaf_set:
                continue
            clean_edges.append({
                "to": v,
                "to_name": bridges_out[v]["name"],
                "prob": float(e.get("prob", 0.0)),
                "edge_type": e.get("edge_type", ""),
                "trigger": e.get("trigger", ""),
                "operators": (e.get("operators") or [])[:2],
                "evidence": [
                    {"id": ev.get("id", ""), "name": ev.get("name", ""), "work": ev.get("work", "")}
                    for ev in (e.get("evidence") or [])[:2]
                ],
            })
            edge_count += 1
        transitions[u] = clean_edges

    # Optional non-destructive sandbox overlay (e.g. D7 math/systems extra bridges + single web-verified cards)
    extra_path = os.path.join(HERE, "extra_bridges.json")
    if os.path.exists(extra_path):
        with open(extra_path, encoding="utf-8") as f:
            extra = json.load(f)
        seen_doms = {d["id"] for d in domains_out}
        for dom in extra.get("domains") or []:
            if dom.get("id") and dom["id"] not in seen_doms:
                domains_out.append(dom)
                seen_doms.add(dom["id"])
        for cid, c in (extra.get("cards") or {}).items():
            cards_out[cid] = c
        for bid, binfo in (extra.get("bridges") or {}).items():
            mems = [cid for cid, c in cards_out.items() if c.get("bridge") == bid]
            b_copy = dict(binfo)
            b_copy["id"] = bid
            b_copy["cards"] = mems
            b_copy["modern_count"] = sum(1 for cid in mems if not cards_out[cid].get("is_idiom"))
            bridges_out[bid] = b_copy
            leaf_set.add(bid)
        for u, edges in (extra.get("transitions") or {}).items():
            if u not in leaf_set:
                continue
            bucket = transitions.setdefault(u, [])
            seen_to = {ed.get("to") for ed in bucket}
            for e in edges:
                v = e.get("to")
                if not v or v not in leaf_set or v in seen_to:
                    continue
                bucket.append({
                    "to": v,
                    "to_name": bridges_out[v]["name"],
                    "prob": float(e.get("prob", 0.0)),
                    "edge_type": e.get("edge_type", ""),
                    "trigger": e.get("trigger", ""),
                    "operators": (e.get("operators") or [])[:2],
                    "evidence": [
                        {"id": ev.get("id", ""), "name": ev.get("name", ""), "work": ev.get("work", "")}
                        for ev in (e.get("evidence") or [])[:2]
                    ],
                })
                seen_to.add(v)
                edge_count += 1

    presets = [
        {
            "id": "P1",
            "title": "三个和尚反事实分叉（规则重构 vs 甩锅）",
            "event": "五人合租厨房长期没人倒垃圾，贴标语和口头罚款全部失效，人人指望别人先忍不住动手。",
            "seed": "B60",
            "deltas": [
                {"label": "+Δ 改顺序规则（分粥者最后拿）", "text": "不雇监工，改轮值先后顺序让值日者最后取水或分粥者后拿，把公共责任重新绑定个人自利"},
                {"label": "-Δ 无规则约束、出事追责甩锅", "text": "缺乏规则约束与监工，集体停摆出事后上面追责问责抓单点替罪羊甩锅"},
            ],
        },
        {
            "id": "P2",
            "title": "养寇自重遇砍预算（华盛顿纪念碑反制链）",
            "event": "三百个共享单车外包扣车场靠扣车收赎金运转，乱停越治越多，成了利益共生链。",
            "seed": "B47",
            "deltas": [
                {"label": "Δ1 上级砍预算且怕市民投诉", "text": "上级砍预算整顿利益链，不裁冗员，故意撒手让地铁口主干道门面瘫痪以投诉逼宫"},
                {"label": "Δ2 外部空降强人打破旧生态", "text": "空降强人打破旧生态，旧既得利益者跨阵营合谋排外"},
            ],
        },
        {
            "id": "P3",
            "title": "DeepSeek 1013 退款双分支（对价同构 vs 恩情叙事）",
            "event": "AI 平台故障数小时后，下午直接给全体付费 API 开发者原样退还上一周全部 token 消耗赠金。",
            "seed": "B32",
            "deltas": [
                {"label": "视角 A：行为对价同构（→ 契约/胖东来）", "text": "退款返利本质是以资源反流预付报酬责任契约，与员工高薪让利换责同构"},
                {"label": "视角 B：舆论叙事升维（→ 品牌拟人化/神坛）", "text": "把商业退款让利包装宣传成品牌恩情格局威能，触发粉丝人格化崇拜与护主"},
            ],
        },
        {
            "id": "P4",
            "title": "刚兑兜底 4 跳总清算链",
            "event": "高杠杆金融平台靠市场刚兑信仰持续募新还旧，底层造血能力已经归零。",
            "seed": "B46",
            "deltas": [
                {"label": "Δ1 兜底信仰纵容借新还旧", "text": "兜底信仰纵容借新还旧庞氏滚债"},
                {"label": "Δ2 展期推后清算、本息加码", "text": "债务展期推后清算但本息加码"},
            ],
        },
        {
            "id": "P5",
            "title": "行业洗牌 → 头部自锁 → 开源平权破壁",
            "event": "网红天价单品泡沫破裂出清，行业价格锚点却被拉高，传统品牌砍掉平价款。",
            "seed": "B41",
            "deltas": [
                {"label": "Δ1 跨界平替接盘份额", "text": "泡沫出清期平价替代收割主赛道打烂后的份额"},
                {"label": "Δ2 旧巨头自锁遇廉价开源破壁", "text": "既得护城河自锁催生外部廉价开源技术平权打破垄断"},
            ],
        },
    ]

    bundle = {
        "version": "sandbox-clay-0.1",
        "markov_version": (chains_doc.get("markov_graph") or {}).get("version", "markov-v2.2"),
        "stats": {
            "domains": len(domains_out),
            "leaf_bridges": len(bridges_out),
            "edges": edge_count,
            "total_cards": len(cards_out),
            "modern_cards": sum(1 for c in cards_out.values() if not c["is_idiom"]),
        },
        "domains": domains_out,
        "bridges": bridges_out,
        "cards": cards_out,
        "transitions": transitions,
        "presets": presets,
    }

    data_path = os.path.join(HERE, "sandbox_data.json")
    with open(data_path, "w", encoding="utf-8") as f:
        json.dump(bundle, f, ensure_ascii=False)

    tpl_path = os.path.join(HERE, "template.html")
    if os.path.exists(tpl_path):
        with open(tpl_path, encoding="utf-8") as f:
            html = f.read()
        payload = json.dumps(bundle, ensure_ascii=False).replace("</script>", "<\\/script>")
        out_html = html.replace("__SANDBOX_DATA_JSON__", payload)
        out_path = os.path.join(HERE, "sandbox_standalone.html")
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(out_html)
        print(f"Built {out_path} ({len(out_html)//1024} KB)")
    print("Stats:", bundle["stats"])


if __name__ == "__main__":
    build_data()
