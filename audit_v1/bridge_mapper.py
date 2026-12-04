# -*- coding: utf-8 -*-
"""正式 mapper 模块 + 基线评测：dense + jieba 关键词/条件 union + 条件约束选择 + 可选校验。

用法：
  python bridge_mapper.py --eval          # 40 卡基线
  python bridge_mapper.py --eval --n 40 --verify
"""
import io, json, os, sys, time, csv, random, argparse, collections
from concurrent.futures import ThreadPoolExecutor, as_completed
_HERE = os.path.dirname(os.path.abspath(__file__))
TB = os.environ.get("TOPICBANK_ROOT", os.path.dirname(_HERE))
AUD = os.environ.get("TOPICBANK_AUDIT", _HERE)
sys.path.insert(0, TB)
import numpy as np
sys.path.insert(0, AUD)
from judge_client import get_judge_client
from abstract_map.config import Config
from abstract_map.data import Cards, Bridges
from abstract_map.retriever import Retriever

try:
    import jieba
    def tok(s):
        return [w.strip() for w in jieba.lcut(str(s)) if len(w.strip()) >= 2]
except Exception:
    def tok(s):
        return [str(s)[i:i+2] for i in range(0, max(0, len(str(s))-1))]

class BridgeMapper:
    def __init__(self, verify=False, topk=18, mode="dense"):
        self.cfg = Config(os.path.join(TB, "abstract_map", "config.json"))
        self.cards = Cards(self.cfg.cards); self.bridges = Bridges(self.cfg.bridges)
        self.r = Retriever(self.cfg, self.cards, self.bridges); self.r._ensure()
        # dense 模式不需要 judge；不在构造时加载外部 rag_core/faiss，
        # 否则无 judge 配置的机器跑 dense 评测也会被可选依赖拖死。
        self.jud = get_judge_client() if (verify or mode != "dense") else None
        self.B = json.load(io.open(os.path.join(TB, "abstract_map", "data", "bridges.json"), encoding="utf-8"))
        self.bn = json.load(io.open(os.path.join(AUD, "bridge_names.json"), encoding="utf-8"))
        self.T = json.load(io.open(os.path.join(AUD, "bridge_tuples.json"), encoding="utf-8"))
        self.BNAME = {b: i.get("name", b) for b, i in self.bn["bridges"].items()}
        self.BONE = {b: i.get("one_line", "") for b, i in self.bn["bridges"].items()}
        self.BCOND = {b: i.get("conditions", []) for b, i in self.bn["bridges"].items()}
        self.BEXC = {b: i.get("exclusions", []) for b, i in self.bn["bridges"].items()}
        self.FAM = {b: self.T.get(b, {}).get("act_family", "") for b in self.T if b in self.B}
        pseudo = set((self.bn.get("pseudo_bridges") or {}).keys())
        self.bridge_set = {
            b for b in self.BNAME
            if b not in pseudo and self.r.quality.competitor_bridge(b)
        }
        self._cache = {}
        self.verify = verify
        self.topk = topk
        self.mode = mode
    # ---------- 候选 ----------
    def _dense(self, claim, k=8):
        v = self.r.embedder.encode([claim], query=False)[0]
        v = v / (np.linalg.norm(v) + 1e-9)
        sims = self.r.bridge_vecs @ v
        out = []
        for j in np.argsort(-sims):
            b = self.r.bridges.order[j]
            if b in self.bridge_set and b not in out:
                out.append(b)
            if len(out) >= k: break
        return out
    def _lexical(self, claim, limit=6):
        ct = set(tok(claim))
        scored = []
        for b in self.bridge_set:
            text = f"{self.BNAME.get(b,b)} {self.BONE.get(b,'')} {' '.join(self.BCOND.get(b,[]))} {' '.join(self.BEXC.get(b,[]))}"
            bt = set(tok(text))
            if not ct or not bt: continue
            inter = ct & bt
            if inter:
                scored.append((len(inter), b))
        scored.sort(reverse=True)
        return [b for _, b in scored[:limit]]
    GATED = {
        "B10": ["截取", "误读", "脱离", "换境", "断章", "新义", "换到", "改写", "语境", "望文生义"],
        "B35": ["标签", "群体", "种族", "地域", "井盖", "女司机", "刻板", "类别", "身份标签"],
        "B36": ["龙", "坎达", "孟买", "地位", "倒错", "倒置", "一线", "发达", "异域", "混血", "高位", "低位"],
        "B31": ["形式", "流程", "模板", "空转", "闭环", "已反馈", "只回"],
        "B18": ["事后", "结果", "结局", "倒推", "事发后", "翻案", "反过来定义", "失败后", "决策说成", "早有预判"],
    }

    NEG_ONLY = {
        "B10": {"pos": ["截取", "误读", "脱离", "换境", "断章", "新义", "换到", "改写"],
                "neg": ["清楚原意", "没有误读", "语义对等", "语义尽量对等", "尽量对等", "保留完整上下文", "完整上下文", "正常引用"]},
        "B15": {"pos": ["定性", "判断", "表态", "发酵", "显形"],
                "neg": ["拖着", "不处理", "不做任何判断", "推迟发布", "事先定好"]},
        "B16": {"pos": ["兑现", "补偿", "到账", "加码", "退款"],
                "neg": ["按时", "足额", "无补偿", "取消", "第二天", "没有任何承诺"]},

        "B34": {"pos": ["摆烂", "推责", "只做最低", "敷衍", "消极", "去责", "只走流程"],
                "neg": ["辞职", "离职", "外包", "不再购买"]},
        "B3b": {"pos": ["群体", "粉丝", "供奉", "神坛", "拥立", "赋位"],
                "neg": ["自我营销", "买热搜", "任命", "打榜"]},
        "B30": {"pos": ["收编", "接管", "重新定义", "改义", "官方", "平台", "易主"],
                "neg": ["语义演变", "翻译", "名字和设定都没变", "新皮肤"]},
        "B31": {"neg": ["真实执行", "明确说明", "可执行", "解决了问题", "有明确信息", "形式与实质一致", "真实答复", "有内容"]},
        "B18": {"neg": ["事前", "按事先", "验收", "望文生义", "字面义", "旧形式", "事前判断", "事先定好", "核对结果", "按计划"]},
    }

    BOOST = {
        "B31": ["形式闭环", "模板话术", "形式完整但", "只回已反馈"],
        "B34": ["只走流程", "摆烂", "推给流程", "只做最低", "客服权限低", "考核压力大"],
    }

    def _gate_ok(self, claim, b):
        words = self.GATED.get(b)
        if words and not any(w in claim for w in words):
            return False
        neg = self.NEG_ONLY.get(b, {})
        if neg and any(w in claim for w in neg.get("neg", [])):
            return False
        return True

    def candidates(self, claim, k=None):
        k = k or self.topk
        out = []
        for b in self._dense(claim, 16):
            if (b in self.GATED or b in self.NEG_ONLY) and not self._gate_ok(claim, b): continue
            if b not in out: out.append(b)
        for b in self._lexical(claim, 3):
            if b in out: continue
            if b in self.GATED or b in self.NEG_ONLY:
                if not self._gate_ok(claim, b): continue
            out.append(b)
        for b, phrases in self.BOOST.items():
            if b in self.bridge_set and b not in out and any(w in claim for w in phrases):
                out.append(b)
        return out[:k]
    # ---------- 选择 ----------
    SYS = ("你是中文修辞分类器。只允许从候选桥中选，输出 1–2 个最符合的桥；必须满足条件、不命中排除；"
           "都不满足输出 [\"NONE\"]。只输出 JSON 数组，元素为桥 id。")
    def _select(self, claim, cands, boost=None):
        boost = set(boost or [])
        lines = "".join(
            f"- {'★' if b in boost else ''}{b} {self.BNAME.get(b,b)}（{self.BONE.get(b,'')}）"
            f"条件：{'；'.join(self.BCOND.get(b,[])) or '无'}；排除：{'；'.join(self.BEXC.get(b,[])) or '无'}\n"
            for b in cands)
        hint = "带★的桥优先考虑（若条件满足）。\n" if boost else ""
        p = f"观点：{claim}\n候选桥：\n{lines}\n{hint}输出 1–2 个桥 id 或 [\"NONE\"]。"
        for _ in range(2):
            try:
                txt = str(self.jud.generate_answer(self.SYS, p, stage="simple", temperature=0))
                l = txt.find("["); rr = txt.rfind("]")
                arr = json.loads(txt[l:rr+1]) if l >= 0 else []
                return [str(a) for a in arr if str(a) in cands][:2]
            except Exception:
                time.sleep(0.4)
        return []
    SYS_V = ("你是严格校验器。判断观点是否满足该桥的全部条件、且不命中排除项。只输出 Y 或 N。")
    def _verify_one(self, claim, b):
        p = (f"观点：{claim}\n桥：{b} {self.BNAME.get(b,b)}\n定义：{self.BONE.get(b,'')}\n"
             f"条件：{'；'.join(self.BCOND.get(b,[])) or '无'}\n排除：{'；'.join(self.BEXC.get(b,[])) or '无'}\n满足全部条件且不命中排除？Y/N")
        for _ in range(2):
            try:
                return str(self.jud.generate_answer(self.SYS_V, p, stage="simple", temperature=0)).strip().upper().startswith("Y")
            except Exception:
                time.sleep(0.3)
        # 校验请求失败不能默认放行；返回 False 让上层标记 verify_failed。
        return False
    LOW_SIM = 0.50  # 低于此视为低置信，自动记录缺口
    WEAK_MARGIN = 0.02  # top1-top2 差距过小也视为弱支撑
    GAP_LOG = os.path.join(AUD, "mapper_gap_log.jsonl")

    def _top_sims(self, claim, k=5):
        v = self.r.embedder.encode([claim], query=False)[0]
        v = v / (np.linalg.norm(v) + 1e-9)
        sims = self.r.bridge_vecs @ v
        return [(self.r.bridges.order[j], round(float(sims[j]), 3))
                for j in np.argsort(-sims)[:k] if self.r.bridges.order[j] in self.bridge_set]

    def _log_gap(self, claim, preds, top, reason):
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "claim": claim,
               "preds": preds, "top": top, "reason": reason, "mode": self.mode}
        try:
            with io.open(self.GAP_LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def map(self, claim):
        claim = str(claim)
        if claim in self._cache: return self._cache[claim]
        cands = self.candidates(claim)
        dense_top = cands[:2]
        llm = []
        boost = [b for b, phrases in self.BOOST.items() if any(w in claim for w in phrases)]
        if self.mode in ("llm", "union"):
            llm = self._select(claim, cands, boost)
        if self.mode == "dense":
            preds = dense_top
        elif self.mode == "llm":
            preds = llm
        else:  # union: llm top1 + dense top1（去重，补到2个）
            preds = []
            for b in llm + dense_top:
                if b not in preds: preds.append(b)
                if len(preds) >= 2: break
        verify_failed = False
        if self.verify and preds:
            ok = [b for b in preds if self._verify_one(claim, b)]
            if ok:
                preds = ok
            else:
                # 全部失败/请求异常：不返回“适配成功”的原预测。
                verify_failed = True
                preds = []
        top = self._top_sims(claim, 5)
        low = (not top) or (top[0][1] < self.LOW_SIM)
        if len(top) >= 2 and top[0][1] < 0.55 and (top[0][1] - top[1][1]) < self.WEAK_MARGIN:
            low = True
        if (not preds) or preds == ["NONE"] or low or verify_failed:
            reason = "none" if (not preds or preds == ["NONE"]) else ("verify_fail" if verify_failed else "low_sim")
            self._log_gap(claim, preds, top, reason)
        self._cache[claim] = preds
        return preds

def eval_sample(mapper, n=40, seed=7):
    lib = {r["id"]: r for r in csv.DictReader(io.open(os.path.join(AUD, "library_v2.csv"), encoding="utf-8-sig"))}
    B = mapper.B
    cards = []
    for cid in mapper.r.cards.order:
        b = lib.get(cid, {}).get("bridge_primary") or lib.get(cid, {}).get("bridge_v3", "")
        if b and b != "BOUND":
            c = mapper.r.cards.get(cid)
            cards.append({"cid": cid, "claim": f"{c.get('name','')}：{str(c.get('application',''))[:120]}"})
    random.seed(seed); random.shuffle(cards); cards = cards[:n]
    SAMPLE = []
    for g in cards:
        gold = lib.get(g["cid"], {}).get("bridge_primary") or lib.get(g["cid"], {}).get("bridge_v3", "")
        acc = sorted(set(b for b in B if g["cid"] in B[b].get("members", [])) | {gold})
        SAMPLE.append({**g, "gold": gold, "accept": acc})
    # 候选召回
    cand_hit_any = cand_hit_primary = 0
    preds_all = []
    for x in SAMPLE:
        cands = mapper.candidates(x["claim"])
        if set(cands) & set(x["accept"]): cand_hit_any += 1
        if x["gold"] in cands: cand_hit_primary += 1
        preds_all.append(mapper.map(x["claim"]))
    hit1 = hit2 = none = false_none = prec_hit = prec_tot = 0
    for x, preds in zip(SAMPLE, preds_all):
        ps = [p for p in preds if p != "NONE"]
        if not ps:
            none += 1
            if x["accept"]: false_none += 1
            continue
        if ps[0] in x["accept"]: hit1 += 1
        if any(p in x["accept"] for p in ps[:2]): hit2 += 1
        prec_hit += sum(1 for p in ps if p in x["accept"]); prec_tot += len(ps)
    n = len(SAMPLE)
    return {"n": n, "cand_recall_any": round(cand_hit_any/n, 3), "cand_recall_primary": round(cand_hit_primary/n, 3),
            "set_hit@1": round(hit1/n, 3), "set_hit@2": round(hit2/n, 3),
            "precision": round(prec_hit/max(1, prec_tot), 3), "none_rate": round(none/n, 3),
            "false_none": round(false_none/n, 3), "avg_preds": round(sum(len([p for p in ps if p!="NONE"]) for ps in preds_all)/n, 2)}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--mode", default="dense", choices=["dense","llm","union"])
    a = ap.parse_args()
    m = BridgeMapper(verify=a.verify, mode=a.mode)
    if a.eval:
        r = eval_sample(m, n=a.n)
        print(json.dumps(r, ensure_ascii=False, indent=1))
