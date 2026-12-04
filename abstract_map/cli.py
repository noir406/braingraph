# -*- coding: utf-8 -*-
"""命令行：python -m abstract_map.cli {info,search,eval} --config config.json"""
import argparse, json, os, sys
from .api import AbstractMap


def main(argv=None):
    ap = argparse.ArgumentParser(prog="abstract_map")
    ap.add_argument("--config", required=True, help="config.json 路径")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_info = sub.add_parser("info", help="查看典/桥数量")
    p_info.add_argument("--out", default="")

    p_search = sub.add_parser("search", help="给定事件/观点检索典")
    p_search.add_argument("--event", required=True)
    p_search.add_argument("--view", default=None)
    p_search.add_argument("--mode", default="m4", choices=["m1", "m2", "m4", "rrf"])
    p_search.add_argument("--topk", type=int, default=5)
    p_search.add_argument("--rerank", action="store_true")
    p_search.add_argument("--preset", default=None, help="pack 预设：public / circle:acgn / internal（给出则走 pack_retriever）")
    p_search.add_argument("--allow-idioms", action="store_true", help="允许输出成语/俗语/古典原典卡（覆盖默认关闭）")
    p_search.add_argument("--out", default="")

    p_eval = sub.add_parser("eval", help="跑外部 queries.json 评测")
    p_eval.add_argument("--split", default=None)
    p_eval.add_argument("--rerank", action="store_true")
    p_eval.add_argument("--out", default="")

    p_fc = sub.add_parser("forecast", help="热点事件当前桥定位 + 条件马尔可夫链多跳演化与梗召回")
    p_fc.add_argument("--event", required=True)
    p_fc.add_argument("--view", default=None)
    p_fc.add_argument("--mode", default="m4", choices=["m1", "m2", "m4", "rrf"])
    p_fc.add_argument("--topk", type=int, default=3)
    p_fc.add_argument("--hops", type=int, default=2)
    p_fc.add_argument("--trigger", action="append", default=None, help="外部扰动/干预条件 Δ（可重复传入多跳条件）")
    p_fc.add_argument("--seeds", default=None, help="逗号分隔的显式起点桥（如 B60 或 B47），留空则自动路由")
    p_fc.add_argument("--allow-idioms", action="store_true", help="允许输出成语/俗语/古典原典卡（覆盖默认关闭）")
    p_fc.add_argument("--out", default="")

    args = ap.parse_args(argv)
    am = AbstractMap.from_config(args.config)

    if args.cmd == "info":
        res = am.info()
    elif args.cmd == "search":
        if getattr(args, "preset", None):
            _sys = __import__("sys")
            _sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packs"))
            from pack_retriever import PackRetriever
            pr = PackRetriever()
            res = {"query": {"event": args.event, "view": args.view, "mode": args.mode},
                   "preset": args.preset,
                   "results": pr.search(args.event, args.view, preset=args.preset,
                                        mode="m2" if args.mode == "m4" else args.mode, topk=args.topk)}
        else:
            ex = False if getattr(args, "allow_idioms", False) else None
            res = {"query": {"event": args.event, "view": args.view, "mode": args.mode},
                   "results": am.search(args.event, args.view, mode=args.mode,
                                        topk=args.topk, rerank=args.rerank, exclude_idioms=ex)}
    elif args.cmd == "forecast":
        seeds = [x.strip() for x in args.seeds.split(",") if x.strip()] if args.seeds else None
        trig = args.trigger if args.trigger else None
        ex = False if getattr(args, "allow_idioms", False) else None
        res = am.forecast(
            args.event, args.view, mode=args.mode, topk=args.topk,
            hops=args.hops, trigger=trig, seed_bridges=seeds, exclude_idioms=ex,
        )
    else:
        res = am.evaluate(split=args.split, rerank=args.rerank)

    text = json.dumps(res, ensure_ascii=False, indent=2)
    out = getattr(args, "out", "")
    if out:
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        open(out, "w", encoding="utf-8").write(text)
        print("written:", os.path.abspath(out))
    else:
        print(text)


if __name__ == "__main__":
    main()
