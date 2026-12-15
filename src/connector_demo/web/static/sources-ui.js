"use strict";

function sourceWorkspaceHeader() {
  return `<div class="source-workspace-tabs"><span class="source-workspace-tab">数据源管理</span><span class="badge">Demo2 · HttpReader</span><span class="spacer"></span>${button("", "close-sources", "ghost icon-only", 'aria-label="关闭数据源管理" title="返回数据准备"', "close")}</div>`;
}

function sourcePagination(total, page, pageSize) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  return `<div class="source-pagination"><label><select id="source-page-size" class="select" aria-label="每页数据连接数量"><option value="20" ${pageSize === 20 ? "selected" : ""}>20 条/页</option><option value="50" ${pageSize === 50 ? "selected" : ""}>50 条/页</option></select></label><span>共 ${total} 条</span><span class="spacer"></span>${button("‹", "source-page-previous", "pagination-arrow", page === 1 ? "disabled" : "")}<span class="source-current-page">${page}</span><span>/ ${pages}</span>${button("›", "source-page-next", "pagination-arrow", page === pages ? "disabled" : "")}</div>`;
}

function sourcesPage() {
  if (ui.sourceCreateStep) { sourceCreationPage(); return; }
  const sources = ui.catalog.sources.filter(source => {
    const matchesSearch = `${source.name} ${source.description}`.toLowerCase().includes(ui.search.toLowerCase());
    const matchesSchema = !ui.sourceSchemaFilter || (ui.sourceSchemaFilter === "parsed" ? Boolean(source.published) : !source.published);
    return matchesSearch && matchesSchema;
  });
  const pageSize = ui.sourcePageSize || 20;
  const page = Math.min(ui.sourceListPage || 1, Math.max(1, Math.ceil(sources.length / pageSize)));
  ui.sourceListPage = page;
  const visible = sources.slice((page - 1) * pageSize, page * pageSize);
  main.innerHTML = `<section class="source-workspace">${sourceWorkspaceHeader()}<div class="source-list-content"><div class="source-filter-bar"><div class="search-input">${icon("search")}<input id="source-search" class="input" aria-label="搜索数据源" placeholder="搜索数据连接名称" value="${escapeHTML(ui.search)}"></div><div class="source-filter-control"><span>数据源类型</span><span class="source-fixed-type">Python API 连接器</span></div><label class="source-filter-control"><span>发布状态</span><select id="source-schema-filter" aria-label="连接器发布状态"><option value="">全部</option><option value="parsed" ${ui.sourceSchemaFilter === "parsed" ? "selected" : ""}>已发布</option><option value="pending" ${ui.sourceSchemaFilter === "pending" ? "selected" : ""}>草稿</option></select></label><span class="spacer"></span>${button("新建数据连接", "new-source", "primary")}</div>
    <div class="source-list-table"><table class="data-table"><thead><tr><th>数据连接名称</th><th>数据源类型</th><th>创建人</th><th>最近编辑</th><th>发布状态</th><th>操作</th></tr></thead><tbody>${visible.map(source => `<tr><td>${button(source.name, "open-source", "source-name-link text", `data-id="${source.id}" title="${escapeHTML(source.description || source.name)}"`)}</td><td><span class="source-type-cell">${icon("code")}Python API 连接器</span></td><td>本地用户</td><td>${dateTime(source.updated_at)}</td><td><span class="schema-parse-status ${source.published ? "parsed" : ""}">${source.published ? `已发布 · ${source.table_count} 张表` : "草稿"}</span></td><td><div class="source-row-actions">${button("", "new-table", "ghost icon-only", `data-id="${source.id}" aria-label="使用 ${escapeHTML(source.name)} 创建同步表" title="创建同步表" ${!source.published || !source.table_count ? "disabled" : ""}`, "link")}${button("", "open-source", "ghost icon-only", `data-id="${source.id}" aria-label="编辑 ${escapeHTML(source.name)}" title="编辑"`, "edit")}${button("", "delete-source", "ghost icon-only", `data-id="${source.id}" aria-label="删除 ${escapeHTML(source.name)}" title="删除"`, "delete")}</div></td></tr>`).join("")}</tbody></table>${!sources.length ? empty("暂无数据连接", "创建一个 Python API 连接器，定义 API 读取逻辑。") : ""}</div>${sourcePagination(sources.length, page, pageSize)}</div></section>`;
};

function newSourceDialog() {
  ui.sourceCreateStep = 1;
  ui.sourceCreationDraft = { name: "", description: "", template: "blank" };
  sourceCreationPage();
};

function sourceCreationPage() {
  const second = ui.sourceCreateStep === 2;
  const draft = ui.sourceCreationDraft || { name: "", description: "", template: "blank" };
  main.innerHTML = `<section class="source-workspace">${sourceWorkspaceHeader()}<div class="source-creation-title">${button("", "source-create-back", "icon-only", 'aria-label="返回" title="返回"', "arrow-left")}<span class="source-action-divider"></span><strong>新建数据连接</strong></div><div class="source-creation-steps"><span class="source-creation-step ${!second ? "active" : "done"}"><i>1</i>选择数据源类型</span><span class="source-step-line"></span><span class="source-creation-step ${second ? "active" : ""}"><i>2</i>信息配置</span></div><div class="source-creation-content">${second ? `<div class="source-config-type">${icon("code")}<span>Python API 连接器</span>${button("重新选择", "source-create-back", "text")}</div><div class="source-creation-form"><div class="source-form-row"><label class="required" for="new-source-name">数据连接名称</label><input id="new-source-name" class="input" aria-label="新数据源名称" placeholder="请输入数据连接名称" maxlength="120" value="${escapeHTML(draft.name)}"></div><div class="source-form-row"><label for="new-source-description">描述</label><input id="new-source-description" class="input" aria-label="新数据源描述" placeholder="可选" maxlength="2000" value="${escapeHTML(draft.description)}"></div><div class="source-form-row source-template-row"><label for="new-source-template">初始代码</label><div><select id="new-source-template" class="select" aria-label="连接器模板"><option value="blank" ${draft.template === "blank" ? "selected" : ""}>从空白开始（SDK 骨架）</option><option value="example" ${draft.template === "example" ? "selected" : ""}>项目 API 示例（含演示取数逻辑）</option></select><p id="source-template-help" class="source-template-help">${sourceTemplateHelp(draft.template)}</p></div></div><p class="source-form-help">创建后编写自己的 API 请求、分页和数据输出代码，调试并发布后，再创建同步表执行更新。</p></div>` : `<div class="source-kind-list"><button class="source-kind-card" data-action="source-python-kind"><span class="source-kind-icon">${icon("code")}</span><span>Python API 连接器</span></button></div>`}</div>${second ? `<div class="source-creation-footer">${button("取消", "source-create-cancel")}${button("创建并编辑", "create-source", "primary")}</div>` : ""}</section>`;
  if (second) {
    document.getElementById("new-source-template").insertAdjacentHTML("beforeend", `<option value="orders" ${draft.template === "orders" ? "selected" : ""}>订单主子表 API 示例</option>`);
    document.getElementById("new-source-name").focus();
  }
}

