# 桥图 schema（节点 + 边 + 卡）

## 节点

### 桥

```json
{
  "id": "B4a1",
  "name": "强制定义",
  "level": "subtype",
  "text": "...",
  "features": {"act": "强制定义", "object": "事实", "agent": "权力方"},
  "exclusions": ["标签命名", "叙述改写"],
  "subtypes": [],
  "status": "active"
}
```

### 卡

```json
{
  "id": "D15",
  "name": "指鹿为马",
  "event": "...",
  "bridge_links": [
    {"bridge_id": "B4a1", "role": "primary", "weight": 1.0},
    {"bridge_id": "B4a", "role": "ancestor", "weight": 1.0},
    {"bridge_id": "B4a2", "role": "secondary", "weight": 0.4}
  ]
}
```

混合归属靠 `bridge_links`，不靠单字段 `bridge`。

## 边

统一文件：`bridge_edges.jsonl`

```json
{"from":"B4a","to":"B4a1","type":"subtype_of","directed":true,"weight":1.0,"condition":"always","source":"2026-11-10 split","verified":true}
```

允许的边类型，先只留六种：

| 类型 | 含义 | 用途 |
|---|---|---|
| `subtype_of` | 父→子 | 先父召回，再子收窄 |
| `contrasts_with` | 互斥/替代解释 | 排除假阳性 |
| `overlaps_with` | 部分重叠 | 加 secondary |
| `precedes` | 时间/推理上的前一步 | 两跳链 |
| `causes` | 因果链 | 解释传导 |
| `surface_variant` | 同结构不同说法 | 梗/表达变体 |

不要 `related_to`。没有条件的“相关”等于没建边。

## 检索

1. 由事件抽角色：谁/对谁/做了什么/结果/谁买单；
2. 用桥文本 + 卡 exemplar 召回候选；
3. 对候选过 facet 条件；
4. 沿 `subtype_of` 下钻：子桥命中就优先子桥；子桥全不中，父桥标 `generic` 或 `no_fit`；
5. 用 `contrasts_with` 排掉假阳性；用 `overlaps_with` 加 secondary；
6. 只有时间/因果证据成立时才走 `precedes` / `causes`，最多两跳；
7. 输出：`primary + secondary[] + path + confidence`；都不中 `no_fit`。

## 治理

- 每条边必须有 `condition`、`source`、`verified`、`version`；
- 边和节点一起冻结；改边要写变更日志；
- 审计：孤儿卡、父桥≠子桥并集、环、重复边、无 condition 边。
