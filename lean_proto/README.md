# `lean_proto` — 形式化前提核验与 Lean 4 原型

## 目标

验证把 `abstract-map-v2` 的机制桥从「散文标签」升级为「显式前提 + 阻断器 + 机器可校验 Lean 4 引理」后，能否补齐纯标签路由的 3 个硬缺口：

1. **真值极性**：区分 `HOLDS`（成立）、`REFUTED`（前提被阻断证伪）与 `CONDITIONAL`（前提缺失，给出待补槽位）。
2. **分工边界**：LLM 只做 Autoformalizer（从自然语言抽取带原文引证的布尔前提或数值参数），**禁止 LLM 自行裁决成立/证伪**；最终真值由确定性符号核验器（以及对应的 Lean 4 定理）给出。
3. **可编译 Lean 4 见证**：[Axioms.lean](Axioms.lean) 为零 `sorry`、零 Mathlib 依赖的纯 Lean 4 核心证明文件；每次核验还会自动生成对应实例的 Lean 4 检验片段。

## 目录结构

- `Axioms.lean`：4 条试点机制（`B71` 存量自噬、`B75` 基础概率翻转、`B76` 辛普森悖论、`B78` 遍厉性破缺）的纯 Lean 4 定理与反例见证。
- `axioms_spec.json`：机器可读的前提/阻断器与数值槽规范。
- `verifier.py`：确定性符号核验器 + LLM Autoformalizer + Lean 4 实例代码生成器。
- `test_verifier.py`：零网络依赖的确定性单测（覆盖 `HOLDS` / `REFUTED` / `CONDITIONAL`）。
- `run_barbed_eval.py`：用同一批倒钩题（`Q1` / `Q2` / `Q3` / `Q5`）跑端到端实测。

## 运行方式

```powershell
# 1. 运行确定性单测（无需 API）
python -m unittest discover -s lean_proto -q

# 2. 若本机安装了 Lean 4，可直接校验定理文件（零 sorry）
lean lean_proto/Axioms.lean

# 3. 端到端倒钩题实测（调用 web_sandbox/sandbox_config.json 或 OPENAI_API_KEY 中的模型）
python lean_proto/run_barbed_eval.py
```
