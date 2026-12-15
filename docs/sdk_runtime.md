# SDK 运行约定与本次优化

SDK 保留 `Source → HttpReader → Table`。用户实现请求、业务解析与实际分页规则，平台维护执行顺序、输出合同与写入确认。原有连接器可以继续使用，不必为升级增加新的钩子。

| 板块 | 负责什么 | 连接器需要实现什么 |
| --- | --- | --- |
| `Source` | 注册 Reader，校验依赖、钩子和参数；创建及清理本次共享资源 | 声明读哪些 Reader、连接参数、认证器或客户端工厂 |
| `HttpReader` | 父对象分片、逐页发送及解析、分页终止保护、阶段错误定位 | `build_request`、`parse_response`；有分页时实现 `next_page_token` |
| `Table` / `ctx.emit` | 校验表归属、选表、字段类型、主子拆分及增量候选 | 声明表和同步方式，输出完整业务记录 |
| `RequestSpec` / HTTP 运行时 | 请求编码、认证注入、超时、有限重试、跳转拒绝、响应大小限制 | method、URL、params/json/data、auth 与真实可重放性 |
| `AuthProvider` / 资源 | 在本次运行共享 Token、提前刷新和失效处理 | 使用内置认证器，或实现特殊认证协议 |
| 执行器 / Writer | 子进程运行、整体时限、目标写入与已确认断点 | 无需连接器编写目标 SQL 或直接写状态库 |

## 1. 加载时检查框架约定

注册 `Source(readers=[...])` 时检查必需方法、调用签名、同步函数要求、`max_pages` / `max_slices` 的正整数限制和缓存开关类型。允许辅助函数、可调用对象、`*args` / `**kwargs` 及生成器解析，不要求固定的函数拆分风格。

`build_request` 和 `next_page_token` 返回普通值；`parse_response` 与 `stream_slices` 可用生成器。该执行器暂不接受 `async def` 钩子。

## 2. 区分业务、HTTP 与 Reader 错误

- `BusinessError(message, code=...)`：连接器已识别的业务失败，包括 HTTP 200 中的错误。说明和代码由连接器保证可安全展示。
- `HttpRequestError`：HTTP/网络失败，携带 `method`、`path`、`status_code`（网络错误时为 None）、`attempts`、`retry_after`。不拼入查询串、认证头或响应正文。
- `ReaderError`：定位到 `reader`、`phase`、`slice_index`、`page`；`original_error` 和 Python 异常链保留原始原因。分片生成也纳入定位。依赖失败时可包含父 Reader 的错误。

三者继承 `RuntimeError`，原来的异常处理可以继续工作。调试页面目前展示错误文本与日志；对象属性供 Python 调用者使用，并未增加前端错误筛选面板。

例如真实协议返回了已知的时间限制错误，可以在 `parse_response` 中写：

```python
from connector_demo.sdk import BusinessError

payload = response.json()
if not isinstance(payload, dict):
    raise BusinessError("数据响应应为 JSON 对象")
if str(payload.get("code")) != "10000":
    code = payload.get("subCode")
    if code == "2640010":
        raise BusinessError("查询时间超过接口允许范围，请检查起止时间", code=code)
    # 不把任意响应字符串、个人信息或新取得的 Token 放到错误中。
    safe_code = str(code) if type(code) in (int, str) and str(code).isascii() and str(code).isdigit() and len(str(code)) <= 20 else None
    raise BusinessError("查询失败，请根据接口文档检查业务状态", code=safe_code)
```

业务成功值和错误映射由接口决定，SDK 不会猜测所有接口都使用 `code=0` 或 `10000`。已有 `raise RuntimeError(...)` 写法依然合法。

## 3. 遵守限流与可重放约定

允许重放的请求在 429 / 5xx 后读取 `Retry-After`，支持秒数和 HTTP 日期。没有有效提示时使用有限指数退避。重试仍受 `max_retries` 和执行器整体时限限制。

