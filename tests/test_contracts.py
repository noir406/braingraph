# -*- coding: utf-8 -*-
"""非语义回归：把第一批修复里最容易回归的契约钉住。"""
import json
import os
import sys
import unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "audit_v1"))

from abstract_map.config import Config  # noqa: E402
from abstract_map.retriever import Retriever, _cfg_num  # noqa: E402
import integration_service as svc  # noqa: E402


class _Cfg:
    def __init__(self, raw):
        self.raw = raw

    def get(self, section, key, default=None):
        return (self.raw.get(section) or {}).get(key, default)


class TestConfigAndLibrary(unittest.TestCase):
    def test_zero_value_not_swallowed(self):
        cfg = _Cfg({"retrieval": {"route_gap_cut": 0, "route_max": 0}})
        self.assertEqual(_cfg_num(cfg, "retrieval", "route_gap_cut", 0.06), 0)
        self.assertEqual(_cfg_num(cfg, "retrieval", "route_max", 4, int), 0)

    def test_library_paths_cover_side_tables(self):
        cfg = Config(os.path.join(ROOT, "abstract_map", "config.json"))
        names = {os.path.basename(p) for p in svc._library_paths(cfg)}
        for need in ("card_status.json", "bridge_representatives.json",
                     "bridge_elements.json", "retrieval_quality.json",
                     "bridge_names.json"):
            self.assertIn(need, names, f"lib_version 漏了 {need}")


class _Cards:
    order = ["C1"]


class _Quality:
    def canonical_bridge(self, cid):
        return "B4"

    def valid_bridge(self, bid):
        return True


class _FakeRetriever:
    suppress_family = True
    cards = _Cards()
    quality = _Quality()
    qcfg = {"card_bridge_closure": {"enabled": True, "from_top_cards": 1, "max_closure": 1}}

    def _is_container_bridge(self, bid):
        from abstract_map.elements import CONTAINER_BRIDGES
        return bid in CONTAINER_BRIDGES


class TestRankClosure(unittest.TestCase):
    def test_family_bridge_not_readded(self):
        routed, info = Retriever._card_bridge_closure(_FakeRetriever(), ["B1"], np.array([0.9]))
        self.assertNotIn("B4", routed)
        self.assertEqual(info["closure"], [])


class TestContainerRetirementContracts(unittest.TestCase):
    def test_no_card_centroid_and_containers_retired(self):
        cfg = Config(os.path.join(ROOT, "abstract_map", "config.json"))
        with open(cfg.bridges, encoding="utf-8") as f:
            bridges = json.load(f)
        for bid, info in bridges.items():
            self.assertNotEqual(info.get("vector_source"), "card_centroid", f"{bid} 仍残留 card_centroid")
        for cbid in ("B1", "B2", "B3", "B3a", "B3b", "B4", "B4a", "B7", "B8", "B12", "B17", "B31", "B37"):
            self.assertTrue(bridges[cbid].get("container"), f"{cbid} 未标记 container=True")
        leaf_ids = [
            bid for bid, info in bridges.items()
            if isinstance(info, dict) and not info.get("container") and bid != "BOUND"
        ]
        self.assertEqual(len(leaf_ids), 93, f"活跃参赛叶桥数应为 93，实际为 {len(leaf_ids)}")
        for lbid in leaf_ids:
            self.assertGreaterEqual(len(bridges[lbid].get("members", [])), 3, f"{lbid} 成员不足 3 张")

    def test_every_non_bound_card_has_leaf_canonical_bridge(self):
        from abstract_map.elements import CONTAINER_BRIDGES
        cs_path = os.path.join(ROOT, "abstract_map", "data", "card_status.json")
        with open(cs_path, encoding="utf-8") as f:
            cs = json.load(f)["cards"]
        for cid, info in cs.items():
            cb = info.get("canonical_bridge", "")
            if cb == "BOUND":
                continue
            self.assertTrue(cb, f"{cid} 缺少 canonical_bridge")
            self.assertNotIn(cb, CONTAINER_BRIDGES, f"{cid} 的 canonical_bridge 仍是容器父桥 {cb}")

    def test_mapper_excludes_bound_and_containers(self):
        from abstract_map.elements import CONTAINER_BRIDGES
        from bridge_mapper import BridgeMapper
        bm = BridgeMapper(mode="dense")
        self.assertNotIn("BOUND", bm.bridge_set)
        for cbid in CONTAINER_BRIDGES:
            self.assertNotIn(cbid, bm.bridge_set, f"BridgeMapper 候选池混入容器桥 {cbid}")

    def test_natural_queries_v3_all_leaf_golds(self):
        from abstract_map.elements import CONTAINER_BRIDGES
        nat_p = os.path.join(ROOT, "audit_v1", "natural_queries_v3.jsonl")
        with open(nat_p, encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(rows), 40)
        for r in rows:
            gp = r.get("gold_primary", "")
            self.assertTrue(gp and gp not in CONTAINER_BRIDGES and gp != "BOUND", f"{r['id']} gold_primary 非叶桥: {gp}")
            for g in r.get("gold_accept") or []:
                self.assertNotIn(g, CONTAINER_BRIDGES, f"{r['id']} gold_accept 残留容器桥: {g}")