function sourceTemplateHelp(template) {
  if (template === "orders") return "通过 POST JSON 请求获取分页订单，可拆出商品、支付明细，也可将数组保留为 JSON 字段。";
  return template === "example" ? "载入完整的项目与任务读取示例，可使用本地演示 API 直接运行。" : "只保留 SDK 入口和待实现的方法，不包含示例 API 的取数代码。";
}

const SDK_GUIDE_CODE = `from urllib.parse import quote
from connector_demo.sdk import Source, Table, HttpReader, RequestSpec, BearerTokenAuth

BASE_URL = "http://127.0.0.1:8766"


def create_auth(config):
    return BearerTokenAuth(config["api_token"])


class ProjectsReader(HttpReader):
    name = "projects_api"
    use_cache = True
    tables = [Table(name="projects", schema={"id": "STRING", "name": "STRING", "updated_at": "STRING"},
                    primary_key=["id"], sync_mode="full_refresh")]

    def build_request(self, ctx, stream_slice, next_page_token=None):
        return RequestSpec(method="GET", url=ctx.config.get("_base_url", ctx.config.get("base_url", BASE_URL)) + "/projects",
                           params={"page": 1, "per_page": 2, **(next_page_token or {})},
                           auth=ctx.resources["auth"])

    def parse_response(self, ctx, response, stream_slice):
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise RuntimeError("项目接口响应缺少 data 数组")
        for project in payload["data"]:
            ctx.emit(table="projects", record={key: project[key] for key in ("id", "name", "updated_at")})
            yield project  # 父业务对象逐条交给下游；不等全部项目读完。

    def next_page_token(self, ctx, response, stream_slice):
        page = response.json().get("next_page")
        if page is not None and (type(page) is not int or page < 1):
            raise RuntimeError("项目接口 next_page 无效")
        return {"page": page} if page is not None else None


class TasksReader(HttpReader):
    name = "tasks_api"
    tables = [Table(name="tasks", schema={"id": "STRING", "project_id": "STRING", "title": "STRING",
                                         "status": "STRING", "updated_at": "STRING"},
                    primary_key=["id"], sync_mode="incremental", cursor_field="updated_at",
                    partition_key="project_id", version_field="updated_at",
                    start_position="2026-01-01T00:00:00Z")]

    def build_request(self, ctx, stream_slice, next_page_token=None):
        project_id = quote(stream_slice["parent"]["id"], safe="")
        params = {"page": 1, "per_page": 2, **(next_page_token or {})}
        since = ctx.state.cursor("tasks", partition=stream_slice["parent"]["id"])
        if since is not None:
            params["updated_since"] = since
        return RequestSpec(method="GET", url=ctx.config.get("_base_url", ctx.config.get("base_url", BASE_URL)) + f"/projects/{project_id}/tasks",
                           params=params, auth=ctx.resources["auth"])

    def parse_response(self, ctx, response, stream_slice):
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise RuntimeError("任务接口响应缺少 data 数组")
        for task in payload["data"]:
            ctx.emit(table="tasks", record={key: task[key] for key in
                     ("id", "project_id", "title", "status", "updated_at")})

    def next_page_token(self, ctx, response, stream_slice):
        page = response.json().get("next_page")
        if page is not None and (type(page) is not int or page < 1):
            raise RuntimeError("任务接口 next_page 无效")
        return {"page": page} if page is not None else None


projects_reader = ProjectsReader()
tasks_reader = TasksReader(parent=projects_reader)  # 在这里绑定父 Reader。
source = Source(name="项目管理 API · HttpReader", parameters={
    "api_token": {"label": "认证 Token", "type": "secret", "required": True}},
    resources={"auth": create_auth}, readers=[projects_reader, tasks_reader])
`;

const SDK_METHOD_RULES = [
  "增量根表默认需要稳定主键。只有用户明确接受重试产生重复记录时才能用 primary_key=[] 和 allow_replay=True。普通全量表允许无键，完整替换的子表可由主表关联键定位。",
  "同一主键可能收到乱序版本时，可在根表声明 version_field=\"updated_at\"（已声明的带时区时间或数值字段，不是主键）。旧版本整包跳过；相同版本以后到的完整记录为准。业务版本和读取游标是两个概念。",
  "抽样调试只验证返回的样本，未覆盖完整读取。不得因为前几页通过就宣称全量同步或增量恢复成功。",
  "按父资源分别增量时，在子 Reader 的根表声明 partition_key=\"project_id\"，输出记录必须携带相同类型的分片值。在 build_request 中调用 ctx.state.cursor(\"tasks\", partition=stream_slice[\"parent\"][\"id\"])，再将其注入请求。新分片使用配置起点，不继承整表最大游标。",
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
  "生成前自检：请求条件在 build_request，业务/原始响应检查和输出在 parse_response，翻页元数据在 next_page_token，共享认证在资源；如因真实协议扩展，简要说明理由。保留必要原始结构检查，避免无依据的过度校验；简单接口无需先创建 checked_payload、通用 Client 或新的框架节点。"
];

