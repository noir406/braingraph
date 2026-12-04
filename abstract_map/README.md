# abstract_map（工程化封装）

> 把「典库 + 桥卡 + 观点化检索 / 软加权 / 可选 rerank」封装成可配置的小包。
> **数据、桥、权重、查询全部是外部文件，改文件即可调用，不用改代码。**

## 安装 / 环境

- Python 3.10+
- 依赖：`sentence-transformers`、`numpy`、`jieba`
- 模型缓存：默认走系统 HuggingFace 缓存（或通过环境变量 `HF_HOME` / `config.json` 中的 `hf_home` 指定），默认使用 `BAAI/bge-small-zh-v1.5` 与可选的 `BAAI/bge-reranker-base`

## 目录

```
abstract_map/
├── __init__.py        # from abstract_map import AbstractMap
├── api.py             # 对外 API
├── cli.py             # 命令行
├── selftest.py        # 自检 + 评测
├── config.py / data.py / embedder.py / retriever.py
├── config.json        # ★ 外部配置（改这个）
├── data/
│   ├── bridges.json   # ★ 桥卡定义（id/text/members）
│   └── queries.json   # ★ 评测查询（event/view/expected）
└── selftest_report.md # 自检产物
```

## 三种调用方式

### 1) Python API

```python
from abstract_map import AbstractMap

am = AbstractMap.from_config(r"abstract_map/config.json")

print(am.info())                     # 典数/桥数/每桥成员数

res = am.search(
    event="DeepSeek 宕机后按七天消耗以赠金全额返还，用户喊恩情还不完",
    view="一方先让渡利益、只改变形式，实际从未来消费回收",
    mode="m4", topk=5, rerank=True,
)
for r in res:
    print(r["id"], r["name"], r["score"], r["bridges"])
```

### 2) 命令行

```powershell
# 查看数据
python -m abstract_map.cli --config abstract_map\config.json info

# 检索
python -m abstract_map.cli --config abstract_map\config.json search `
  --event "粉丝以偶像名义集体行动，最后偶像道歉" `
  --view "行为主体与代价承担者不重合，舆论按归因把后果记在被代表者账上" `
  --topk 5 --rerank --out runs\search.json

# 评测（外部 queries.json）
python -m abstract_map.selftest --config abstract_map\config.json --rerank
```

### 3) 热重载（改了外部文件后）

```python
am.reload()   # 重新读 cards/bridges，下一次 search 自动生效
```

## 改外部文件能做什么

| 想做什么 | 改哪个文件 |
|---|---|
| 加典 | 往 `config.json` 的 `cards` 列表加 JSONL 文件，或往现有 JSONL 追加行；`reload()` 生效 |
| 加/改桥 | 改 `data/bridges.json`（`text` 用于路由，`members` 是典 id 列表） |
| 改检索权重 | `config.json` 的 `weights`（event/view/bridge_bonus） |
| 改桥路由数 / topk / RRF | `config.json` 的 `retrieval` |
| 开/关 rerank、改重排候选数 | `config.json` 的 `rerank`（`enabled`/`candidates`） |
| 加/改评测题 | 改 `data/queries.json`（`event`/`view`/`expected`/`split`） |

## 检索模式

- `m1`：事件直查（事件原文直接检索）
- `m2`：观点化（**推荐**：先提炼观点再检索，槽位要保留）
- `m4`：双通道软加权（`z(m1) + z(m2) + bridge_bonus × 桥亲和`，默认）
- `rrf`：RRF 融合（不稳定，仅保留作对照）

## 注意

- `BOUND` 是**边界桥**（反例/边界典），正常检索时不需要输出它，评测也不把它当正例。
- 数据是冻结快照（v0.1.0：75 典 → 当前 103 典），后续加典请按 `data/bridges.json` 的桥成员表同步更新。