class TestWildcardAndFacetSyncContracts(unittest.TestCase):
    def test_wildcard_normalized_and_sources_synced(self):
        with open(os.path.join(ROOT, "abstract_map", "data", "bridges.json"), encoding="utf-8") as f:
            bridges = json.load(f)
        with open(os.path.join(ROOT, "audit_v1", "bridge_names.json"), encoding="utf-8") as f:
            bnames = json.load(f)["bridges"]
        with open(os.path.join(ROOT, "audit_v1", "bridge_tuples.json"), encoding="utf-8") as f:
            btuples = json.load(f)
        with open(os.path.join(ROOT, "abstract_map", "data", "bridge_elements.json"), encoding="utf-8") as f:
            belems = json.load(f)["bridges"]

        dims = ("time", "act", "object", "direction", "agent", "polarity", "act_family")
        for bid, info in bridges.items():
            if not isinstance(info, dict) or bid == "BOUND":
                continue
            facets = info.get("facets") or {}
            self.assertNotIn(facets.get("time"), ("无涉", "any"), f"{bid}.time 仍残留旧通配词")
            self.assertNotEqual(facets.get("direction"), "无", f"{bid}.direction 仍残留 '无'")
            self.assertNotEqual(facets.get("agent"), "无", f"{bid}.agent 仍残留 '无'")
            self.assertNotEqual(facets.get("polarity"), "双向", f"{bid}.polarity 仍残留 '双向'")
            for d in dims:
                self.assertEqual(facets.get(d), bnames[bid]["facets"].get(d), f"{bid}.{d} bridges vs bridge_names 不一致")
                self.assertEqual(facets.get(d), btuples[bid].get(d), f"{bid}.{d} bridges vs bridge_tuples 不一致")
            if not info.get("container"):
                self.assertIn(bid, belems, f"参赛叶桥 {bid} 缺失于 bridge_elements.json")

    def test_soft_score_ignores_wildcard_dimensions(self):
        from abstract_map import elements as el
        el.ELEMENTS["_TEST_WILD"] = {"time": "*", "act": ["命名覆盖"], "object": "名实", "direction": "*"}
        try:
            vf = {"time": "当下", "acts": {"命名覆盖"}, "object": "名实", "direction": "名→实"}
            self.assertAlmostEqual(el.soft_score("_TEST_WILD", vf), 1.0)
        finally:
            el.ELEMENTS.pop("_TEST_WILD", None)