const SDK_GUIDE_RULES = [
  ...SDK_METHOD_RULES,
  "本项目是自定义连接器 Demo2，自有 connector_demo.sdk，采用 HttpReader 类式接口，不是 Fivetran 或 Airbyte 官方 SDK。",
  "导入 Source、Table、HttpReader、RequestSpec，以及实际需要的认证器。模块导出 source = Source(name=..., parameters={...}, resources={...}, readers=[reader实例,...])。Source 不重复声明 tables，不使用旧 update、Operations 或 Table(read=...)。",
  "每个 HttpReader 负责一个逻辑 API。Table 仅在 Reader.tables 中声明一次：Table(name=..., schema={字段:类型}, primary_key=[...], sync_mode=\"full_refresh\"或\"incremental\")。字段支持 STRING/INTEGER/DOUBLE/BOOLEAN/JSON；DATETIME 是带时区字符串的别名。也支持基本 JSON Schema。输出主键须稳定非空，普通全量表允许无键，无键增量需用户接受重复后显式设置 allow_replay=True。不要用数组下标伪造主键。",
  "实现 build_request(self, ctx, stream_slice, next_page_token=None) -> RequestSpec；实现 parse_response(self, ctx, response, stream_slice)；有分页时实现 next_page_token(self, ctx, response, stream_slice)，无下一页严格返回 None。框架负责父分片、HTTP 发送、按钩子执行解析/分页、有限重试与超时；业务解析和下一页规则由用户实现。常规读取优先使用这些钩子，特殊协议可通过共享资源扩展，不覆盖 _run 等内部调度方法。",
  "RequestSpec 支持 method、url（或 path 配合 Reader.url_base）、params、headers、json、data、auth、timeout、max_retries。GET 查询放 params；POST JSON 放 json，表单放 data；json 和 data 不能同时使用。response 提供 json()、text、content、status_code、headers。默认60秒，可通过 RequestSpec(timeout=...) 覆盖（最多300秒），最多2次重试；只有 GET/HEAD/OPTIONS 默认重试，查询型 POST 可明确 retryable=True；有业务副作用的请求不可擅自重放。默认拒绝跳转，避免转发凭据。响应上限16 MiB。",
  "ctx.emit(table=\"items\", record={...}) 输出到已声明的目标表，SDK 校验类型并对接写入；未选中的同 Reader 表自动忽略。Reader 不得输出其他 Reader 的表。yield object 逐条提供下游业务对象（字典，可含嵌套JSON）；只输出表可不 yield，只提供依赖对象可 tables=[]，也可同时 emit 与 yield。不要 return dict/string/coroutine；不要混用旧 ctx.checkpoint()。",
  "父子依赖通过实例绑定：parents=ProjectsReader(); children=TasksReader(parent=parents); Source.readers 同时注册这两个实例。子 build_request/parse_response 用 stream_slice[\"parent\"] 访问父业务对象。默认基类逐条读取 parent.read_only_records，子分片完成所有分页再继续下一个父记录。无 InputPort、OutputPort、publish、fan_out，也不需要 parent_table。依赖读取屏蔽父表落库和断点，默认完整枚举父资源。yield 不会自动收集全部数据。父请求缓存默认关闭；可在只读父类声明 use_cache=True 启用本次运行受容量限制的 GET/HEAD 缓存；不是跨任务缓存。",
  "增量 Table 声明 cursor_field=\"updated_at\", start_position=真实起点；cursor_type 可为 TIMESTAMP/NUMERIC，默认按字段类型推断。TIMESTAMP 字段为带时区ISO字符串，NUMERIC为有限数值。未给起点时 SDK 默认1970-01-01T00:00:00Z或0，但真实用户需求应确认起点。ctx.state.cursor(\"表名\") 返回本次固定的已确认断点或初始位置，用户自己按真实协议注入 query/body。ctx.emit 自动收集不后退的候选最大游标，同 Reader 的所有父分片和分页成功后才提交候选；Writer确认写入后持久化。支持一 Reader 多张独立增量表的分别游标，不手动更新断点。分页令牌不等于跨次断点；不能用增量响应替换全量表。",
  "全量表遍历完整快照，全部成功后替换；合法空快照清空旧表，失败保留旧快照。增量有键 upsert、允许重放时显式设置 allow_replay=True 才能无键追加；失败可能重放，禁止吞异常并伪装成功。首次无数据仍应正常结束。快照和断点不是分布式事务，迟到/删除仍需按真实协议设计。",
  "resources={\"auth\": create_auth}，create_auth(config) 创建一次，Reader 通过 ctx.resources[\"auth\"] 共享。内置 BearerTokenAuth(token)、HeaderTokenAuth(token,header=\"Authorization\",prefix=\"AppCode \")、BasicAuth(username,password)、ApiKeyAuth(name,value,location=\"header/query/json/form\")。在 RequestSpec.auth 声明即可。自定义 AuthProvider.apply(request,ctx) 可以返回修改后的请求；RequestSpec.with_headers/with_params/with_json_fields 可使用。",
  "刷新认证用 RefreshingTokenAuth 的 fetch_token(ctx)->Token(value,expires_in)、apply_token(request,token)，基类缓存、提前刷新并加锁；ctx.http.send(RequestSpec(...,auth=None)) 可用于取Token。OAuth2RefreshTokenAuth(token_url,client_id=...,client_secret=...,refresh_token=...) 内置 refresh_token 流程。不支持 Refresh Token 轮换持久化，应明确限制。401只对允许重放的请求最多刷新一次。共享范围是本次运行，不是跨进程租户全局共享。",
  "嵌套主子表在同一个 Reader.tables 中声明：主表正常声明；子表 Table(name=\"order_items\",schema=...,primary_key=...,parent=\"orders\",array_path=[\"items\"],parent_key={\"order_id\":\"id\"},collection_mode=\"replace\")。子表省略同步方式和游标并继承主表。parse_response 只需 ctx.emit(table=\"orders\",record=完整含数组的父记录)，SDK自动适配拆分开关；ctx.emit_nested 是相同用途的兼容别名。拆分时形成原子完整子集合替换，不拆分时数组保留JSON；[]清空旧明细，缺失/null报错。只支持一层，父键覆盖主表主键，父游标必须覆盖子变化。父子API依赖与主子表结构不同。",
  "ctx.config 是参数，ctx.resources 是共享资源，ctx.log 是日志。固定 BASE_URL 和路径一般写入代码，使用者通常只填 Token；_base_url 仅是内置演示 API 随机端口的内部注入。无模块级网络请求。参数类型仅 string/secret/integer/boolean，真实协议需要时才增加额外参数，不假定 OAuth client_id 等。",
  "字段必须符合声明，未知输出字段、错误类型、缺失主键、NaN/无限值会失败；缺失非键列写 NULL。HTTP/业务失败必须抛异常，不输出敏感响应、Token、完整认证头，不直接读写目标库或断点。厂商 Python SDK 和第三方库可以在依赖页上传匹配本机的 whl/tar.gz 及依赖，离线安装后 import；依赖声明页的环境准备仍仅为前端示意。",
  "加密签名通常在 build_request 或 AuthProvider，响应解密/XML/CSV 在 parse_response。异步提交/轮询标准接口和并发调度还没有实现，不可声称自动支持；如用户需要，说明需按真实协议设计扩展，而不要回到旧 update/任意全流程函数。"
];

function sdkGuideConfiguration() {
  return { api_token: "demo-token" };
}

function sdkGuideInstructions() {
  return "请根据以下规范和我随后提供的 API 文档编写连接器。不要假设认证、分页或增量协议，缺少的信息请列出。\n\n"
    + SDK_GUIDE_RULES.map((rule, index) => (index + 1) + ". " + rule).join("\n")
    + "\n\n以下参考示例使用内置项目 API：\n\n" + SDK_GUIDE_CODE
    + "\n示例连接参数：\n" + pretty(sdkGuideConfiguration());
}

