# 自定义连接器 Demo2 · HttpReader

在浏览器里编写 Python API 连接器，调试接口、预览表结构和数据，再发布并同步到本地 SQLite。可以手写代码，也可以配置数灵辅助开发。项目自带演示 API，可独立运行，无需安装 Demo1。

## 启动

准备 Python 3.10 或更新版本和 Git。获得此私有仓库的访问权限后，先克隆项目：

```sh
git clone https://github.com/taoqinghao17-maker/api-connector-demo2.git
cd api-connector-demo2
```

在 macOS / Linux 上执行：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python run.py web --port 8788
```

在 Windows PowerShell 中执行：

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe run.py web --port 8788
```

依赖由 [pyproject.toml](pyproject.toml) 声明。使用加密 API 示例时，将安装命令末尾的 `-e .` 替换为 `-e ".[encrypted-api]"`。

打开 http://127.0.0.1:8788 。原 Demo 的 8787 端口可以同时使用。网页复用原有数据源管理、数灵 AI、参数弹窗、SDK 指南、调试发布、依赖声明和同步表界面。

默认带有已发布的“项目管理 API”来源和一张任务同步表示例。未修改时发布按钮禁用，因为当前版本已经发布；修改草稿后，重新调试即可发布新版本。可以打开数据源查看两个 Reader 的完整代码；点击调试会真实访问本项目启动的本地 HTTP API，得到 3 个项目与 9 个任务。也可新建连接器，从空白 HttpReader 骨架开始，或选择订单主子表示例。演示认证 Token 为 `demo-token`，无需填写 base URL。

## 可选：启用数灵

内置 API、手写代码、调试和同步不依赖 AI。要用对话开发，在项目根目录下创建 `.local/ai/config.json`，按下面的格式填入自己的模型服务地址、密钥和模型名：

```json
{
  "url": "https://api.example.com/v1",
  "key": "<替换为个人模型密钥>",
  "model": "<替换为可用模型名>",
  "protocol": "chat_completions"
}
```

服务需兼容 Chat Completions 或 Responses 接口，后者将 `protocol` 设为 `responses`。启用后，需求、连接器源码和工具摘要会发送到配置的模型服务。业务 API 的凭据在连接参数表单填写。模型配置、连接参数、对话、数据和运行记录保存在本机的 `.local/`，不随仓库分发。

## 新 SDK 的组织方式

- 一个模块导出 `source = Source(..., readers=[实例,...])`，Table 只在对应 Reader.tables 中声明一次。
- `HttpReader.build_request(ctx, stream_slice, next_page_token=None)` 返回 `RequestSpec`；`parse_response(ctx,response,stream_slice)` 解析结果；`next_page_token(ctx,response,stream_slice)` 返回下一页令牌或 None。
- `ctx.emit(table=...,record=...)` 输出目标表，`yield object` 逐条提供下游业务对象。只输出表、只提供对象、两者都有均可。
- `tasks = TasksReader(parent=projects)` 直接绑定父对象；子方法用 `stream_slice["parent"]` 访问它。默认串行：父记录1→子分页全部完成→父记录2。依赖读取不写父表、不提交父断点。
- `Table(sync_mode="full_refresh")` 声明全量；`Table(sync_mode="incremental",cursor_field="updated_at",start_position=...)` 声明增量。build_request 用 `ctx.state.cursor("表名")` 将固定断点放入 query/body；所有分片成功后 SDK 自动提交候选最大游标，Writer 确认写入后保存。
- 创建同步表时可在“数据同步逻辑 → 游标起点”自定义时间或数值起点，覆盖连接器默认值；后续优先使用已保存断点，子表继承主表配置。
- `RequestSpec` 支持 GET/POST 等方法、params、headers、json、data、auth。HTTP 运行时有超时、有限重试、重复分页检测和响应体限制。POST 默认不重试，明确可重放的查询可设置 retryable=True。
- 认证通过 Source.resources 创建并共享，在 RequestSpec.auth 引用。内置 Bearer、Header Token、Basic、API Key、OAuth2 Refresh Token 和可扩展刷新认证器。
- 同一 Reader 可以输出多个表；嵌套主子表声明 parent/array_path/parent_key，调用 ctx.emit 输出完整主记录。平台根据拆分开关保留 JSON 或成包替换子集合。

完整可运行代码：[项目父子 API](connectors/project_api/connector.py)、[POST 订单主子表](examples/orders_connector.py)、[一个 API 输出天气两表](examples/open_meteo_connector.py)、[三层 Hacker News API](examples/hacker_news_connector.py)。精确接口见 [SDK 编写约定](docs/connector_contract.md)。

SDK 现有定义预检、统一错误类型、Retry-After 限流等待、输出前游标检查和固定运行时间 `ctx.started_at`；不要求原连接器增加新钩子。使用方式与职责边界见 [SDK 运行约定](docs/sdk_runtime.md)。AI 提示词与页面 SDK 指南同步包含这些约定。

