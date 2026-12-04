# 机制反事实沙盘 · 泥人原型 (`web_sandbox/`)

面向人类使用的最小互动原型（只读引用冻结资产，不改 `abstract_map/`）：
- 6 域 93 叶桥 + 363 条演化边（`markov-v2.2`）+ 258 张去成语现代卡（右上角可临时切回全量 404 卡）；
- 支持修改扰动条件 `Δ` 观察反事实分支翻转、逐跳推演与回退；
- 内置「无桥裸梗对撞」提示词生成器（隐藏桥编号防坍缩）、`认/不认` 偏好账本（导出 JSONL）与私有纠偏注脚。

## 两种打开方式

1. **零启动离线单页（最省事）**：直接双击打开 `web_sandbox/sandbox_standalone.html`。
2. **本地服务模式（接入真实 BGE 条件多跳 + 磁盘持久化账本 + 可选裸模型直跑）**：
   ```sh
   python web_sandbox/server.py --port 8765
   ```
   浏览器访问 `http://localhost:8765`。若需页面内直跑对撞，可复制 `web_sandbox/sandbox_config.example.json` 为 `web_sandbox/sandbox_config.json` 并填入模型参数，或在终端设置 `OPENAI_API_KEY`（及可选 `OPENAI_BASE_URL` / `OPENAI_MODEL`）。

## 重建单页产物
数据变动后执行：
```sh
python web_sandbox/build_bundle.py
```