class TestMarkovGraphAndCardDeltaContracts(unittest.TestCase):
    def test_markov_graph_loaded_and_predicts_next_hops(self):
        from abstract_map.api import AbstractMap
        from abstract_map.elements import CONTAINER_BRIDGES
        am = AbstractMap.from_config(os.path.join(ROOT, "abstract_map", "config.json"))
        r = am.retriever
        self.assertEqual(len(r.markov_transitions), 93, "马尔可夫 v2.1 转移图应实现 93/93 源叶桥全覆盖")
        self.assertTrue(r.derives, "Retriever.derives 未从 bridge_chains.json 加载有效链边")
        fc = am.forecast(
            "初创公司每单倒贴五美元，完全没有造血能力，纯靠不断借新一轮风投补贴旧亏空维持规模",
            "借新还旧维持虚假繁荣",
            topk=3,
            hops=2,
        )
        self.assertTrue(fc["current_bridges"])
        self.assertTrue(fc["next_hops"], "forecast 未产出下一跳推演")
        for nh in fc["next_hops"]:
            self.assertNotIn(nh["bridge"], CONTAINER_BRIDGES)
            self.assertGreater(nh["prob"], 0.0)
            self.assertTrue(nh["via"])
            self.assertEqual(len(nh["path"]), nh["hop"] + 1)

    def test_conditioned_multihop_counterfactual_switching_and_long_jump(self):
        from abstract_map.api import AbstractMap
        am = AbstractMap.from_config(os.path.join(ROOT, "abstract_map", "config.json"))
        r = am.retriever

        # 1) B60 反事实分支切换：改规则最后取水 -> B70；追责甩锅 -> B8c
        h_remed = r.predict_next_hops(["B60"], topk=2, hops=1, trigger="改轮值先后顺序，分粥者最后取水，绑定个人自利")
        h_blame = r.predict_next_hops(["B60"], topk=2, hops=1, trigger="停摆出事后上面追责问责，抓单点替罪羊甩锅")
        self.assertEqual(h_remed[0]["bridge"], "B70", f"B60 修复条件应指向 B70，实际 {h_remed[0]['bridge']}")
        self.assertEqual(h_blame[0]["bridge"], "B8c", f"B60 问责甩锅条件应指向 B8c，实际 {h_blame[0]['bridge']}")

        # 2) B47 养寇自重遇砍预算反制 -> B48 华盛顿纪念碑
        h_retal = r.predict_next_hops(["B47"], topk=3, hops=1, trigger="上级砍预算整顿，故意撒手让地铁口门面瘫痪以市民投诉逼宫")
        self.assertEqual(h_retal[0]["bridge"], "B48", f"B47 砍预算反制应指向 B48，实际 {h_retal[0]['bridge']}")

        # 3) B32 反流跨层分支：对价同构 -> B33；叙事升维 -> B3b2
        h_contract = r.predict_next_hops(["B32"], topk=3, hops=1, trigger="退款让利本质是以资源反流预付责任对价契约")
        h_narr = r.predict_next_hops(["B32"], topk=3, hops=1, trigger="把退款让利包装宣传成品牌恩情格局威能引发粉丝人格化崇拜")
        self.assertEqual(h_contract[0]["bridge"], "B33", f"B32 对价条件应指向 B33，实际 {h_contract[0]['bridge']}")
        self.assertEqual(h_narr[0]["bridge"], "B3b2", f"B32 叙事条件应指向 B3b2，实际 {h_narr[0]['bridge']}")

        # 4) 4 跳长跳跃防环与完整路径可追溯
        long_hops = r.predict_next_hops(
            ["B46"], topk=2, hops=4,
            trigger=[
                "兜底信仰纵容借新还旧庞氏滚债",
                "债务展期把清算推后且本息加码",
                "临界点爆发恐慌抢跑挤兑",
                "暴雷后损失转嫁给外部普通民众与弱者",
            ],
        )
        hop_nums = sorted({x["hop"] for x in long_hops})
        self.assertEqual(hop_nums, [1, 2, 3, 4], f"应完整走通 4 跳，实际 {hop_nums}")
        for x in long_hops:
            self.assertEqual(len(x["path"]), x["hop"] + 1)
            self.assertEqual(len(set(x["path"])), len(x["path"]), f"长跳跃出现回路: {x['path']}")

    def test_b7_card_direction_delta_and_l02_multi_reading(self):
        from abstract_map import elements as el
        order = ["D23", "N10", "N13", "D24", "L02", "GD1-04"]
        s_purge = el.card_delta_scores(order, "目标达成后主家兔死狗烹清算功臣抛弃工具", scale=0.35)
        self.assertGreater(float(s_purge[1]), 0.0, "N10(宿主→工具) 应获得正向加分")
        self.assertLess(float(s_purge[0]), 0.0, "D23(工具→宿主) 在反向查询下应降权")

        s_backfire = el.card_delta_scores(order, "培育外部力量做大失控反噬主家，养虎为患", scale=0.35)
        self.assertGreater(float(s_backfire[0]), 0.0, "D23(工具→宿主) 应获得正向加分")
        self.assertLess(float(s_backfire[1]), 0.0, "N10(宿主→工具) 在反向查询下应降权")

        s_lossy = el.card_delta_scores(order, "层级太长信息传递有损，层层加码导致尾大不掉调度不动", scale=0.35)
        self.assertGreater(float(s_lossy[3]), 0.0, "D24(源头→多跳失真) 在传递有损查询下应获得正向加分")

        r_proc = el.resolve_card_reading("L02", "拿严苛验收程序和检查标准当借口把掠夺合理化")
        r_hold = el.resolve_card_reading("L02", "退租结算离场时突然拿出暗标天价索赔宰客")
        r_after = el.resolve_card_reading("L02", "退租索赔闹大后官方通报涉事房屋本身属违建被查处")
        self.assertEqual(r_proc["bridge"], "B24")
        self.assertEqual(r_hold["bridge"], "B2a")
        self.assertEqual(r_after["bridge"], "B18")

        h_clear = el.resolve_card_reading("GD1-04", "网红高价泡沫终究滞销破产被拉回价值线完成市场出清")
        h_excuse = el.resolve_card_reading("GD1-04", "平台垄断宰客监管不管却拿自由市场规律洗地免责")
        h_drift = el.resolve_card_reading("GD1-04", "把亚当斯密国富论的原意张冠李戴误传成哈耶克")
        self.assertEqual(h_clear["bridge"], "B41")
        self.assertEqual(h_excuse["bridge"], "B4a3")
        self.assertEqual(h_drift["bridge"], "B10")


if __name__ == "__main__":
    unittest.main()