function sdkGuideCodeBlock(code, label, actionName) {
  return '<div class="sdk-guide-code-block"><div class="sdk-guide-code-heading"><strong>'
    + escapeHTML(label) + "</strong>" + button("复制", actionName, "small", "", "copy")
    + '</div><pre tabindex="0"><code>' + escapeHTML(code) + "</code></pre></div>";
}

function sdkGuideContent(tab) {
  if (tab === "methods") return '<section class="sdk-guide-section"><h3>方法职责与扩展</h3><p>协议约定由 SDK 校验；下面的组织方式是默认建议，辅助函数、共享客户端和真实协议需要的扩展仍然可以使用。</p>' + SDK_METHOD_RULES.map(rule => '<p>' + escapeHTML(rule) + '</p>').join('') + '</section>';
  if (tab === "state") return '<section class="sdk-guide-section"><h3>全量与增量</h3><p>按父项目分别维护游标时，声明 <code>partition_key="project_id"</code>，使用 <code>ctx.state.cursor("tasks", partition=project_id)</code>；新项目从配置起点开始。可另设 <code>version_field</code>，保护订单和明细不被旧版本覆盖。</p><p>Table(sync_mode="full_refresh") 读取完整快照，成功后替换；失败保留旧表。增量表声明 sync_mode="incremental"、cursor_field 和 start_position。</p><p>build_request 用 ctx.state.cursor("表名") 将固定起点放入 query 或 JSON Body；ctx.emit 自动收集候选最大游标。所有父分片和分页成功、Writer 确认写入后才保存。一个 Reader 可有多张增量表，分别维护游标。</p><p>分页令牌只定位下一页；断点跨次同步。依赖读取不写父表、不推进父状态。完整子集合替换与主表一起提交。</p></section>';
  if (tab === "runtime") return '<section class="sdk-guide-section"><h3>开发与运行</h3><ol><li>在一个文件中定义 Reader、Table 和 source。</li><li>build_request 返回 RequestSpec，parse_response 用 ctx.emit 输出表、yield 提供下游对象。</li><li>用 TasksReader(parent=projects_reader) 绑定父子关系，Source 注册所有实例。</li><li>点击调试，在参数弹窗填写 Token；真实执行 API 并预览，不落目标库、不推进正式断点。</li><li>调试成功后发布，再创建同步表运行更新。</li></ol><p>本项目独立运行于 8788 端口，不读取原 Demo 的连接器、同步表或断点。依赖页继续复用前端声明示意与已有离线安装功能。</p></section>';
  if (tab === "contract") return '<section class="sdk-guide-section"><h3>SDK 编写约定</h3>' + SDK_GUIDE_RULES.map(rule => '<p>' + escapeHTML(rule) + '</p>').join('') + '</section>';
  return '<section class="sdk-guide-section"><div class="sdk-guide-intro"><span class="sdk-guide-kicker">Source · HttpReader · Table</span><h3>固定 HTTP 框架，支持多表和父子依赖</h3><p>每个 Reader 对应一个逻辑 API，Table 只声明一次。ctx.emit 输出表记录，yield 逐条提供下游输入。SDK 负责分页、重试、共享认证和写入对接。</p></div>' + sdkGuideCodeBlock(SDK_GUIDE_CODE, "项目全量表 + 任务增量表", "copy-sdk-code") + '</section>';
}

function sdkGuideDialog(tab = "start") {
  const sections = [["start", "快速上手"], ["methods", "方法职责与扩展"], ["contract", "接口与字段"], ["state", "分页与断点"], ["runtime", "运行与排错"]];
  if (!sections.some(([value]) => value === tab)) tab = "start";
  const switching = ui.modal?.type === "sdk-guide";
  const previous = switching ? ui.modal.previous : document.activeElement;
  const dependencyHint = tab === "runtime" ? notice("Python 依赖页上方为声明与版本管理的前端示意。以下离线上传安装说明对应页底的“进入现有本地安装”，该入口会实际安装依赖。") : "";
  dialog("SDK 编写指南", `<div class="sdk-guide-tabs">${tabs(sections, tab, "sdk-guide-tab")}</div><div class="sdk-guide-content" role="tabpanel" aria-label="${sections.find(([value]) => value === tab)[1]}">${dependencyHint}${sdkGuideContent(tab)}</div>`, `<span class="footer-left">指南只提供说明与复制，不会修改当前连接器。</span>${button("复制给 AI 的开发规范", "copy-sdk-instructions", "", "", "copy")}${button("关闭", "close-modal", "primary")}`, true);
  const guide = modalRoot.querySelector(".dialog");
  guide.classList.add("sdk-guide-dialog");
  ui.modal.type = "sdk-guide";
  ui.modal.previous = previous;
  if (switching) guide.querySelector(`[data-action="sdk-guide-tab"][data-value="${tab}"]`).focus();
}

async function copySDKGuideText(text, message) {
  if (!navigator.clipboard?.writeText) throw new Error("当前浏览器无法自动复制，请手动选择示例内容复制。");
  await navigator.clipboard.writeText(text);
  toast(message);
}

function sourceCanPublish(source = ui.source) {
  return !ui.dirty && !source.busy && !source.active_run && !ui.sourceDebugging && !ui.dependencyInstalling
    && source.debug?.status === "succeeded" && source.debug.revision === source.revision
    && source.published?.revision !== source.revision;
}

function sourcePublishedTables(source) {
  return source.published?.tables || (source.published ? source.tables || [] : []);
}

function sourcePublicationStatus(source) {
  if (!source.published) return "草稿";
  return source.published.revision === source.revision && !ui.dirty ? "已发布" : "有未发布修改";
}

function refreshDebugPanel() {
  const panel = main.querySelector(".source-debug-panel");
  if (!panel) return;
  const scroll = panel.parentElement.closest(".source-detail-body");
  const top = scroll?.scrollTop;
  panel.outerHTML = sourceDebugResults();
  if (scroll) scroll.scrollTop = top;
}

