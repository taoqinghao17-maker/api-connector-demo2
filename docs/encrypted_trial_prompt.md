请从零创建一个名为“AES 加密参数订单连接器”的自定义 API 连接器，按照当前平台 Source / Table / read SDK 规范生成完整代码。

请先查看接口文档并真实试调，再根据实际响应生成连接器、运行调试并保存草稿，发布由我自己完成。不要用模拟记录替代 API 返回值。

这是本机已启动的只读测试服务，数据为合成订单，不会修改业务数据。

接口文档： http://127.0.0.1:8793/docs

查询接口： POST http://127.0.0.1:8793/v1/orders/query

健康检查： GET http://127.0.0.1:8793/health

一、连接参数和认证

只声明两个必填连接参数：

- api_token：secret，标签为“认证 Token”。
- encryption_key：secret，标签为“AES 加密密钥（Base64）”。

需要参数时请弹出安全表单让我填写，不要让我在聊天中发送，不要将真实值写进代码、日志或参数默认值。

基础地址固定，不需要 base_url 参数。请求 Header 为 Content-Type: application/json、Authorization: Bearer <api_token>。

二、请求前必须加密全部查询参数

待加密的原始查询对象为：

```json
{"page_num":1,"page_size":2,"status":"all"}
```

算法为 AES-256-GCM。encryption_key 是标准 Base64 字符串，必须先 Base64 解码，得到 32 字节 AES 密钥。不能把 Base64 文本直接当作密钥字节。

每次请求用 os.urandom(12) 产生新的 12 字节 nonce，不能固定或复用。AAD 固定为字符串 orders-query-v1 的 UTF-8 字节，即 b"orders-query-v1"。

先把原始查询对象序列化为 JSON，再 UTF-8 编码。用 cryptography.hazmat.primitives.ciphers.aead.AESGCM 的 encrypt(nonce, plaintext, aad) 加密。这个方法返回“密文 + 16 字节认证标签”，整体保留，不要截掉标签。

nonce 和完整加密结果分别使用标准 Base64 编码为 ASCII 文本。最终实际发送的 JSON Body 只能有这两个字段：

```json
{"nonce":"Base64编码后的12字节nonce","ciphertext":"Base64编码后的密文和认证标签"}
```

不能直接发送 page_num、page_size、status，也不能仅对原始 JSON 做 Base64 编码后发送。服务端会真正执行 AES-GCM 解密和认证校验。

本次已在平台基础 Python 环境预装 cryptography，可以直接 import AESGCM，无需为这个新建连接器上传依赖。其他 HTTP、JSON、随机数及 Base64 处理使用 Python 标准库即可。

三、响应和分页

响应是普通明文 JSON，不需要解密：

```json
{
  "code":0,
  "rows":[
    {"order_id":"E1001","customer_name":"示例客户甲","amount":128.5,"status":"paid","updated_at":"2026-12-01T08:00:00Z"},
    {"order_id":"E1002","customer_name":"示例客户乙","amount":260.0,"status":"pending","updated_at":"2026-12-01T09:00:00Z"}
  ],
  "pagination":{"page_num":1,"page_size":2,"total":5,"has_more":true}
}
```

以上为协议示例，实际以真实试调响应为准。page_num 从 1 开始，page_size 固定为 2，status 固定为 all。读取当前页 rows 后，如果 pagination.has_more 为 true 就将 page_num 加 1，重新生成 nonce、重新加密新的查询对象后请求下一页；has_more 为 false 时结束。

未加过滤的固定测试数据共 5 条，3 页依次返回 2、2、1 条。不能只读取第一页或为生成预览而提前停止分页。page_num 范围为 1～10000。

四、输出

只输出一张普通全量表 encrypted_orders：

- order_id STRING，主键。
- customer_name STRING。
- amount DOUBLE。
- status STRING。
- updated_at STRING。

sync_type 使用 full_refresh。updated_at 只是返回字段，该接口没有增量过滤能力，不实现增量或 checkpoint。通过 ctx.emit 输出，不直接写数据库。导入模块时不要发起请求。

五、错误处理与验证

每次请求必须设置超时，分页循环必须有上限。校验 HTTP 状态、code=0、rows 和 pagination 的结构，以及返回的页码。错误不能当作空数据处理。

- HTTP 400：明文请求、加密外层格式或解密后的查询参数不合法。
- HTTP 401：Token 不正确。
- HTTP 422：密钥、nonce、AAD、密文或认证标签不匹配。

请在真实工具结果中确认读取到了全部 5 条订单、分页完整且输出符合 schema，再完成草稿。不要自动发布或创建同步表，我会自己操作。
