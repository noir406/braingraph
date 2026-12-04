# -*- coding: utf-8 -*-
"""Deterministic symbolic premise verifier + LLM Autoformalizer for lean_proto.

Design rule:
  - LLM is ONLY allowed to identify candidate axioms and extract typed premise values
    (true / false / unknown) or numeric parameters with verbatim text quotes.
  - LLM NEVER decides HOLDS vs REFUTED.
  - Final verdicts (HOLDS / REFUTED / CONDITIONAL) and Lean 4 witness snippets are
    computed deterministically by the symbolic kernel below.
"""
from fractions import Fraction
import json
import math
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SPEC_PATH = os.path.join(HERE, "axioms_spec.json")
AXIOMS_LEAN_PATH = os.path.join(HERE, "Axioms.lean")


def load_spec():
    with open(SPEC_PATH, encoding="utf-8") as f:
        return json.load(f)


def _to_frac(val):
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        return Fraction(str(val).strip())
    except Exception:
        return None


def _norm_bool_slot(val):
    if val is True or str(val).strip().lower() == "true":
        return True
    if val is False or str(val).strip().lower() == "false":
        return False
    return None


def verify_b71(slots, spec_entry):
    """Exact conjunction check: B71_Holds <=> P1 ∧ P2 ∧ P3."""
    prem_defs = spec_entry["premises"]
    broken = []
    unknown = []
    confirmed = []
    lean_vals = {}

    for p in prem_defs:
        pid = p["id"]
        raw = (slots or {}).get(pid)
        v = _norm_bool_slot(raw)
        if v is False:
            broken.append({
                "premise": pid,
                "label": p["label"],
                "breaker_lemma": p["breaker_lemma"],
                "reason": p["breaker_note"],
            })
            lean_vals[pid] = "False"
        elif v is True:
            confirmed.append(pid)
            lean_vals[pid] = "True"
        else:
            unknown.append({"premise": pid, "label": p["label"]})
            lean_vals[pid] = pid

    if broken:
        first = broken[0]
        univ_binders = " ".join(f"({u['premise']} : Prop)" for u in unknown)
        binder_str = (univ_binders + " ") if univ_binders else ""
        rec_expr = (
            "{ recursiveSelfSampling := " + lean_vals["recursiveSelfSampling"]
            + ", externalSourceCut := " + lean_vals["externalSourceCut"]
            + ", unfilteredFeedback := " + lean_vals["unfilteredFeedback"] + " }"
        )
        lean_code = (
            f"theorem instB71_refuted {binder_str}: ¬ AbstractMap.B71_Holds {rec_expr} :=\n"
            f"  {first['breaker_lemma']} _ (fun h => h)"
        )
        return {
            "axiom": "B71",
            "name": spec_entry["name"],
            "status": "REFUTED",
            "confirmed_premises": confirmed,
            "broken_premises": broken,
            "missing_premises": unknown,
            "witness": f"阻断前提：{', '.join(b['premise'] for b in broken)}",
            "lean_snippet": lean_code,
        }

    if unknown:
        return {
            "axiom": "B71",
            "name": spec_entry["name"],
            "status": "CONDITIONAL",
            "confirmed_premises": confirmed,
            "broken_premises": [],
            "missing_premises": unknown,
            "witness": f"尚缺前提：{', '.join(u['premise'] for u in unknown)}",
            "lean_snippet": "",
        }

    lean_code = (
        "def instB71 : AbstractMap.RecursiveSystem :=\n"
        "  { recursiveSelfSampling := True, externalSourceCut := True, unfilteredFeedback := True }\n"
        "theorem instB71_holds : AbstractMap.B71_Holds instB71 := ⟨trivial, trivial, trivial⟩"
    )
    return {
        "axiom": "B71",
        "name": spec_entry["name"],
        "status": "HOLDS",
        "confirmed_premises": confirmed,
        "broken_premises": [],
        "missing_premises": [],
        "witness": "三条必要前提全部满足（递归自采样 ∧ 断外部新源 ∧ 无硬验证过滤）",
        "lean_snippet": lean_code,
    }


