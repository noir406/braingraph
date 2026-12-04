# Abstract Map (v0.1 Prototype)

**Abstract Map** 是一个将「结构机制桥图谱 + 反事实条件多跳推演 + Lean 4 形式化前提核验」结合在一起的公开原型项目。

给定一个现实事件与想表达的观点/扰动条件，系统可以：
1. **机制桥与典故检索（`abstract_map/`）**：将事件与观点映射到六大理论域、93 座活跃叶桥及 400+ 张机制/典故卡，支持视角双通道检索（`m4`）、方向增量重排与去成语过滤（保留 258 张现代案例/影视/机制卡）。
2. **条件多跳反事实推演与互动沙盘（`web_sandbox/`）**：基于 `markov-v2.2` 有向演化图（`P(B_{t+1} | B_t, Δ)`），支持输入不同扰动条件 `Δ` 观察反事实分支翻转、多跳防环推演与浏览器端离线/本地互动探索（沙盘内置 103 叶桥、392 条演化边与 403 张卡）。
3. **Lean 4 形式化前提核验原型（`lean_proto/`）**：针对 `B71`（存量自噬）、`B75`（基础概率翻转）、`B76`（辛普森悖论）与 `B78`（有限离散分布遍厉性破缺）4 条试点机制，提供零 `sorry`、零 Mathlib 依赖的纯 Lean 4 定理文件与确定性符号核验器，严格区分 `HOLDS` / `REFUTED` / `CONDITIONAL`，防止 LLM 自行拍板或数值幻觉。

---

## 目录结构

```text
.
├── abstract_map/              # 核心检索、要素门控、条件多跳推演引擎与配置
│   ├── api.py / cli.py        # Python API 与 CLI（info / search / forecast）
│   ├── config.json            # 运行配置（模型、权重、卡库清单）
│   └── data/                  # 桥定义、马尔可夫转移图、代表卡与要素侧表
├── web_sandbox/               # 互动式机制反事实沙盘
│   ├── sandbox_standalone.html# 零启动离线单页（可直接用浏览器打开）
│   ├── server.py              # 本地服务（接入 BGE 多跳与可选 LLM 对撞）
│   ├── build_bundle.py        # 重编 sandbox_data.json 与单页 HTML
│   └── sandbox_config.example.json
├── lean_proto/                # Lean 4 形式化前提核验原型
│   ├── Axioms.lean            # 纯 Lean 4 核心定理与反例见证（零 sorry）
│   ├── axioms_spec.json       # 机器可读前提/数值槽定义
│   ├── verifier.py            # 确定性符号核验器 + Autoformalizer + Lean 代码生成
│   ├── test_verifier.py       # 零网络确定性单测（若安装 Lean 4 则调用真实内核）
│   └── run_barbed_eval.py     # 倒钩题端到端实测脚本
├── audit_v1/                  # 运行时/单测依赖的桥名表、元组表、预生成服务与评测样本
├── docs/                      # 理论基底矩阵与 v0.1 基准实验总结
├── tests/                     # 契约回归与反事实多跳单测
├── *.jsonl                    # 机制/典故卡库（32 个分片文件）
├── requirements.txt
├── NOTICE
├── LICENSE                     # 代码：Apache-2.0
└── LICENSE-DATA                # 数据与文档：CC BY-SA 4.0
```

---

## 快速开始

### 1. 环境准备

需要 Python 3.10+：

```sh
pip install -r requirements.txt
```

- 首次运行向量检索（`search` / `forecast` / `tests`）会加载 HuggingFace 模型 `BAAI/bge-small-zh-v1.5`（可选重排模型 `BAAI/bge-reranker-base`）。
- 如需指定自定义模型缓存目录或离线运行，可设置环境变量：
  ```sh
  export HF_HOME=/path/to/hf_cache
  export HF_HUB_OFFLINE=1
  export TRANSFORMERS_OFFLINE=1
  ```