function sourceDebugResults() {
  const source = ui.source;
  const result = source.debug;
  if (ui.sourceDebugging === source.id) return `<section class="source-debug-panel source-debug-running" role="status"><span class="spinner"></span><div><strong>${ui.sourceDebugPreparing ? "正在准备调试" : "正在调试"}</strong><p>${ui.sourceDebugPreparing ? "正在读取连接器需要的参数…" : "实际调用 API 并验证输出，完整调试最多 5 分钟，等待运行日志与结果…"}</p></div></section>`;
  if (!result) return "";
  const tables = result.tables || [];
  const schema = tables.find(table => table.table === ui.debugTable) || tables[0];
  const selectedTab = ui.debugResultTab || "data";
  const stale = ui.dirty || result.revision !== source.revision;
  const sampled = result.status === "succeeded" && result.sampled === true;
  const verified = tables.filter(table => table.records_read > 0).length;
  let content;
  if (selectedTab === "logs") content = `<pre class="run-log ${result.status === "failed" ? "error" : ""}" tabindex="0">${escapeHTML(result.log || "本次调试没有额外日志。")}</pre>`;
  else if (!schema) content = '<p class="dependency-empty">本次调试尚未获得表数据，请查看错误和运行日志。</p>';
  else if (selectedTab === "schema") content = schemaGrid(schema);
  else {
    const columns = Object.keys(schema.columns || {});
    const records = schema.records || [];
    content = `${dataGrid(columns, records.map(record => columns.map(name => record[name])), "此表本次没有返回记录。")}<p class="source-debug-preview-hint">读取 ${Number(schema.records_read || 0)} 条，预览 ${records.length} 条。${result.truncated ? "预览达到条数或体积上限，已省略部分记录。" : ""}</p>`;
  }
  return `<section class="source-debug-panel"><div class="source-debug-heading"><strong>调试结果</strong><span class="status ${result.status === "succeeded" ? "success" : "failed"}">${result.status === "succeeded" ? (sampled ? "抽样通过" : "成功") : "失败"}</span>${stale ? '<span class="source-debug-stale">草稿已变化，请重新调试</span>' : ""}<span class="spacer"></span><span class="muted">${Number(result.records_read || 0)} 条 · ${Number(result.duration_seconds || 0).toFixed(2)} 秒</span>${button(ui.debugCollapsed ? "展开" : "收起", "toggle-debug-results", "text")}</div>${!ui.debugCollapsed ? `${result.error ? notice(result.error, "error") : ""}${sampled ? notice(`抽样验证：${tables.length} 张表中有 ${verified} 张返回记录。仅验证了本次样本，未跑完整个同步。`) : ""}<div class="source-debug-toolbar">${tabs([["data", "表数据"], ["schema", "字段结构"], ["logs", "运行日志"]], selectedTab, "debug-result-tab")}<span class="spacer"></span>${tables.length ? `<label>来源表 <select class="select" id="debug-table" aria-label="调试来源表">${tables.map(table => `<option value="${escapeHTML(table.table)}" ${table === schema ? "selected" : ""}>${escapeHTML(table.table)}</option>`).join("")}</select></label>${schema ? `<span class="badge">${schema.sync_type === "full_refresh" ? "全量" : "增量"}</span>` : ""}` : ""}</div><div class="source-debug-content">${content}</div><p class="source-debug-footnote">调试会真实调用 API；平台不写目标库或同步断点，代码提交异步任务等操作仍可能产生源端副作用。</p>` : ""}</section>`;
}

function sourceDevelopmentPanel() {
  const source = ui.source;
  const busy = source.active_run || source.busy || ui.sourceDebugging === source.id;
  return `<div class="source-development"><div class="source-code-actions"><span class="muted small-text">HttpReader 连接器 · Demo2</span><span class="spacer"></span>${button("数灵 AI", "ai-open", "source-ai-entry", "", "agent")}${button("连接参数", "ai-edit-parameters", "", busy ? "disabled" : "", "edit")}${button("SDK 编写指南", "sdk-guide", "", "", "info")}${button(ui.sourceDebugging === source.id ? "调试中…" : "调试", "debug-source", "", busy ? "disabled" : "", "play")}</div>${editor(ui.draft.code)}${sourceDebugResults()}</div>`;
}

function sourceParameterType(definition) {
  return { string: "文本", secret: "密钥", integer: "整数", boolean: "布尔值" }[definition.type || "string"] || definition.type;
}

function sourceParameterInformation() {
  const source = ui.source;
  const intro = `<div class="source-parameter-title"><strong>连接参数</strong><span class="spacer"></span>${button("修改连接参数", "ai-edit-parameters", "small")}</div><p class="source-parameter-description">在数据源中统一维护连接参数；密钥默认隐藏。调试并发布后，关联同步表直接使用此数据源的参数，无需重复填写。</p>`;
  if (ui.draft.code !== source.code) return intro + '<p class="muted">代码有未保存的更改，保存草稿后将更新参数说明。</p>';
  let metadata = ui.parameterMetadata;
  if (metadata?.sourceId !== source.id || metadata.revision !== source.revision) {
    if (source.busy || source.active_run || ui.dependencyInstalling === source.id) return intro + '<p class="muted">当前任务结束后可重新读取参数说明。</p>' + button("重新读取", "reload-source-parameters", "small");
    metadata = { sourceId: source.id, revision: source.revision, loading: true };
    ui.parameterMetadata = metadata;
    metadata.promise = (async () => {
      try {
        const result = await api(`/api/sources/${encodeURIComponent(source.id)}/parameters`);
        Object.assign(metadata, { parameters: result.parameters, configuration: result.configuration, revision: result.revision });
      } catch (error) { metadata.error = error.message; }
      finally {
        metadata.loading = false;
        if (ui.route === "sources" && ui.source?.id === source.id && ui.sourceTab === "configuration") render();
      }
    })();
  }
  if (metadata.loading) return intro + '<p class="muted" role="status">正在读取参数声明…</p>';
  if (metadata.error) return intro + notice(metadata.error, "error") + button("重新读取", "reload-source-parameters", "small");
  const entries = Object.entries(metadata.parameters || {});
  if (!entries.length) return intro + '<p class="source-parameter-empty">此连接器无需填写连接参数。</p>';
  return intro + '<div class="table-wrap"><table class="data-table source-parameter-table"><thead><tr><th>参数</th><th>类型</th><th>是否必填</th><th>连接参数状态</th><th>说明</th></tr></thead><tbody>'
    + entries.map(([name, definition]) => `<tr><td><strong>${escapeHTML(definition.label || name)}</strong>${definition.label && definition.label !== name ? `<code>${escapeHTML(name)}</code>` : ""}</td><td>${escapeHTML(sourceParameterType(definition))}</td><td>${definition.required ? '<span class="source-parameter-required">必填</span>' : "选填"}</td><td>${(metadata.configuration || source.configuration || {})[name] != null && (metadata.configuration || source.configuration || {})[name] !== "" ? '<span class="parameter-configured">已填写</span>' : '<span class="muted">未填写</span>'}</td><td>${escapeHTML(definition.description || "—")}</td></tr>`).join("")
    + '</tbody></table></div>';
}