def verify_b75(slots, spec_entry):
    """Exact Bayesian PPV check using Fraction arithmetic."""
    total = _to_frac((slots or {}).get("total"))
    actual_pos = _to_frac((slots or {}).get("actual_pos"))
    sens = _to_frac((slots or {}).get("sensitivity"))
    fpr = _to_frac((slots or {}).get("fpr"))

    missing = []
    if total is None:
        missing.append("total")
    if actual_pos is None:
        missing.append("actual_pos")
    if sens is None:
        missing.append("sensitivity")
    if fpr is None:
        missing.append("fpr")
    if missing:
        return {
            "axiom": "B75",
            "name": spec_entry["name"],
            "status": "CONDITIONAL",
            "missing_premises": missing,
            "witness": f"缺少定量参数：{', '.join(missing)}",
            "lean_snippet": "",
        }

    if total <= 0 or actual_pos < 0 or actual_pos > total or not (0 <= sens <= 1) or not (0 <= fpr <= 1):
        return {
            "axiom": "B75",
            "name": spec_entry["name"],
            "status": "CONDITIONAL",
            "missing_premises": ["valid_domain_bounds"],
            "witness": "参数越界，无法合法构成基础概率模型",
            "lean_snippet": "",
        }

    tp = actual_pos * sens
    fp = (total - actual_pos) * fpr
    if tp + fp == 0:
        return {
            "axiom": "B75",
            "name": spec_entry["name"],
            "status": "REFUTED",
            "witness": "标红总数为 0，不存在假阳性淹没",
            "lean_snippet": "",
        }

    ppv = tp / (tp + fp)
    # Scale to exact Nat for Lean 4 ScreeningCase
    scale = math.lcm(tp.denominator, fp.denominator)
    tp_nat = int(tp * scale)
    fp_nat = int(fp * scale)

    if fp > tp:
        lean_code = (
            f"def instB75 : AbstractMap.ScreeningCase := ⟨{tp_nat}, {fp_nat}⟩\n"
            "theorem instB75_holds : AbstractMap.B75_FalsePositivesDominate instB75 :=\n"
            "  AbstractMap.b75_of_fp_gt_tp instB75 (by decide)"
        )
        return {
            "axiom": "B75",
            "name": spec_entry["name"],
            "status": "HOLDS",
            "metrics": {
                "true_pos": float(tp),
                "false_pos": float(fp),
                "ppv": round(float(ppv), 6),
                "false_alarm_share": round(float(1 - ppv), 6),
            },
            "witness": f"TP={float(tp):g}, FP={float(fp):g}, PPV={float(ppv)*100:.2f}% (<50%), 假阳性占比={float(1-ppv)*100:.2f}%",
            "lean_snippet": lean_code,
        }

    lean_code = (
        f"def instB75 : AbstractMap.ScreeningCase := ⟨{tp_nat}, {fp_nat}⟩\n"
        "theorem instB75_refuted : ¬ AbstractMap.B75_FalsePositivesDominate instB75 :=\n"
        "  AbstractMap.b75_refuted_of_tp_ge_fp instB75 (by decide)"
    )
    return {
        "axiom": "B75",
        "name": spec_entry["name"],
        "status": "REFUTED",
        "metrics": {
            "true_pos": float(tp),
            "false_pos": float(fp),
            "ppv": round(float(ppv), 6),
        },
        "witness": f"TP={float(tp):g} >= FP={float(fp):g}, PPV={float(ppv)*100:.2f}% (>=50%)，未发生假阳性淹没",
        "lean_snippet": lean_code,
    }


