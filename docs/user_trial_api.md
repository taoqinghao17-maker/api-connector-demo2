# 自己测试 AI 生成连接器

已准备独立本地 API，地址为 `http://127.0.0.1:8792`，与上一轮验收的 8791 服务使用不同数据库。该服务真实处理 HTTP 请求，数据为合成的仓库和发货单，不是外部 SaaS 数据。

## 开始

1. 在 Demo 的数灵页面点击“新建连接器”。
2. 把 `docs/user_trial_prompt.md` 的全部内容粘贴发送给数灵。
3. 数灵会先分析接口并真实试调。需要认证时，点击任务卡的“填写连接参数”。
4. 在参数表单的“认证 Token”中填写下面的值，再点“保存并继续”；数灵会继续试调、生成连接器并运行调试。有追问时在对话输入框回复：

```text
demo-ai-acceptance-token
```

5. 开发完成后查看任务卡中的真实工具结果，或打开连接器代码页查看调试结果。“连接配置”页只展示参数说明，不再填写 JSON。初始阶段预期识别 3 张表，总共输出 12 条：仓库 2、发货单 4、明细 6。调试不写目标库。
6. 调试成功后点击“发布”。
7. 在数据准备中创建同步表，选择刚发布的连接器，添加 `warehouses` 及 `shipment_lines`，系统同时添加其主表 `shipments`。
8. 创建后分别更新仓库表、发货主表；明细会跟随主表共同更新。
9. 如要测试不拆分，再创建一个独立同步实例，关闭“拆分子表”，仅选择 `shipments`，更新后应看到 `lines` JSON 字段。

连接器只需要填写上述演示 Token。服务的 `GET /health` 无需认证，可以直接在浏览器确认是否启动。

## 修改源数据，验证增量

以下命令在终端执行，管理请求只修改此独立测试 API 的合成数据。不要使用连接配置中针对旧内置项目 API 的“修改演示数据”按钮，它操作的是另一个服务。

第一次执行：

```sh
curl -X POST http://127.0.0.1:8792/admin/advance -H "Authorization: Bearer demo-ai-acceptance-token" -H "Content-Type: application/json" -d '{}'
```

这会修改一张发货单、把其明细从 2 条减到 1 条，并在另一仓库新增一张含 2 条明细的发货单。再次更新已有同步表，预期仓库 2、发货单 5、明细 7；JSON 实例为 5 行。

第二次执行同一命令会清空该发货单的明细。更新后预期仓库 2、发货单 5、明细 6，JSON 实例中 S1001 的 `lines` 为 `[]`。第三次执行返回 409，说明两批测试变更已经用完。

每阶段重复更新，数据行数应保持不变。

## 故障恢复测试

可以在首次同步成功后，执行第一批数据变更，然后开启 W2 故障：

```sh
curl -X POST http://127.0.0.1:8792/admin/fault -H "Authorization: Bearer demo-ai-acceptance-token" -H "Content-Type: application/json" -d '{"enabled":true}'
```

更新已有发货同步表应失败，并保留之前的已确认断点。之后关闭故障：

```sh
curl -X POST http://127.0.0.1:8792/admin/fault -H "Authorization: Bearer demo-ai-acceptance-token" -H "Content-Type: application/json" -d '{"enabled":false}'
```

再次更新同一张表，应该补齐变化。全过程不需要改代码、重新发布或新建同步实例。

## 重启服务

在项目根目录执行：

```sh
python3 scripts/ai_acceptance_api.py --port 8792 --database .local/user-trial/api.db --request-log .local/user-trial/requests.jsonl
```

当前服务已启动，不要重复启动同一端口。业务数据库保留当前变更阶段。要重新从初始阶段测试，先停止这个测试服务，再为 `--database` 使用新的文件路径；连接器也应创建新的同步实例，避免沿用旧断点。