function sourceDebugParametersDialog(metadata) {
  const entries = Object.entries(metadata.parameters || {});
  const configuration = metadata.configuration || {};
  const fields = entries.map(([name, definition], index) => {
    const id = `debug-parameter-${index}`;
    const kind = definition.type || "string";
    const value = Object.hasOwn(configuration, name) ? configuration[name] : definition.default;
    const label = definition.label || name;
    const required = definition.required ? "required" : "";
    let control;
    if (kind === "boolean") control = `<select id="${id}" class="select" aria-label="${escapeHTML(label)}" ${required}><option value="" ${value == null ? "selected" : ""}>请选择</option><option value="true" ${value === true ? "selected" : ""}>是（true）</option><option value="false" ${value === false ? "selected" : ""}>否（false）</option></select>`;
    else control = `<input id="${id}" class="input" type="${kind === "secret" ? "password" : kind === "integer" ? "number" : "text"}" ${kind === "integer" ? 'step="1"' : ""} aria-label="${escapeHTML(label)}" value="${escapeHTML(value ?? "")}" placeholder="请输入${escapeHTML(label)}" autocomplete="${kind === "secret" ? "new-password" : "off"}" ${required}>`;
    return `<div class="field"><label for="${id}" class="${required}">${escapeHTML(label)}<span class="source-parameter-kind">${escapeHTML(sourceParameterType(definition))}</span></label>${control}${definition.description ? `<p class="field-help">${escapeHTML(definition.description)}</p>` : ""}${label !== name ? `<code class="source-parameter-key">${escapeHTML(name)}</code>` : ""}</div>`;
  }).join("");
  dialog("填写调试参数", `<p class="source-debug-parameter-intro">填写数据源的连接参数，确认后保存到当前草稿并立即调试。发布后，关联同步表统一使用这些参数。</p><div class="form-grid single source-debug-parameter-fields">${fields}</div><p id="debug-parameters-error" class="source-debug-parameter-error" role="alert" hidden></p>`, `${button("取消", "close-modal")}${button("开始调试", "submit-debug-parameters", "primary")}`);
  ui.modal.type = "debug-parameters";
  ui.modal.parameters = { ...metadata, sourceId: ui.source.id, entries };
}

async function submitSourceDebugParameters() {
  const metadata = ui.modal?.parameters;
  if (ui.modal?.type !== "debug-parameters" || !metadata) return;
  const errorElement = document.getElementById("debug-parameters-error");
  errorElement.hidden = true;
  let configuration = { ...metadata.configuration };
  let previousConfiguration;
  try {
    if (ui.source?.id !== metadata.sourceId || ui.source.revision !== metadata.revision || ui.dirty) throw new Error("连接器草稿已经变化，请关闭弹窗并重新点击调试。");
    for (const [index, [name, definition]] of metadata.entries.entries()) {
      const input = document.getElementById(`debug-parameter-${index}`);
      const raw = input.value;
      const kind = definition.type || "string";
      if (raw === "" || ((kind === "string" || kind === "secret") && !raw.trim())) {
        if (definition.required) { input.focus(); throw new Error(`请填写${definition.label || name}。`); }
        delete configuration[name];
        continue;
      }
      let value = raw;
      if (kind === "integer") {
        value = Number(raw);
        if (!Number.isSafeInteger(value)) { input.focus(); throw new Error(`${definition.label || name}需要填写有效整数。`); }
      } else if (kind === "boolean") {
        if (raw !== "true" && raw !== "false") throw new Error(`${definition.label || name}请选择是或否。`);
        value = raw === "true";
      }
      configuration = { ...configuration, [name]: value };
    }
    const text = pretty(configuration);
    if (text !== ui.draft.configurationText) {
      previousConfiguration = ui.draft.configurationText;
      ui.draft.configurationText = text;
      markDirty();
      await saveSource(false);
    }
    if (ui.dirty || ui.source?.id !== metadata.sourceId) throw new Error("草稿已再次变化，请重新点击调试。");
    closeDialog();
  } catch (error) {
    if (previousConfiguration !== undefined && ui.source?.id === metadata.sourceId && ui.source.revision === metadata.revision) {
      ui.draft.configurationText = previousConfiguration;
      ui.dirty = false;
    }
    errorElement.textContent = error.message;
    errorElement.hidden = false;
    return;
  }
  return executeSourceDebug(metadata.sourceId, ui.source.revision);
}

async function debugSource() {
  const identifier = ui.source.id;
  if (ui.source.active_run || ui.source.busy || ui.sourceDebugging) throw new Error("请等待当前任务结束后再调试。");
  ui.sourceDebugging = identifier;
  ui.sourceDebugPreparing = true;
  ui.sourceTab = "code";
  sourcePage();
  let metadata;
  try {
    if (ui.parameterMetadata?.sourceId === identifier && ui.parameterMetadata.loading) await ui.parameterMetadata.promise;
    if (ui.dirty) await saveSource(false);
    if (ui.dirty) throw new Error("保存期间有新的编辑，请保存当前草稿后再调试。");
    metadata = await api(`/api/sources/${encodeURIComponent(identifier)}/debug-parameters`, {});
    if (ui.source?.id !== identifier || ui.source.revision !== metadata.revision || ui.dirty) throw new Error("连接器草稿已经变化，请重新点击调试。");
    ui.parameterMetadata = { sourceId: identifier, revision: metadata.revision, parameters: metadata.parameters };
  } finally {
    ui.sourceDebugging = null;
    ui.sourceDebugPreparing = false;
    if (ui.source?.id === identifier && ui.route === "sources") sourcePage();
  }
  if (Object.keys(metadata.parameters || {}).length) return sourceDebugParametersDialog(metadata);
  return executeSourceDebug(identifier, metadata.revision);
}

async function executeSourceDebug(identifier, revision) {
  if (ui.source?.id !== identifier || ui.source.revision !== revision || ui.dirty) throw new Error("连接器草稿已经变化，请重新点击调试。");
  ui.sourceDebugging = identifier;
  ui.sourceTab = "code";
  ui.debugCollapsed = false;
  sourcePage();
  try {
    const source = await api(`/api/sources/${encodeURIComponent(identifier)}/debug`, { expected_revision: revision });
    if (ui.source?.id === identifier) {
      ui.source = source;
      ui.debugTable = null;
      ui.debugResultTab = source.debug?.status === "failed" ? "logs" : "data";
    }
    await loadView();
    toast(source.debug?.status === "succeeded" ? (source.debug.sampled ? "抽样调试通过，可以发布；尚未验证完整同步。" : "调试成功，可以发布连接器。") : "调试失败，请查看错误和运行日志。", source.debug?.status !== "succeeded");
  } finally {
    ui.sourceDebugging = null;
    if (ui.source?.id === identifier && ui.route === "sources") {
      sourcePage();
      main.querySelector?.(".source-debug-panel")?.scrollIntoView({ block: "nearest" });
    }
  }
}