- 如需运行真实 Lean 4 内核校验，请安装 [elan / Lean 4](https://lean-lang.org/) 并确保 `lean` 在 `PATH` 中（或设置 `ELAN_HOME`）。

### 2. CLI 与 Python 引擎

```sh
# 盘点卡库与桥图统计（无需加载向量模型）
python -m abstract_map.cli --config abstract_map/config.json info

# 事件 + 观点检索（默认开启去成语过滤；加 --allow-idioms 可切回全量卡）
python -m abstract_map.cli --config abstract_map/config.json search \
  --event "裁员公告将裁员称为组织优化" \
  --view "命名方式掩盖了实际削减" \
  --topk 5

# 条件多跳反事实推演
python -m abstract_map.cli --config abstract_map/config.json forecast \
  --event "五人合租厨房长期没人倒垃圾，口头罚款全部失效" \
  --view "公共责任分散导致全员旁观停摆" \
  --trigger "改轮值先后顺序，分粥者最后取水，绑定个人自利" \
  --hops 2 --topk 3
```

### 3. 互动反事实沙盘（Web Sandbox）

- **离线单页模式**：直接用浏览器打开 `web_sandbox/sandbox_standalone.html`。
- **本地服务模式**：
  ```sh
  python web_sandbox/server.py --port 8765
  ```
  浏览器访问 `http://localhost:8765`。若需启用 LLM 补分支或对撞，可复制 `web_sandbox/sandbox_config.example.json` 为 `web_sandbox/sandbox_config.json` 并填入 OpenAI 兼容接口配置，或在终端设置 `OPENAI_API_KEY`（及可选 `OPENAI_BASE_URL` / `OPENAI_MODEL`）。

### 4. Lean 4 形式化核验原型

```sh
# 运行确定性符号核验 + 真实 Lean 4 内核校验单测（无需 API）
python -m unittest discover -s lean_proto -p "test_*.py" -q

# 直接用 Lean 4 编译器校验核心公理文件（零 sorry）
lean lean_proto/Axioms.lean
```

---

## 运行全部单测

```sh
# 1. 核心检索、卡桥契约与条件多跳反事实单测（12 项）
python -m unittest discover -s tests -q

# 2. Lean 4 符号与内核核验单测（7 项）
python -m unittest discover -s lean_proto -p "test_*.py" -q
```

---

## 技术文档与实验记录

- [理论基底矩阵（Theoretical Backbone Matrix v2.0）](docs/THEORETICAL_BACKBONE_MATRIX.md)：六大理论域、12 组方向对偶轴与 48 个正交机制格设计说明。
- [Lean 4 数值核验与多跳烟雾弹倒钩盲评总结](docs/EXPERIMENT_20261204_SMOKESCREEN_AND_LEAN.md)：v0.1 原型的定量评测与适用边界分析。

---

## 安全说明

- 本仓库不包含任何 API Key、凭据、本机缓存路径或运行日志。
- 本地配置文件（`web_sandbox/sandbox_config.json`、`audit_v1/judge_config.json`）及运行数据目录（`web_sandbox/data/`、`abstract_map/runs/`）均已加入 `.gitignore`。

---

## 许可协议

本项目采用「代码 + 数据/文档」双协议：

| 范围 | 协议 | 文件 |
|---|---|---|
| 代码（`*.py`、`*.lean`、`*.html` / `*.js` / `*.css`、构建脚本） | [Apache License 2.0](LICENSE) | `LICENSE` |
| 数据与文档（`abstract_map/data/`、`audit_v1/` 数据表、`*.jsonl` 卡库、`docs/` 与 README） | [CC BY-SA 4.0](LICENSE-DATA) | `LICENSE-DATA` |

使用本项目的桥/边图谱、卡库与理论矩阵时，必须保留署名并以相同协议共享衍生数据；代码部分另含明确的专利授权条款（Apache-2.0 第 3 节）。
