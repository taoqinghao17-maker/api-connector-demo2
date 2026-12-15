请从零创建一个名为“我的仓库发货连接器”的自定义 API 连接器，按照当前平台 SDK 规范生成完整代码。

只生成代码建议，等我自己应用、调试和发布。必须真实请求下面的 API，不使用模拟数据。基础地址固定为 http://127.0.0.1:8792，不需要用户填写 base_url，也不要使用平台注入的 _base_url。

一、认证

唯一必填连接参数为 api_token，作为密钥参数。每个业务请求发送 Authorization: Bearer <api_token>。不要把 Token 写在代码中或设置默认 Token。

二、业务 API

1. GET /v1/warehouses

返回所有仓库，没有分页：

```json
{"warehouses":[{"warehouse_id":"W1","name":"上海仓库"},{"warehouse_id":"W2","name":"杭州仓库"}]}
```

2. POST /v1/warehouses/{warehouse_id}/shipments/query

先获取仓库，再遍历每个实际返回的 warehouse_id 调用此接口。请求 Content-Type 为 application/json，参数放在 JSON body：

```json
{"changed_since":"2026-12-01T00:00:00Z","page_cursor":null,"page_size":2}
```

响应示例，实际以接口返回的数据为准：

```json
{
  "rows":[{
    "shipment_id":"S1001",
    "warehouse_id":"W1",
    "changed_at":"2026-12-01T08:00:00Z",
    "status":"packing",
    "lines":[
      {"line_id":"L1","sku":"MOUSE-001","quantity":2},
      {"line_id":"L2","sku":"KEYBOARD-002","quantity":1}
    ]
  }],
  "pagination":{"next_cursor":"不透明字符串或null"}
}
```

分页规则：page_size 范围为 1～2。第一请求的 page_cursor 为 null，后续请求原样传递 pagination.next_cursor，不要解析或递增它；实际返回 null 表示结束当前仓库。下一页保持请求 URL、changed_since 和 page_size 不变。进入其他仓库时，分页游标重新从 null 开始。

增量规则：changed_since 筛选 changed_at >= 起点，时间是带时区的 ISO 8601 字符串。每个仓库内部有序，不同仓库之间没有全局时间顺序。本次所有仓库及所有页必须使用相同的本次起点，全部成功后才提交所有读取记录的最大 changed_at。失败不推进断点；没有记录时保留原进度。边界记录可能重读，需要按主键更新。

三、输出三张逻辑源表

- warehouses：全量普通表，字段 warehouse_id STRING、name STRING，主键 warehouse_id，独立读取仓库列表。
- shipments：增量主表，字段 shipment_id STRING、warehouse_id STRING、changed_at STRING、status STRING，主键 shipment_id。增量字段 changed_at，游标类型 TIMESTAMP，初始位置 2026-12-01T00:00:00Z。
- shipment_lines：shipments 的子表，来自原始发货单的 lines 数组。字段 shipment_id STRING、line_id STRING、sku STRING、quantity INTEGER；主键是 shipment_id + line_id。子行的 shipment_id 从主表补充，继承主表取数及增量进度。

仓库只是发货 API 的前置调用，shipments 不要声明成 warehouses 的嵌套子表。

lines 是当前发货单的完整明细集合，采用 replace 语义。明细减少时要删除旧行，lines=[] 时清空该发货单的旧明细；缺失或 null 不等于空数组，应报错。

同一份代码要同时支持平台的两种同步方式：打开“拆分子表”时分别输出主子表；关闭时把原始 lines 数组保留为主表的 JSON 字段。由平台配置决定模式，不要在代码中固定拆分结果。

四、可靠性

每次 HTTP 请求设置超时，分页设置上限并检测重复游标。401 是认证失败；503 可以有界重试，重试后仍失败则整个读取失败；409 表示分页期间数据变化，终止本次读取，下次从最后确认断点重新读取。其他非成功响应也不能作为数据或空结果处理。

只访问上述两个业务接口，不调用 /admin 下的管理接口。导入模块时不访问网络。尽量使用 Python 标准库，避免额外安装依赖。
