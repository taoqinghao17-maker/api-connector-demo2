from urllib.parse import quote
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
        for project in response.json()["data"]:
            ctx.emit(table="projects", record={key: project[key] for key in ("id", "name", "updated_at")})
            yield project  # 父业务对象逐条交给下游；不等全部项目读完。

    def next_page_token(self, ctx, response, stream_slice):
        page = response.json().get("next_page")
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
        for task in response.json()["data"]:
            ctx.emit(table="tasks", record={key: task[key] for key in
                     ("id", "project_id", "title", "status", "updated_at")})

    def next_page_token(self, ctx, response, stream_slice):
        page = response.json().get("next_page")
        return {"page": page} if page is not None else None


projects_reader = ProjectsReader()
tasks_reader = TasksReader(parent=projects_reader)  # 在这里绑定父 Reader。
source = Source(name="项目管理 API · HttpReader", parameters={
    "api_token": {"label": "认证 Token", "type": "secret", "required": True}},
    resources={"auth": create_auth}, readers=[projects_reader, tasks_reader])