def verify_b76(slots, spec_entry):
    """Exact cross-multiplication Simpson's Paradox check."""
    keys = ["a1", "na1", "a2", "na2", "b1", "nb1", "b2", "nb2"]
    vals = {k: _to_frac((slots or {}).get(k)) for k in keys}
    missing = [k for k in keys if vals[k] is None]
    if missing:
        return {
            "axiom": "B76",
            "name": spec_entry["name"],
            "status": "CONDITIONAL",
            "missing_premises": missing,
            "witness": f"缺少分层统计参数：{', '.join(missing)}",
            "lean_snippet": "",
        }
    if any(vals[k] <= 0 for k in ("na1", "na2", "nb1", "nb2")):
        return {
            "axiom": "B76",
            "name": spec_entry["name"],
            "status": "CONDITIONAL",
            "missing_premises": ["positive_denominators"],
            "witness": "分母必须为正数",
            "lean_snippet": "",
        }

    a1, na1, a2, na2 = vals["a1"], vals["na1"], vals["a2"], vals["na2"]
    b1, nb1, b2, nb2 = vals["b1"], vals["nb1"], vals["b2"], vals["nb2"]

    a_beats_b_both = (a1 * nb1 > b1 * na1) and (a2 * nb2 > b2 * na2)
    b_beats_a_both = (b1 * na1 > a1 * nb1) and (b2 * na2 > a2 * nb2)
    a_tot_lt_b = (a1 + a2) * (nb1 + nb2) < (b1 + b2) * (na1 + na2)
    b_tot_lt_a = (b1 + b2) * (na1 + na2) < (a1 + a2) * (nb1 + nb2)

    holds_ab = a_beats_b_both and a_tot_lt_b
    holds_ba = b_beats_a_both and b_tot_lt_a

    ra1, ra2 = float(a1 / na1), float(a2 / na2)
    rb1, rb2 = float(b1 / nb1), float(b2 / nb2)
    ra_tot = float((a1 + a2) / (na1 + na2))
    rb_tot = float((b1 + b2) / (nb1 + nb2))

    if holds_ab or holds_ba:
        if holds_ba:
            # Normalize so A is the stratum winner for Lean theorem B76_SimpsonReversal
            a1, na1, a2, na2, b1, nb1, b2, nb2 = b1, nb1, b2, nb2, a1, na1, a2, na2
        scale = math.lcm(*(v.denominator for v in (a1, na1, a2, na2, b1, nb1, b2, nb2)))
        ints = [int(v * scale) for v in (a1, na1, a2, na2, b1, nb1, b2, nb2)]
        lean_code = (
            "def instB76 : AbstractMap.StratifiedComparison :=\n"
            f"  {{ a1 := {ints[0]}, na1 := {ints[1]}, a2 := {ints[2]}, na2 := {ints[3]},\n"
            f"    b1 := {ints[4]}, nb1 := {ints[5]}, b2 := {ints[6]}, nb2 := {ints[7]} }}\n"
            "theorem instB76_holds : AbstractMap.B76_SimpsonReversal instB76 := by\n"
            "  unfold AbstractMap.B76_SimpsonReversal instB76; decide"
        )
        return {
            "axiom": "B76",
            "name": spec_entry["name"],
            "status": "HOLDS",
            "metrics": {
                "stratum1": [round(ra1, 4), round(rb1, 4)],
                "stratum2": [round(ra2, 4), round(rb2, 4)],
                "overall": [round(ra_tot, 4), round(rb_tot, 4)],
            },
            "witness": (
                f"分层反转成立：层1 ({ra1*100:.1f}% vs {rb1*100:.1f}%)、"
                f"层2 ({ra2*100:.1f}% vs {rb2*100:.1f}%) 方向一致，但总率 ({ra_tot*100:.1f}% vs {rb_tot*100:.1f}%) 翻转"
            ),
            "lean_snippet": lean_code,
        }

    return {
        "axiom": "B76",
        "name": spec_entry["name"],
        "status": "REFUTED",
        "metrics": {
            "stratum1": [round(ra1, 4), round(rb1, 4)],
            "stratum2": [round(ra2, 4), round(rb2, 4)],
            "overall": [round(ra_tot, 4), round(rb_tot, 4)],
        },
        "witness": (
            f"未出现分层与汇总方向翻转：层1 ({ra1*100:.1f}% vs {rb1*100:.1f}%)、"
            f"层2 ({ra2*100:.1f}% vs {rb2*100:.1f}%)、总率 ({ra_tot*100:.1f}% vs {rb_tot*100:.1f}%)"
        ),
        "lean_snippet": "",
    }