async function publishSource() {
  if (ui.parameterMetadata?.sourceId === ui.source.id && ui.parameterMetadata.loading) await ui.parameterMetadata.promise;
  if (!sourceCanPublish()) throw new Error("请先成功调试当前草稿，再发布连接器。");
  await api(`/api/sources/${encodeURIComponent(ui.source.id)}/publish`, { expected_revision: ui.source.revision });
  await loadView();
  toast("连接器已发布，关联同步表将使用已发布版本。");
}

function dependencySelection() {
  return ui.dependencyFiles?.sourceId === ui.source.id ? ui.dependencyFiles.files : [];
}

function dependencySize(size) {
  return Number.isFinite(size) ? (size >= 1024 * 1024 ? `${(size / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.ceil(size / 1024))} KB`) : "";
}

function sourceDependencyPanel() {
  return typeof dependencyDeclarationPanel === "function" ? dependencyDeclarationPanel() : sourceInstalledDependencyPanel();
}

function sourceInstalledDependencyPanel() {
  const source = ui.source;
  const environment = source.dependencies;
  const files = dependencySelection();
  const installing = ui.dependencyInstalling === source.id;
  const disabled = installing || source.active_run || source.busy;
  const failure = ui.dependencyErrors?.[source.id];
  const packages = environment?.packages || [];
  const packageRows = packages.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>安装包文件</th><th>大小</th><th>文件校验值</th><th>操作</th></tr></thead><tbody>${packages.map(item => `<tr><td class="dependency-filename">${escapeHTML(item.filename)}</td><td>${escapeHTML(dependencySize(item.size))}</td><td class="mono muted">${escapeHTML(item.sha256?.slice(0, 12) || "—")}</td><td>${button("移除", "remove-dependency", "text danger", `data-filename="${escapeHTML(item.filename)}" ${disabled ? "disabled" : ""}`)}</td></tr>`).join("")}</tbody></table></div>` : '<p class="dependency-empty">尚未上传安装包。使用 Python 标准库无需添加依赖。</p>';
  const installed = environment?.installed || [];
  const installationLog = failure?.log || environment?.log;
  return `<section class="dependency-panel"><div class="dependency-intro"><div><h3>Python 依赖</h3><p>上传厂商 SDK 或其他 Python 安装包，安装成功后即可在连接器代码里直接 import。</p></div><span class="dependency-status ${environment ? "ready" : ""}">${environment ? `独立环境 · ${shortId(environment.id)}` : "平台基础环境"}</span></div>${ui.dirty ? notice("当前有未保存的代码或参数，请先保存，再安装或移除依赖。", "warning") : ""}${failure ? notice(`上次安装未成功，原依赖环境保持可用。${failure.message}`, "error") : ""}<div class="dependency-upload-card"><div class="dependency-upload-heading"><div><h3>上传安装包</h3><p>支持 .whl、.tar.gz，单次合计不超过 20 MB。采用离线安装，不自动联网下载；请将厂商 SDK 所需的依赖包一并上传。缺失依赖或版本冲突会显示安装日志。</p></div><label class="btn dependency-file-button ${disabled ? "disabled" : ""}">选择安装包<input id="dependency-files" type="file" multiple accept=".whl,.tar.gz" aria-label="选择 Python 依赖安装包" ${disabled ? "disabled" : ""}></label></div>${files.length ? `<ul class="dependency-selected-files">${files.map(file => `<li>${icon("file")}<span>${escapeHTML(file.name)}</span><span class="muted">${escapeHTML(dependencySize(file.size))}</span></li>`).join("")}</ul>` : '<p class="dependency-empty">尚未选择文件。</p>'}<div class="dependency-upload-footer"><span class="muted small-text">安装成功会更新草稿，请调试并发布后同步。</span><span class="spacer"></span>${button("清空选择", "clear-dependency-files", "text", !files.length || disabled ? "disabled" : "")}${button(installing ? "正在安装…" : "上传并安装", "install-dependencies", "primary", !files.length || disabled ? "disabled" : "")}</div>${installing ? '<div class="dependency-progress" role="status"><span class="spinner"></span><span>正在准备环境并安装依赖，请等待结果…</span></div>' : ""}</div><section class="dependency-section"><h3>已上传的安装包 <span class="badge">${packages.length}</span></h3>${packageRows}</section><section class="dependency-section"><h3>已安装的 Python 包${environment?.python_version ? ` <span class="muted small-text">Python ${escapeHTML(environment.python_version)}</span>` : ""}</h3>${installed.length ? dataGrid(["包名", "版本"], installed.map(item => [item.name, item.version])) : '<p class="dependency-empty">暂无此连接器单独安装的包。</p>'}</section>${installationLog ? `<details class="dependency-log" ${failure ? "open" : ""}><summary>${failure ? "查看失败日志" : "查看安装日志"}</summary><pre class="run-log ${failure ? "error" : ""}" tabindex="0">${escapeHTML(installationLog)}</pre></details>` : ""}<div class="dependency-notes"><p>安装包名称可能与 import 名称不同，请以厂商文档为准。Java .jar、.NET .dll 无法直接作为 Python 包使用；带二进制组件的包需匹配本机环境。</p><p>依赖在此连接器内维护，调试和已发布同步使用各自版本绑定的环境。本 Demo 的包环境隔离不等同于生产环境的租户安全隔离。</p></div></section>`;
}

function dependencyFilePayload(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({ filename: file.name, content_base64: String(reader.result).split(",", 2)[1] });
    reader.onerror = () => reject(new Error(`无法读取安装包：${file.name}`));
    reader.readAsDataURL(file);
  });
}

function assertDependenciesEditable() {
  if (ui.dirty) throw new Error("请先保存连接器代码或参数，再修改 Python 依赖。");
  if (ui.source.active_run || ui.source.busy || ui.dependencyInstalling) throw new Error("请等待当前任务结束，再修改 Python 依赖。");
}

async function changeSourceDependencies(files, remove) {
  if (ui.parameterMetadata?.sourceId === ui.source.id && ui.parameterMetadata.loading) await ui.parameterMetadata.promise;
  assertDependenciesEditable();
  const identifier = ui.source.id;
  ui.dependencyInstalling = identifier;
  ui.dependencyErrors ||= {};
  delete ui.dependencyErrors[identifier];
  sourcePage();
  try {
    const uploads = [];
    for (const file of files) uploads.push(await dependencyFilePayload(file));
    await api(`/api/sources/${encodeURIComponent(identifier)}/dependencies`, { uploads, remove });
    ui.dependencyFiles = null;
    await loadView();
    toast("Python 依赖已更新。请调试并发布当前草稿后同步。");
  } catch (error) {
    ui.dependencyErrors[identifier] = { message: error.message, log: error.log };
    throw error;
  } finally {
    ui.dependencyInstalling = null;
    if (ui.source?.id === identifier && ui.route === "sources") sourcePage();
  }
}

async function installSourceDependencies() {
  if (ui.parameterMetadata?.sourceId === ui.source.id && ui.parameterMetadata.loading) await ui.parameterMetadata.promise;
  assertDependenciesEditable();
  const files = dependencySelection();
  if (!files.length) throw new Error("请先选择 Python 安装包。");
  if (files.some(file => !/\.(whl|tar\.gz)$/i.test(file.name))) throw new Error("请选择 .whl 或 .tar.gz 格式的 Python 安装包。");
  if (files.reduce((total, file) => total + file.size, 0) > 20 * 1024 * 1024) throw new Error("单次上传的安装包合计不能超过 20 MB。");
  if (new Set(files.map(file => file.name)).size !== files.length) throw new Error("选择的文件名重复，请重新选择。");
  return changeSourceDependencies(files, []);
}

function removeSourceDependencyDialog(filename) {
  assertDependenciesEditable();
  confirmDialog("移除 Python 依赖", `移除 ${filename} 并重新构建依赖环境。成功后需重新调试并发布；移除最后一个包时恢复平台基础环境。`, "移除并重建", async () => {
    closeDialog();
    await changeSourceDependencies([], [filename]);
  });
}

function sourcePage() {
  if (ui.sourceCreateStep) { sourceCreationPage(); return; }
  const source = ui.source;
  if (ui.sourceTab === "schema") ui.sourceTab = "code";
  const busy = source.active_run || source.busy || ui.sourceDebugging === source.id || ui.dependencyInstalling === source.id;
  const related = ui.catalog.sync_tables.filter(table => table.source_id === source.id);
  const relatedContent = related.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>同步表名称</th><th>来源表</th><th>数据量</th><th>最近更新</th><th>状态</th></tr></thead><tbody>${related.map(table => `<tr><td>${button(table.name, "open-table", "text", `data-id="${table.id}"`)}</td><td>${escapeHTML(table.source_table)}</td><td>${table.count} 行</td><td>${dateTime(table.last_success_at)}</td><td>${status(table.status)}</td></tr>`).join("")}</tbody></table></div>` : empty("暂无关联同步表", source.published ? "选择已发布连接器的来源表，创建同步表。" : "先调试并发布连接器，再创建同步表。", button("创建同步表", "new-table", "primary", `data-id="${source.id}" ${!sourcePublishedTables(source).length ? "disabled" : ""}`));
  main.innerHTML = `<section class="source-workspace">${sourceWorkspaceHeader()}<div class="source-detail-heading">${button("", "source-list", "icon-only", 'aria-label="返回数据源管理" title="返回"', "arrow-left")}<span class="source-action-divider"></span><strong>${escapeHTML(source.name)}</strong><span class="source-detail-type">${icon("code")}Python API 连接器</span><span class="spacer"></span><span class="source-publication-badge ${source.published ? "published" : ""}">${escapeHTML(sourcePublicationStatus(source))}</span><span id="save-indicator" class="muted">${ui.dirty ? "有未保存更改" : "草稿已保存"}</span>${button("保存草稿", "save-source", "", busy ? "disabled" : "")}${button("发布", "publish-source", "primary", busy || !sourceCanPublish(source) ? (source.published?.revision === source.revision ? 'disabled title="当前版本已发布，修改并调试后可发布新版本"' : 'disabled title="请先成功调试当前草稿"') : "")}</div><div class="source-detail-tabs">${tabs([["code", "连接器代码"], ["configuration", "连接配置"], ["dependencies", "Python 依赖"], ["tables", `关联同步表 <span class="badge">${related.length}</span>`]], ui.sourceTab, "source-tab")}<span class="muted">草稿 ${shortId(source.revision)}${source.published ? ` · 已发布 ${shortId(source.published.revision)}` : ""}</span></div><div class="source-detail-body ${ui.sourceTab === "code" ? "source-development-body" : ""}">${source.active_run ? `<div class="source-busy-notice">${notice("关联同步表正在更新，当前使用已发布版本。")}</div>` : ""}${ui.sourceTab === "code" ? sourceCodePanel() : ui.sourceTab === "configuration" ? sourceConfigPanel() : ui.sourceTab === "dependencies" ? sourceDependencyPanel() : relatedContent}</div></section>`;
  bindCodeEditor();
  if (ui.dependencyInstalling === source.id || ui.sourceDebugging === source.id) {
    main.querySelectorAll("button, input, textarea, select").forEach(element => { element.disabled = true; });
  }
};

