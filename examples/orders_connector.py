from connector_demo.sdk import Source, Table, HttpReader, RequestSpec, BearerTokenAuth

BASE_URL = "http://127.0.0.1:8766"

def create_auth(config):
    return BearerTokenAuth(config["api_token"])

class OrdersReader(HttpReader):
    name = "orders_api"
    tables = [
        Table(name="orders", schema={"id": "STRING", "updated_at": "STRING", "amount": "DOUBLE"},
              primary_key=["id"], sync_mode="incremental", cursor_field="updated_at",
              start_position="2026-01-01T00:00:00Z"),
        Table(name="order_items", schema={"order_id": "STRING", "line_id": "STRING", "product_name": "STRING", "quantity": "INTEGER"},
              primary_key=["order_id", "line_id"], parent="orders", array_path=["items"],
              parent_key={"order_id": "id"}, collection_mode="replace"),
        Table(name="order_payments", schema={"order_id": "STRING", "payment_id": "STRING", "method": "STRING", "amount": "DOUBLE"},
              primary_key=["order_id", "payment_id"], parent="orders", array_path=["payments"],
              parent_key={"order_id": "id"}, collection_mode="replace"),
    ]

    def build_request(self, ctx, stream_slice, next_page_token=None):
        return RequestSpec(method="POST", url=ctx.config.get("_base_url", ctx.config.get("base_url", BASE_URL)) + "/orders/search",
                           json={"updated_since": ctx.state.cursor("orders"), "page": 1, "per_page": 2,
                                 **(next_page_token or {})}, auth=ctx.resources["auth"])

    def parse_response(self, ctx, response, stream_slice):
        for order in response.json()["data"]:
            # SDK 根据同步实例的拆分子表选择，生成原子主子包或保留 JSON。
            ctx.emit(table="orders", record=order)
            yield order

    def next_page_token(self, ctx, response, stream_slice):
        page = response.json().get("next_page")
        return {"page": page} if page is not None else None

source = Source(name="订单主子表 API · HttpReader", parameters={
    "api_token": {"label": "认证 Token", "type": "secret", "required": True}},
    resources={"auth": create_auth}, readers=[OrdersReader()])
