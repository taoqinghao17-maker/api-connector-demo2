"""Method responsibilities shared by proposal chat and the development agent.

These are generation defaults and extension guidance, not a code-style gate.
The SDK/runtime remains responsible for enforcing the actual data protocol.
"""

SDK_METHOD_RULES = (
    '增量根表默认需要稳定主键。只有用户明确接受重试产生重复记录时才能用 primary_key=[] 和 allow_replay=True。普通全量表允许无键，完整替换的子表可由主表关联键定位。',
    '同一主键可能收到乱序版本时，可在根表声明 version_field="updated_at"（已声明的带时区时间或数值字段，不是主键）。旧版本整包跳过；相同版本以后到的完整记录为准。业务版本和读取游标是两个概念。',
    '抽样调试只验证返回的样本，未覆盖完整读取。不得因为前几页通过就宣称全量同步或增量恢复成功。',
    '按父资源分别增量时，在子 Reader 的根表声明 partition_key="project_id"，输出记录必须携带相同类型的分片值。在 build_request 中调用 ctx.state.cursor("tasks", partition=stream_slice["parent"]["id"])，再将其注入请求。新分片使用配置起点，不继承整表最大游标。',
    "方法职责与扩展原则：下面区分平台必须依赖的协议约定与推荐写法。方法的返回类型、表归属、输出校验和断点确认必须符合 SDK；函数拆分、辅助类和实现细节按真实接口复杂度决定，不为代码风格拒绝合法连接器。",
    "执行顺序：SDK 为每个分片重复调用 build_request → HTTP 发送 → parse_response（消费其生成器）→ next_page_token，直到返回 None。框架负责调用顺序；业务成功判断、记录提取和真实分页规则仍由连接器实现，不是 SDK 自动猜测。",
    "build_request(ctx, stream_slice, next_page_token=None)：输入本次配置/共享资源、父记录分片和上一页令牌，返回一个 RequestSpec。默认只构造当前页的 method、url、params、headers、json/data、auth 和超时策略；可调用签名、加密或厂商辅助函数。通常不在这里输出表、跑完整分页或推进状态；认证刷新优先交给 auth。",
    "parse_response(ctx, response, stream_slice)：输入本页 HTTP 响应与父分片，负责 JSON/XML/CSV 等解码、业务成功判断、原始结构检查、响应解密、字段映射与 ctx.emit 输出；有下游依赖时 yield 字典对象。只输出表可返回 None；不要以 return dict/list 代替 emit/yield。这里只检查业务协议和转换需要的结构，不必重写 SDK 已有的逐字段类型/主键校验。",
    "next_page_token(ctx, response, stream_slice)：输入同一页响应，默认只读取并校验分页元数据，返回下一页所需的可 JSON 序列化令牌（字典、数字或字符串等），确定结束时返回 None。异常的分页元数据应报错，不能伪装成结束。一般不重复整套业务/记录校验、不 emit、不发起下一页请求，也不修改增量断点；下一页由 SDK 调用 build_request。",
    "stream_slices(ctx)：默认不必覆盖。无父 Reader 时产生一个空分片，有父 Reader 时逐条产生包含 parent 的分片。需要按日期、地区或其他范围遍历时可以覆盖并 yield 字典；保留惰性遍历、有界范围和真实父子依赖，不把业务对象传递误写成先缓存全部列表。",
    "create_auth(config)/create_client(config)：这些名称是用户自定义的资源工厂，不是 SDK 固定钩子；由 Source.resources 注册，在本次运行创建并共享，结束时清理。适合构造认证器、Session、厂商客户端和复用缓存，不承诺跨任务共享。简单 Token 直接返回内置认证器，不必为此自造 Client。",
    "AuthProvider.apply(request, ctx)：按真实认证协议修改或返回请求，可以作用于 headers、query、JSON 或 form，并可调用签名辅助函数。RefreshingTokenAuth.fetch_token(ctx) 负责获取/刷新并返回 Token(value, expires_in)，必要时用 ctx.http.send(RequestSpec(..., auth=None)) 请求认证接口；apply_token(request, token) 负责注入。基类已有缓存、提前刷新和锁，不必在每个 Reader 重写刷新循环；Refresh Token 轮换持久化尚未实现。",
    "ctx.emit(table=..., record=...)：提交一条完整表记录，SDK 处理声明校验、已选表过滤、主子拆分、候选游标收集和写入对接；不要求用户自己写目标 SQL、类型校验器或断点落盘。ctx.state.cursor(table) 是本次固定的已确认起点，读取函数自行把它注入真实请求，不在解析/分页过程中手工推进它。ctx.log 提供脱敏日志。",
    "增量游标起点：Table.start_position 声明连接器默认值，用户在创建同步表时可为每张独立增量表覆盖时间或数值起点，无需修改代码或重复声明连接参数。取值优先级是已保存断点 > 同步表自定义起点 > 连接器默认起点。build_request 始终从 ctx.state.cursor(表名) 取得有效值，再放入真实 query 或 body；不能绕过平台读取硬编码起点。主子表共用主表起点和断点，子表不单独设置。",
    "平台与接口检查的边界：HTTP 发送、网络/TLS 错误、HTTP 失败、配置范围内的重试、重复分页令牌和整体超时已有运行时处理。仅在接口有特殊成功状态要求时额外检查 status_code；JSON 格式、业务 code、output 路径等仍按真实响应检查。不要无依据要求只能 HTTP 200、出现 errCode 字段就失败或响应必须回显 pageSize；明确的业务失败应抛出脱敏异常，不吞掉错误返回空列表。",
    "统一错误：可从 connector_demo.sdk 导入 BusinessError、HttpRequestError、ReaderError；均兼容 RuntimeError。连接器在 parse_response 按真实协议判断业务失败，可 raise BusinessError(安全说明, code=业务码)，保留有用原因，不能只写笼统的业务失败。错误码和说明不能含凭据或敏感数据，不把完整响应或任意上游 msg 原样拼入异常；可将已知业务码映射为固定说明，未知码保留安全的数字/短码。SDK 的 ReaderError 补充分片/slices、request、parse 或 pagination 阶段及从1开始的分片和页码；原异常通过 original_error 保留，不要求用户自行包装每个钩子。",
    "重试策略：允许重放的请求遇到429/5xx时，运行时遵循 Retry-After 的秒数或HTTP日期；无有效提示时使用有限退避。服务端要求等待超过60秒时，本 Demo 明确失败并提示稍后重试任务，不提前重放。POST默认不重试，retryable 必须为真正的布尔值；不要把字符串 false 当开关，也不因业务失败就自动重试。认证头覆盖按大小写不敏感处理。",
    "可重复运行的时间窗口：ctx.started_at 是本次运行固定、带UTC时区的 datetime，所有 Reader、父依赖和分页共用。按真实接口时区显式转换后，可用于当天窗口或增量窗口的结束时间；增量起点仍来自 ctx.state.cursor。不要将探测时的当天日期写死在长期运行的代码中，除非用户明确要求固定历史范围；按当天过滤只是查询范围，不等于全量历史或可靠增量。SDK不自动推断接口时区或修改查询范围。",
    "辅助函数与复杂调用：简单接口优先把业务检查放 parse_response、分页检查放 next_page_token，结构清楚即可；确有复用、复杂转换、签名解密或厂商 SDK 时，可以提取 checked_payload 等函数、Reader 私有方法或共享 Client，不限制命名和数量。避免两个钩子为复用而重复执行整套无关检查；response.json() 是对同一响应字节的解析，不会重新请求网络。",
    "保留扩展空间：常规父子/多接口优先拆成 Reader 并通过 parent 传对象；真实协议需要补充详情、特殊认证或厂商 SDK 调用时，也可通过共享资源/客户端封装必要调用，按需使用 ctx.http.send。自行发送的请求要明确超时、终止和可重放条件，不能假称自动获得 RequestSpec 的全部保护，也不能绕过选表、Schema、表归属和写入确认。不要为追求形式拆出无意义的类，或覆盖 _run 等内部调度方法。",
    "生成前自检：请求条件在 build_request，业务/原始响应检查和输出在 parse_response，翻页元数据在 next_page_token，共享认证在资源；如因真实协议扩展，简要说明理由。保留必要原始结构检查，避免无依据的过度校验；简单接口无需先创建 checked_payload、通用 Client 或新的框架节点。",
)

SDK_METHOD_CONTRACT = "\n".join(SDK_METHOD_RULES)
