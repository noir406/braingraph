# -*- coding: utf-8 -*-
"""自检：加载外部数据 → 跑 queries.json → 写报告。"""
import argparse, json, os, sys
from .api import AbstractMap


def fmt(summary):
    lines = ["| split | 模式 | hit@3 | MRR |", "|---|---|---|---|"]
    for split, modes in summary.items():
        for mode, s in modes.items():
            lines.append(f"| {split} | {mode} | {s['hit3']}/{s['n']} | {s['mrr']:.3f} |")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="abstract_map.selftest")
    ap.add_argument("--config", required=True)
    ap.add_argument("--rerank", action="store_true", default=None, help="强制开启 rerank 评测；不传则由 config 决定")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    am = AbstractMap.from_config(args.config)
    info = am.info()
    print(f"cards={info['cards']} bridges={info['bridges']} config={info['config']}")
    res = am.evaluate(rerank=args.rerank)
    print("summary:", json.dumps(res["summary"], ensure_ascii=False))
    body = "# AbstractMap 自检报告\n\n"
    body += f"- 版本: {info['version']}\n- 典卡: {info['cards']}\n- 桥卡: {info['bridges']}\n"
    body += f"- 配置文件: {info['config']}\n\n"
    body += "## 桥覆盖\n\n| 桥 | 典数 |\n|---|---|\n"
    for b, n in info["per_bridge"].items():
        body += f"| {b} | {n} |\n"
    body += "\n## 评测\n\n" + fmt(res["summary"]) + "\n"
    out = args.out or os.path.join(os.path.dirname(os.path.abspath(__file__)), "selftest_report.md")
    open(out, "w", encoding="utf-8").write(body)
    print("report:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
