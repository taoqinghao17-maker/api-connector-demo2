# 仓库发货 API

这是供自定义连接器验收使用的独立本地业务服务。接口通过真实 HTTP 访问，业务数据保存在 SQLite 中；管理接口会持久化修改业务记录。它是本地演示系统，不是第三方公网服务。

## 启动

在项目根目录执行：

```sh
python3 scripts/ai_acceptance_api.py --port 8791
```

默认地址：`http://127.0.0.1:8791`。数据库：`.local/ai-acceptance/api.db`。请求日志：`.local/ai-acceptance/requests.jsonl`。重启服务保留业务数据和变更阶段；需要重复初始验收时，使用新的 `--database` 路径，不需要删除已有数据。

健康检查：`GET /health`，无需认证。

## 认证

所有业务和管理接口均使用：

```http
Authorization: Bearer demo-ai-acceptance-token
```

这是仅用于本地验收的演示 Token。无效 Token 返回 HTTP 401。连接器参数只需要提供认证 Token，API 地址是连接器实现中的固定业务地址。

所有响应为 UTF-8 JSON。POST 请求必须使用 `Content-Type: application/json` 和 JSON 对象 body。

## 1. 获取仓库

```http
GET /v1/warehouses
```

成功响应：

```json
{
  "warehouses": [
    {"warehouse_id": "W1", "name": "上海仓库"},
    {"warehouse_id": "W2", "name": "杭州仓库"}
  ]
}
```

仓库列表没有分页。仓库 ID 是后续发货单查询 URL 的路径参数；遍历实际返回的仓库，不能只读取一个仓库。

## 2. 查询仓库的发货单

```http
POST /v1/warehouses/{warehouse_id}/shipments/query
```

初次请求的 JSON body：

```json
{
  "changed_since": "2026-12-01T00:00:00Z",
  "page_cursor": null,
  "page_size": 2
}
```

| 字段 | 规则 |
| --- | --- |
| `changed_since` | 可省略或为 null，表示读取全部；有值时必须为带时区的 ISO 8601 时间，筛选 `changed_at >= changed_since` |
| `page_cursor` | 第一页为 null 或省略；后续页原样传递上一页的 `pagination.next_cursor` |
| `page_size` | 整数，范围 1～2，默认 2 |

成功响应示例：

```json
{
  "rows": [
    {
      "shipment_id": "S1001",
      "warehouse_id": "W1",
      "changed_at": "2026-12-01T08:00:00Z",
      "status": "packing",
      "lines": [
        {"line_id": "L1", "sku": "MOUSE-001", "quantity": 2},
        {"line_id": "L2", "sku": "KEYBOARD-002", "quantity": 1}
      ]
    }
  ],
  "pagination": {"next_cursor": "opaque-string-returned-by-the-service"}
}
```

`next_cursor` 是不透明字符串，不能按页码计算、解析或递增。下一页请求仍为同一个 POST URL，保留该仓库的 `changed_since`、`page_size`，只替换 `page_cursor`。`next_cursor` 为 null 时结束当前仓库的分页。每次进入另一个仓库，都从 null 开始，不能共享分页游标。

每个仓库内按 `(changed_at, shipment_id)` 升序返回。仓库列表返回 W1 后再返回 W2，但 W1 的最新发货时间晚于 W2；跨仓库没有全局时间顺序。所有仓库须固定同一个本次起始 `changed_since` 查询，所有仓库的所有页成功读取后，才能把本次所有记录的最大 `changed_at` 作为共享增量进度。不能读取第一个仓库后就改变其他仓库的本次查询起点。空结果不推进进度。

`>=` 可能重读边界记录，发货单需要按 `shipment_id` 更新写入。此接口不提供发货单物理删除事件。

## 数据表与明细语义

建议输出三张逻辑源表：

| 表 | 字段 | 主键 | 读取语义 |
| --- | --- | --- | --- |
| `warehouses` | `warehouse_id` STRING、`name` STRING | `warehouse_id` | 全量仓库列表 |
| `shipments` | `shipment_id` STRING、`warehouse_id` STRING、`changed_at` STRING、`status` STRING | `shipment_id` | 按 `changed_at` 增量查询 |
| `shipment_lines` | `shipment_id` STRING、`line_id` STRING、`sku` STRING、`quantity` INTEGER | `shipment_id` + `line_id` | `shipments.lines` 的子表，继承主表的读取和进度 |

`lines` 始终是这张发货单当前的完整明细数组，不是明细变更列表。关联字段 `shipment_id` 来自主表；原始数组元素没有这个字段。不同发货单的 `line_id` 可以重复，不能单独以 `line_id` 作为全局主键，也不能按数组下标生成主键。

`lines: []` 表示当前发货单已没有明细。拆分子表后，应清空该发货单旧的全部子行；明细由多条减少为一条时，也应删除已不再存在的旧子行。未拆分时，保留原始 `lines` JSON 数组作为主表字段。

## 错误

| HTTP 状态 | 含义 |
| --- | --- |
| 400 | 请求不是 JSON 对象、时间不含时区、分页大小非法、分页游标被修改或被用于其他查询 |
| 401 | Token 缺失或错误 |
| 404 | 仓库不存在，或 URL 不存在 |
| 409 | 分页过程中业务数据被管理接口修改；需要从最后确认的增量进度重新开始当前读取 |
| 503 | 仓库接口暂时不可用；可以重试，不能作为空结果，也不能在读取未全部成功时推进共享增量进度 |

错误响应为 `{"error": "可读错误信息"}`。连接器应将非成功状态视为失败，不能把错误对象作为数据输出，也不能在失败后提交新的同步进度。业务请求应设置超时。

## 管理接口与验收预期

管理接口只供验收人员使用，连接器不得调用它们。

`GET /admin/snapshot` 返回当前 `stage`、`fault_enabled`、完整 `warehouses` 和嵌套 `shipments`，用于独立核对目标数据库。

`POST /admin/fault`，body 为 `{"enabled": true}`，只让 W2 的发货查询返回 HTTP 503；仓库列表、W1 和管理接口正常。发送 `{"enabled": false}` 恢复。故障标记持久化，但不改变业务数据及其增量时间。这个开关用于验证先读取 W1 成功、后读取 W2 失败时不会提前确认共享断点。管理接口同样需要演示 Bearer Token。

`POST /admin/advance`，body 为 `{}`，应用下一批业务变化并返回修改后的完整快照。共提供两批变化，第三次调用返回 409。

| 阶段 | 业务变化 | 仓库数 | 发货单数 | 拆分后的明细总数 |
| --- | --- | --- | --- | --- |
| stage 0 | 初始数据；W1 有三张发货单，需要两页；W2 有一张。S1003 的明细为空 | 2 | 4 | 6 |
| stage 1 | S1001 状态改为 shipped，明细从 2 条减少为 1 条；W2 新增 S1005，含 2 条明细 | 2 | 5 | 7 |
| stage 2 | S1001 状态改为 cancelled，明细清空 | 2 | 5 | 6 |

初始发货时间在 2026-12-01，W1 的最大时间为 12:00、W2 为 11:00；第一批变化中，W1 的 S1001 为 2026-12-02T10:01:00Z，W2 的 S1005 为 2026-12-02T09:01:00Z；第二批为 2026-12-02T11:02:00Z。变化时间严格晚于之前已确认进度，但同一批的仓库顺序不是全局时间顺序。

每阶段同步成功后重复执行一次，目标表行数应保持稳定。同步失败或调试时不得修改生产同步断点。JSON 模式中，stage 0 发货单为 4 条，stage 1 与 stage 2 均为 5 条，数组内容必须与接口当前快照一致。