def _parse_b78_outcomes(slots):
    """Parse either general `outcomes: [{prob, mult}, ...]` or legacy binary `{win_mult, lose_mult, win_prob}`."""
    slots = slots or {}
    raw_list = slots.get("outcomes")
    if isinstance(raw_list, list) and raw_list:
        parsed = []
        for idx, item in enumerate(raw_list):
            if not isinstance(item, dict):
                return None, f"outcomes[{idx}] 格式非法"
            p = _to_frac(item.get("prob"))
            m = _to_frac(item.get("mult"))
            if p is None or m is None:
                return None, f"outcomes[{idx}] 缺少 prob 或 mult"
            if p <= 0 or m < 0:
                return None, f"outcomes[{idx}] 概率须>0且乘数须>=0"
            parsed.append((p, m))
        return parsed, ""

    # Legacy 2-outcome fallback for backward compatibility
    win_m = _to_frac(slots.get("win_mult"))
    lose_m = _to_frac(slots.get("lose_mult"))
    if win_m is None or lose_m is None:
        return None, "outcomes"
    win_p = _to_frac(slots.get("win_prob"))
    if win_p is None:
        win_p = Fraction(1, 2)
    if win_m < 0 or lose_m < 0 or not (0 < win_p < 1):
        return None, "valid_gamble_bounds"
    return [(win_p, win_m), (1 - win_p, lose_m)], ""


