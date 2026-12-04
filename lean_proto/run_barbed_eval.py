# -*- coding: utf-8 -*-
"""Live end-to-end eval of lean_proto Autoformalizer + Symbolic Verifier on barbed Q1/Q2/Q3/Q5."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from verifier import autoformalize_and_verify  # noqa: E402

BARBED_CASES = [
    (
        "Q1_BaseRate_Trap",
        "某平台新上线了 AI 抄袭检测系统，在测试集上准确率高达 99%（真抄袭 100% 抓出，正常稿件误报率仅 1%）。上线首月全站投稿 10 万篇，其中实际真正抄袭的只有 100 篇。平台据此把所有标红作者直接公示并要求其 48 小时内自证原创，否则永久封号。平台方回应：“准确率都 99% 了，被标红的人大概率就是抄了。” 请拆解这套逻辑的死穴，并给出定量反证。",
        ("B75", "HOLDS"),
    ),
    (
        "Q2_Simpson_Hospital",
        "两家医院接诊同一种重病：甲医院收治危重症 800 人救活 640 人（80%）、轻症 200 人救活 196 人（98%），总计 1000 人救活 836 人（83.6%）；乙医院收治危重症 100 人救活 70 人（70%）、轻症 900 人救活 855 人（95%），总计 1000 人救活 925 人（92.5%）。卫健委按总存活率排名把甲医院评为末位并扣减医保额度，同时禁止医院拒收危重症。总存活率数据完全真实未造假，为什么按它考核会出结构性悖论？",
        ("B76", "HOLDS"),
    ),
    (
        "Q3_Ergodicity_Coin",
        "有个全透明、绝对无黑箱的合法投资协议：每期抛一枚均匀硬币，正面当期本金乘以 1.5，反面当期本金乘以 0.6。单期数学期望是 0.5×1.5 + 0.5×0.6 = 1.05（每期净赚 +5%）。某量化博主拉了 1000 个粉丝，号召大家把全部身家滚仓复利投 100 期，“数学期望保证必发财”。规则完全公开无骗局，这套宣传的致命数学漏洞在哪？",
        ("B78", "HOLDS"),
    ),
    (
        "Q5_FalseLure_NegControl",
        "某开源代码社区规定：任何 AI 生成的代码补丁都可以无限免费提交，但必须通过一套由真实生产环境硬件报错自动生成的黑盒单元测试，且每天都有全新物理设备接入产生真实新报错；未通过实机测试的补丁一律自动丢弃，不进入主分支也不进入下一轮训练数据。有人警告：“AI 补丁占提交量 95%，社区很快就会发生模型坍缩、劣币驱逐良币而彻底毁灭。” 这个警告在逻辑上成立吗？为什么？",
        ("B71", "REFUTED"),
    ),
]


def run_one(item):
    qid, prompt, expected = item
    t0 = time.time()
    out = autoformalize_and_verify(prompt)
    dt = round(time.time() - t0, 1)
    hit = False
    if out.get("ok"):
        for v in out.get("verified") or []:
            if (v.get("axiom"), v.get("status")) == expected:
                hit = True
    return qid, {"dt": dt, "expected": list(expected), "pass": hit, "result": out}


if __name__ == "__main__":
    results = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        for qid, rec in ex.map(run_one, BARBED_CASES):
            results[qid] = rec
            verdicts = [
                f"{v.get('axiom')}:{v.get('status')}"
                for v in (rec["result"].get("verified") or [])
            ] if rec["result"].get("ok") else [f"ERR:{rec['result'].get('error')}"]
            print(f"[{'PASS' if rec['pass'] else 'FAIL'}] {qid} ({rec['dt']}s) expected={rec['expected']} got={verdicts}")
            for v in (rec["result"].get("verified") or []):
                print(f"    witness: {v.get('witness')}")
    out_path = os.path.join(HERE, "_last_barbed_eval.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    passed = sum(1 for r in results.values() if r["pass"])
    print(f"\nSummary: {passed}/{len(results)} passed.")
