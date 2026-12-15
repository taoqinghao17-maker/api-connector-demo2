from vendor_project_sdk import Client
from connector_demo.sdk import Source, Table, HttpReader, RequestSpec, AuthProvider

class VendorAuth(AuthProvider):
    def __init__(self, config):
        self.client = Client(base_url=config.get("_base_url", "http://127.0.0.1:8766"), api_token=config["api_token"])
    def apply(self, request, ctx):
        # 模拟厂商 SDK 保存凭据；真实 SDK 的签名/认证方法可在这里调用。
        return request.with_headers({"Authorization": "Bearer " + self.client.api_token})
    def close(self):
        if callable(getattr(self.client, "close", None)):
            self.client.close()

def create_auth(config):
    return VendorAuth(config)

class ProjectsReader(HttpReader):
    name = "vendor_projects"
    tables = [Table(name="projects", schema={"id": "STRING", "name": "STRING", "updated_at": "STRING"},
                    primary_key=["id"], sync_mode="full_refresh")]
    def build_request(self, ctx, stream_slice, next_page_token=None):
        return RequestSpec(url=ctx.resources["auth"].client.base_url + "/projects",
                           params={"page": 1, "per_page": 2, **(next_page_token or {})}, auth=ctx.resources["auth"])
    def parse_response(self, ctx, response, stream_slice):
        for row in response.json()["data"]:
            ctx.emit(table="projects", record={key: row[key] for key in ("id", "name", "updated_at")})
    def next_page_token(self, ctx, response, stream_slice):
        page = response.json().get("next_page")
        return {"page": page} if page is not None else None

source = Source(name="厂商 SDK 认证 · HttpReader", parameters={
    "api_token": {"label": "认证 Token", "type": "secret", "required": True}},
    resources={"auth": create_auth}, readers=[ProjectsReader()])