服务端要求等待超过 60 秒时，该 Demo 直接提示稍后重试任务，不把等待截短后提前再次请求。`max_retries=0` 不做网络/限流重试；允许重放请求的 401 凭据恢复仍独立限制为一次。

POST 默认不重试。确认是可安全重放的查询时，可声明 `RequestSpec(method="POST", ..., retryable=True)`。`retryable="false"` 等错误类型会在发请求前失败。SDK 不替用户判断一个 POST 是否有业务副作用。

认证头按大小写不敏感覆盖，例如原请求的 `authorization` 会被认证器的 `Authorization` 正确替换；同时不会改写原始 RequestSpec。手工传入同名不同大小写的重复头会报错。

## 4. 输出前校验游标，输出成功后收集候选

增量表支持自定义游标起点。连接器用 `Table(start_position=...)` 声明默认值；使用者在“创建同步表 → 添加增量表 → 数据同步逻辑 → 游标起点”输入覆盖值。时间起点使用带时区的 ISO 时间，例如 `2026-06-01T00:00:00+08:00`；数值起点可以是 `0`、`1000` 等有限数值。

优先级为 **已保存断点 > 同步表自定义起点 > 连接器默认值**。创建起点用于没有断点的读取，不会在每次同步时强制覆盖进度。主子表的子表继承主表起点，不单独填写。每个独立同步表实例保存各自配置。

读取类始终用 `ctx.state.cursor("表名")` 获取本次有效起点，再按接口实际要求放进 `RequestSpec.params` 或 `json`。填写起点不会自动为任意接口添加过滤参数，也不保证接口的边界是包含还是排除该值，边界行为由真实 API 决定。

SDK 先检查记录中的游标是否符合已声明的 TIMESTAMP / NUMERIC 约定，再向输出链路提交记录。Schema 或输出失败时，不收集该条记录的游标。

依然是本 Reader 所有分页、所有分片成功后提交候选，Writer 确认写入后持久化。分页错误、业务失败或依赖失败不能推进该 Reader 的正式断点。其他已经独立完成的 Reader 可有自己的已确认进度；该行为不是跨 API 的全局事务。

运行结束后，保留的 `ctx` 不得再通过 `emit` 或 `ctx.http.send` 输出/请求，避免脱离任务生命周期的后台行为。这是 SDK 生命周期检查，不是 Python 沙箱。

## 5. 固定本次时间，避免探测日期成为永久常量

`ctx.started_at` 为带 UTC 时区的 `datetime`。本次任务的 Reader、父依赖和分页共用同一值；下次执行重新生成。以下是已确认接口使用北京时间、且只查当天数据时的请求片段：

```python
from datetime import timedelta, timezone

def build_request(self, ctx, stream_slice, next_page_token=None):
    end = ctx.started_at.astimezone(timezone(timedelta(hours=8)))
    return RequestSpec(
        method="POST",
        url=BASE_URL + "/query",
        json={
            "searchStartTime": end.strftime("%Y-%m-%d 00:00:00"),
            "searchEndTime": end.strftime("%Y-%m-%d %H:%M:%S"),
            "page": next_page_token or 1,
        },
        auth=ctx.resources["auth"],
    )
```

增量起点继续使用 `ctx.state.cursor("表名")`，不能用“今天零点”替换已确认断点。当天窗口并不代表完整历史快照，是否适合全量替换仍由用户的数据范围决定。接口时区及时间范围限制必须由文档或验证确认。

## 验证与边界

`tests/test_sdk_hardening.py` 覆盖定义预检、错误定位、无效游标的输出拦截、候选提交、上下文生命周期、固定运行时间、Retry-After、POST 不重放、认证头覆盖和刷新参数校验。原有父子、增量、SQLite 事务及恢复测试继续保留。

此次没有加入并发 Reader 调度、异步任务标准轮询器、跨任务 Token 共享、租户容器沙箱或通用分页猜测器，也未自动改写或发布用户的历史连接器。