## 操作流程

数灵对话或手写代码 → 保存 → 调试（有参数时弹窗填写）→ 预览字段、数据、日志 → 调试成功后发布 → 选择已发布的数据源 → 选表并创建同步表 → 更新并查看 SQLite 数据。

调试不写目标库、不推进正式断点。草稿修改不改变已发布版本；未发布来源不能用于创建同步表。发布、参数隔离、主子拆分和写入子进程沿用原 Demo 的实现。AI 的系统规范和页面复制指南已切换为 HttpReader。

## 项目结构

```text
src/connector_demo/sdk/
  source.py      连接器注册、参数和 Reader 依赖校验
  table.py       表结构、同步类型、游标及主子声明
  reader.py      固定读取流程、父分片、只读依赖、自动候选断点
  http.py        RequestSpec、响应包装、超时重试和本次运行缓存
  auth.py        内置认证、共享 Token 和刷新扩展
  errors.py      业务、HTTP 和 Reader 阶段错误
src/connector_demo/runtime/  源/写入工作进程、写入确认和状态库
src/connector_demo/destinations/  SQLite 写入器
src/connector_demo/web/      页面、API、AI 编排与调试发布
connectors/project_api/     项目全量 + 任务增量完整示例
examples/                   订单、天气、Hacker News 等示例
mock_api/                   独立的真实本地 HTTP 演示服务
.local/                     本项目私有工作区、数据、日志和模型设置
```

Python 包名 `connector_demo` 继续复用，避免无关重命名；两个项目用各自工作目录、进程和 PYTHONPATH，不共享运行工作区。AI 服务设置在新项目本机私有配置中独立保存，不下发浏览器。

## 验证

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_*.py'
node --test tests/*.cjs
python3 scripts/walkthrough.py
```

新增 test_http_reader.py 覆盖父子串行、只选子表、只提供对象、多表游标、共享认证及401刷新、POST主子输出、真实 SQLite 写入和失败恢复。复用的历史运行时兼容测试仍保留；对示例的检查已改为新接口及 Reader 整体完成才确认断点的语义。

## Demo 边界

并发 Reader 调度、标准异步提交/轮询、跨任务共享 Token、轮换 Refresh Token 持久化、操作系统级租户沙箱没有实现。默认先串行；完整父清单的依赖读取不使用父增量断点。请求缓存需显式 use_cache=True，且仅对当前运行的 GET/HEAD 生效，容量16 MiB。

依赖声明/准备环境/版本快照页仍是前端示意；“进入现有本地安装”保留实际的离线 whl/tar.gz 上传安装。Python venv、子进程和超时不等同于生产多租户安全隔离。

## 发布、迁移与运行边界

- 调试、数灵生成和正式同步采用相同的参数声明与默认值规则。声明了参数时仅传声明的业务字段，保留 0 和 false；未声明参数的旧式连接器保留兼容行为。调试会在临时 SQLite 中校验目标结构和样本，退出后清理，不推进同步表断点。抽样结果只验证已覆盖的数据，不保证读完全部分页。
- 发布检查草稿、参数、依赖、写入批次和 SDK 版本。草稿改变后需要重新调试。批次或注释变化可以续跑；读取逻辑、表定义或依赖改变时，先写入独立目标，成功后才切换可见结果。主表与已拆分子表一起切换。旧库、运行记录和已发布版本保留。
- 数据范围按有效配置比较。非密钥参数中有可识别的 account、tenant、organization_id 等范围字段且其余参数一致时，允许轮换声明为 secret 的密钥。该判断依赖连接器如实声明范围，不会向厂商验证账号。其他增量连接更换凭据、旧表参数缺失或范围不一致时，需确认重新初始化；上次结果在首次重建成功前仍可查看。
- 本地目录最多同时启动 4 个取数任务（含数灵试调、候选调试、手动调试和同步），同一来源串行。整次调试预算 300 秒，网页同步 600 秒。单次 HTTP 请求超时和总预算分开。锁文件可持久存在，任务结束或进程异常退出时由系统释放锁。
- Web 分工：configuration.py 解析参数，publication.py 判断验证结果和发布兼容性，preview.py 只读查询，catalog.py 管理目录及同步生命周期。两个 Demo 的代码、进程、依赖环境和工作区分别维护。

- 增量根表默认要求稳定主键。上游存在乱序版本时可指定 `version_field="updated_at"`，按数值或带时区的时间比较，旧版本连同明细整包跳过，同版本以后一次完整记录为准。未声明时不把游标自动视为业务版本。
- 资源仅在首次通过 `ctx.resources` 访问时初始化。来源子进程按操作预算设置系统可用的 CPU、内存、文件和描述符限制，正式运行日志每次最多 1 MiB，超出后继续排空。该限制并非多租户沙箱。