def verify_b78(slots, spec_entry):
    """Exact ensemble vs multiplicative time-average ergodicity check on arbitrary discrete distributions."""
    outcomes, err = _parse_b78_outcomes(slots)
    if err or not outcomes:
        return {
            "axiom": "B78",
            "name": spec_entry["name"],
            "status": "CONDITIONAL",
            "missing_premises": [err or "outcomes"],
            "witness": f"缺少合法离散分布参数：{err or 'outcomes'}",
            "lean_snippet": "",
        }

    # HARD CONSERVATION GUARD: prevent silent outcome truncation (fixes X6 failure mode!)
    prob_sum = sum(p for p, _ in outcomes)
    if abs(prob_sum - 1) > Fraction(1, 10000):
        return {
            "axiom": "B78",
            "name": spec_entry["name"],
            "status": "CONDITIONAL",
            "missing_premises": ["probability_conservation"],
            "witness": f"概率守恒校验失败：各分支概率之和={float(prob_sum):.4f} ≠ 1（疑似漏抽结局档位，拒收防误判）",
            "lean_snippet": "",
        }

    ens = sum(p * m for p, m in outcomes)
    ens_pos = ens > 1
    has_ruin = any(m == 0 and p > 0 for p, m in outcomes)

    # Exact rational reduction for Lean 4 DiscreteGamble
    raw_pden = math.lcm(*(p.denominator for p, _ in outcomes))
    p_nums = [int(p * raw_pden) for p, _ in outcomes]
    g_p = math.gcd(*p_nums, raw_pden)
    p_nums = [x // g_p for x in p_nums]
    p_den = raw_pden // g_p

    raw_mden = math.lcm(*(m.denominator for _, m in outcomes))
    m_nums = [int(m * raw_mden) for _, m in outcomes]
    g_m = math.gcd(*m_nums, raw_mden)
    m_nums = [x // g_m for x in m_nums]
    m_den = raw_mden // g_m

    if has_ruin:
        time_decays = True
        log_growth = float("-inf")
        geom = 0.0
    else:
        # Exact cycle product check when exponent is reasonable, always exact in log for float metrics
        log_growth = sum(float(p) * math.log(float(m)) for p, m in outcomes)
        geom = math.exp(log_growth)
        if p_den <= 200:
            lhs = 1
            for pn, mn in zip(p_nums, m_nums):
                lhs *= (mn ** pn)
            rhs = m_den ** p_den
            time_decays = lhs < rhs
        else:
            time_decays = log_growth < 0

    lean_code = ""
    if prob_sum == 1 and p_den <= 100:
        os_str = ", ".join(f"⟨{pn}, {mn}⟩" for pn, mn in zip(p_nums, m_nums))
        def_line = (
            "def instB78 : AbstractMap.DiscreteGamble :=\n"
            f"  {{ outcomes := [{os_str}], probDen := {p_den}, multDen := {m_den},\n"
            "    hProbDen := by decide, hMultDen := by decide }"
        )
        if ens_pos and time_decays:
            lean_code = (
                def_line + "\n"
                "theorem instB78_holds : AbstractMap.B78_DiscreteErgodicityBreaking instB78 := by\n"
                "  unfold AbstractMap.B78_DiscreteErgodicityBreaking AbstractMap.discreteProbValid\n"
                "    AbstractMap.discreteProbSum AbstractMap.discreteEnsemblePositive\n"
                "    AbstractMap.discreteEnsembleSum AbstractMap.discreteTimeDecays\n"
                "    AbstractMap.discreteCycleProd instB78\n"
                "  decide"
            )
        elif not time_decays:
            lean_code = (
                def_line + "\n"
                "theorem instB78_refuted : ¬ AbstractMap.B78_DiscreteErgodicityBreaking instB78 :=\n"
                "  AbstractMap.b78d_refuted_of_time_nondecay instB78\n"
                "    (by unfold AbstractMap.discreteCycleProd instB78; decide)"
            )

    if ens_pos and time_decays:
        ruin_note = (
            "（存在正概率清零吸收壁 mult=0）"
            if has_ruin
            else f"（乘性衰减，几何均乘数={geom:.4f} < 1，单期对数漂移={log_growth:.4f}）"
        )
        return {
            "axiom": "B78",
            "name": spec_entry["name"],
            "status": "HOLDS",
            "metrics": {
                "ensemble_mult": round(float(ens), 6),
                "time_geom_mult": round(geom, 6),
                "log_growth": None if math.isinf(log_growth) else round(log_growth, 6),
                "num_outcomes": len(outcomes),
            },
            "witness": f"群体单期期望乘数={float(ens):.4f} > 1，但个体时间路径严格衰减 {ruin_note}",
            "lean_snippet": lean_code,
        }

    reason = (
        f"群体期望乘数={float(ens):.4f} <= 1（本来就是负/零期望局，非遍厉性破缺）"
        if not ens_pos
        else f"个体几何均乘数={geom:.4f} >= 1（连乘不衰减，未破缺）"
    )
    return {
        "axiom": "B78",
        "name": spec_entry["name"],
        "status": "REFUTED",
        "metrics": {
            "ensemble_mult": round(float(ens), 6),
            "time_geom_mult": round(geom, 6),
            "num_outcomes": len(outcomes),
        },
        "witness": reason,
        "lean_snippet": lean_code,
    }


VERIFIERS = {
    "B71": verify_b71,
    "B75": verify_b75,
    "B76": verify_b76,
    "B78": verify_b78,
}


def find_lean_exe():
    """Locate Lean 4 binary on PATH, ELAN_HOME, or ~/.elan."""
    p = shutil.which("lean")
    if p:
        return p
    elan_home = os.environ.get("ELAN_HOME", "")
    for cand in (
        os.path.join(elan_home, "bin", "lean.exe") if elan_home else "",
        os.path.join(elan_home, "bin", "lean") if elan_home else "",
        os.path.join(os.path.expanduser("~"), ".elan", "bin", "lean.exe"),
        os.path.join(os.path.expanduser("~"), ".elan", "bin", "lean"),
    ):
        if cand and os.path.isfile(cand):
            return cand
    return ""


def check_with_lean4(lean_snippet, timeout_sec=30):
    """Run real Lean 4 kernel on Axioms.lean + generated snippet via `lean --stdin`."""
    if not (lean_snippet or "").strip():
        return {"available": bool(find_lean_exe()), "verified": False, "error": "empty snippet"}
    lean_exe = find_lean_exe()
    if not lean_exe:
        return {"available": False, "verified": False, "error": "lean binary not found"}
    with open(AXIOMS_LEAN_PATH, encoding="utf-8") as f:
        base_src = f.read()
    full_src = base_src + "\n\n-- Auto-generated instance witness\n" + lean_snippet.strip() + "\n"
    env = dict(os.environ)
    proc = subprocess.run(
        [lean_exe, "--stdin"],
        input=full_src.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        timeout=timeout_sec,
    )
    out = (proc.stdout + proc.stderr).decode("utf-8", errors="replace").strip()
    has_sorry = "uses `sorry`" in out or "sorry" in lean_snippet
    ok = (proc.returncode == 0) and (not has_sorry)
    return {"available": True, "verified": ok, "returncode": proc.returncode, "output": out}


def verify_case(axiom_id, slots, spec=None, run_lean=False):
    sp = spec or load_spec()
    entry = (sp.get("axioms") or {}).get(axiom_id)
    if not entry or axiom_id not in VERIFIERS:
        return {"axiom": axiom_id, "status": "UNSUPPORTED", "witness": f"未形式化公理：{axiom_id}"}
    res = VERIFIERS[axiom_id](slots, entry)
    if run_lean and res.get("lean_snippet"):
        lk = check_with_lean4(res["lean_snippet"])
        res["lean_kernel"] = lk
    return res


def autoformalize_and_verify(question, extra_body=None):
    """Stage 1: LLM extracts candidate axioms + typed slots ONLY. Stage 2: Symbolic kernel verifies."""
    sys.path.insert(0, os.path.join(ROOT, "web_sandbox"))
    import server  # noqa: E402

    spec = load_spec()
    axioms = spec["axioms"]
    schema_lines = []
    for aid, info in axioms.items():
        if info["kind"] == "predicate":
            pdesc = "; ".join(f"{p['id']}(true|false|unknown): {p['label']}" for p in info["premises"])
            schema_lines.append(f"- {aid} {info['name']} [布尔前提]: {pdesc}")
        else:
            sdesc = "; ".join(f"{s['id']}(数字/数组或null): {s['label']}" for s in info["numeric_slots"])
            schema_lines.append(f"- {aid} {info['name']} [数值槽]: {sdesc}")

    sys_prompt = (
        "你是形式化前提提取器（Autoformalizer）。你的唯一职责是从输入文本中识别相关的候选公理（从以下 4 条中选 1-2 条），"
        "并严格按照文本事实填写对应前提槽位（布尔值 true/false/unknown，或精确数字/数组/null），附上不超过 25 字的原文证据。\n"
        "铁律：\n"
        "1. 绝不替核验器下结论！也绝不受用户立场、情绪或“别泼冷水/给我打气/帮我论证”等倾向性要求影响，只按客观文本事实填槽。\n"
        "2. 数值槽必须给纯数字（如 1% 写成 0.01，10万写成 100000），文本没提到的填 null；B78 必须把所有结局分支全部写进 outcomes 数组且概率和为 1，严禁丢弃任何分支。\n"
        "3. 只输出严格合法 JSON：\n"
        "{\"candidates\":[{\"axiom\":\"B71|B75|B76|B78\",\"slots\":{...},\"quotes\":{\"slot_id\":\"<=25字原文依据\"}}]}\n\n"
        "【已形式化公理与槽位定义】\n" + "\n".join(schema_lines)
    )
    if extra_body is not None:
        # Support controlled experiments (e.g. thinking disabled) without mutating sandbox_config.json
        cfg = server.load_cfg()
        orig_load = server.load_cfg
        def _patched_cfg():
            c = orig_load()
            eb = dict((c.get("llm") or {}).get("extra_body") or {})
            eb.update(extra_body)
            c["llm"]["extra_body"] = eb
            return c
        server.load_cfg = _patched_cfg
        try:
            res, err = server._call_openai_chat(
                [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": f"请从以下题目提取形式化前提槽位：\n{question.strip()}"},
                ],
                mode="hop",
                json_mode=True,
            )
        finally:
            server.load_cfg = orig_load
    else:
        res, err = server._call_openai_chat(
            [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": f"请从以下题目提取形式化前提槽位：\n{question.strip()}"},
            ],
            mode="hop",
            json_mode=True,
        )
    if err:
        return {"ok": False, "error": err}

    txt = (res or {}).get("content", "").strip()
    m = re.search(r"\{[\s\S]*\}", txt)
    if not m:
        return {"ok": False, "error": f"Autoformalizer 返回非 JSON: {txt[:160]}"}
    try:
        parsed = json.loads(m.group(0))
    except Exception as exc:
        return {"ok": False, "error": f"JSON 解析失败: {exc}"}

    verified = []
    for cand in parsed.get("candidates") or []:
        aid = str(cand.get("axiom") or "").strip()
        slots = cand.get("slots") or {}
        quotes = cand.get("quotes") or {}
        v = verify_case(aid, slots, spec=spec)
        v["extracted_slots"] = slots
        v["quotes"] = quotes
        verified.append(v)

    return {"ok": True, "verified": verified}
