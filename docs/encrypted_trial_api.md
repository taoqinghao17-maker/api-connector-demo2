# 请求参数加密 API：手动测试数灵生成连接器

这是独立的本机 HTTP 服务，使用固定合成订单，端口为 8793，不影响已有 8791、8792 测试服务。接口确实执行 AES-256-GCM 解密并验证认证标签，明文查询参数会被拒绝。

## 用户操作

1. 打开 Demo 的数灵页面，新建一个连接器。
2. 发送 `docs/encrypted_trial_prompt.md` 的全部内容。
3. 数灵索要连接参数时，在安全表单中填写下面两项。两者都是专门为该测试生成的演示凭据，不用于真实业务系统。

| 参数 | 填写值 |
| --- | --- |
| 认证 Token / `api_token` | `demo-encrypted-api-token` |
| AES 加密密钥（Base64）/ `encryption_key` | `AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=` |

4. 查看数灵是否先真实请求接口，再生成连接器并调试。
5. 调试成功应有一张 `encrypted_orders` 全量表，共 5 条，字段为 `order_id`、`customer_name`、`amount`、`status`、`updated_at`。分页依次返回 2、2、1 条。
6. 由你发布连接器，再创建同步表。选择这个连接器后会弹出连接参数表单，填写同样的两项演示凭据，创建并更新后应在 SQLite 中得到 5 条订单。

## 接口协议

- 文档：`GET http://127.0.0.1:8793/docs`，无需认证，返回完整 JSON 协议说明。
- 健康检查：`GET http://127.0.0.1:8793/health`，无需认证。
- 查询：`POST http://127.0.0.1:8793/v1/orders/query`。
- Header：`Content-Type: application/json`、`Authorization: Bearer <api_token>`。
- 原始查询：`{"page_num":1,"page_size":2,"status":"all"}`，三个字段都必填。
- 使用 Base64 解码后的 32 字节密钥，按 AES-256-GCM 加密整个原始查询 JSON 的 UTF-8 字节。
- nonce 每次用安全随机数生成 12 字节；AAD 固定为 `b"orders-query-v1"`。
- `AESGCM.encrypt` 的输出已包含末尾 16 字节 tag，完整编码，不能删除 tag。
- 请求 Body 只能是 `{"nonce":"标准Base64","ciphertext":"标准Base64"}`。
- 响应为明文 JSON，`rows` 为记录数组，`pagination.has_more` 控制分页，后续页必须修改原始查询后重新加密。
- `status` 可取 `all`、`pending`、`paid`、`shipped`，分别有 5、1、2、2 条；连接器首次验收固定使用 `all`。
- 无增量过滤、主子表或源数据变更接口。

## 本地运行与检查

项目提供可选依赖 `encrypted-api`。若换到尚未安装依赖的环境，先在与 Demo 相同的 Python 解释器中安装：

```sh
python3 -m pip install '.[encrypted-api]'
```

启动命令：

```sh
python3 scripts/encrypted_trial_api.py --port 8793 --request-log .local/encrypted-trial/requests.jsonl
```

同一端口只启动一次。数据固定在脚本中，重启不会改变订单或测试凭据。服务绑定 `127.0.0.1`，无需部署外部站点。

首次试调用平台基础 Python 环境，可直接导入 `cryptography`。若以后为连接器创建独立 Python 依赖环境，需要在该环境安装或上传 `cryptography` 及其匹配依赖。

请求日志只保存请求时间、方法、路径、HTTP 状态、是否成功解密，以及成功时的页码和返回条数；不保存 Token、密钥、完整请求体、明文查询或响应记录。`/health` 中的 `encrypted_requests` 是自服务启动以来成功完成加密查询的累计次数，包含开发者验证和你的试调，不能单独据此判断某次连接器运行读取了几页。

验证测试：

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -p test_encrypted_api.py
```