function sourceUIAction(name) {
  if (name === "reload-source-parameters") { ui.parameterMetadata = null; sourcePage(); return true; }
  if (name === "toggle-debug-results") { ui.debugCollapsed = !ui.debugCollapsed; refreshDebugPanel(); return true; }
  if (name === "source-python-kind") { ui.sourceCreateStep = 2; sourceCreationPage(); return true; }
  if (name === "source-create-back") {
    if (ui.sourceCreateStep === 2) { ui.sourceCreateStep = 1; sourceCreationPage(); }
    else { ui.sourceCreateStep = null; ui.source ? sourcePage() : sourcesPage(); }
    return true;
  }
  if (name === "source-create-cancel") { ui.sourceCreateStep = null; ui.source ? sourcePage() : sourcesPage(); return true; }
  if (name === "source-page-previous" || name === "source-page-next") { ui.sourceListPage += name === "source-page-previous" ? -1 : 1; sourcesPage(); return true; }
  return false;
}

document.addEventListener("change", event => {
  if (event.target.id === "debug-table") { ui.debugTable = event.target.value; refreshDebugPanel(); }
  if (event.target.id === "dependency-files") {
    if (ui.pending) return;
    ui.dependencyFiles = { sourceId: ui.source.id, files: Array.from(event.target.files || []) };
    sourcePage();
  }
  if (event.target.id === "source-schema-filter") { ui.sourceSchemaFilter = event.target.value; ui.sourceListPage = 1; sourcesPage(); }
  if (event.target.id === "source-page-size") { ui.sourcePageSize = Number(event.target.value); ui.sourceListPage = 1; sourcesPage(); }
  if (event.target.id === "new-source-template" && ui.sourceCreationDraft) {
    ui.sourceCreationDraft.template = event.target.value;
    document.getElementById("source-template-help").textContent = sourceTemplateHelp(event.target.value);
  }
});

document.addEventListener("input", event => {
  const fields = { "new-source-name": "name", "new-source-description": "description" };
  if (fields[event.target.id] && ui.sourceCreationDraft) ui.sourceCreationDraft[fields[event.target.id]] = event.target.value;
});
