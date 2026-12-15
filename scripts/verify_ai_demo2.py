"""Optional live-model acceptance against the new project's local example API."""
import json
import time
from pathlib import Path
from urllib.request import Request, urlopen

BASE = 'http://127.0.0.1:8788'

def api(path, body=None):
    request = Request(BASE + path, data=json.dumps(body).encode() if body is not None else None,
                      headers={'Content-Type': 'application/json', 'X-Connector-Demo': 'local-ui'})
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def main():
    source = api('/api/sources', {'name': 'AI 生成 · HttpReader 项目 API', 'template': 'blank'})
    path = '/api/sources/' + source['id']
    url = source['demo']['base_url']
    message = f'''请从零创建一个项目全量连接器，生成完整代码并真实调试成功后停在草稿，不要发布。
真实测试 API：GET {url}/projects。Bearer Token 通过 api_token 参数提供，请请求安全参数表单。
查询参数 page 从1开始、per_page=2；响应是 {{"data":[{{"id":"p1","name":"项目名称","updated_at":"2026-01-01T00:00:00Z"}}],"next_page":2或null}}，next_page 为下一页页码，null结束。
唯一输出 projects，全量表，稳定主键id；字段id/name/updated_at均为STRING。无增量、无主子表、无业务写操作。
必须使用 Demo2 的 HttpReader/RequestSpec/Source(readers=...)，不要旧 update 或 Table(read=...)。使用 SDK 内置 BearerTokenAuth 和共享资源；固定 BASE_URL 写入代码，但本地演示运行时用 ctx.config.get('_base_url', BASE_URL) 获取内部随机端口。
先探测真实API，再生成符合新SDK的完整代码，完整读取分页，验证输出3条项目。'''
    run = api(path + '/ai/agent', {'message': message, 'code': source['code']})['run']
    deadline = time.monotonic() + 240
    previous = None
    while time.monotonic() < deadline:
        status = (run['status'], run.get('stage'))
        if status != previous:
            print({'status': status[0], 'stage': status[1]}, flush=True)
            previous = status
        if run['status'] == 'waiting_parameters':
            keys = set(run.get('parameters', {}))
            if keys - {'api_token'}:
                raise RuntimeError('Unexpected required parameters: ' + ','.join(sorted(keys)))
            run = api(path + '/ai/agent/response', {'run_id': run['id'], 'configuration': {'api_token': 'demo-token'}})['run']
        elif run['status'] == 'waiting_user':
            raise RuntimeError('Agent needs clarification: ' + run.get('question', ''))
        elif run['status'] in {'succeeded', 'failed', 'cancelled'}:
            break
        time.sleep(1)
        run = api(path + '/ai/agent')['run']
    else:
        api(path + '/ai/agent/cancel', {'run_id': run['id']})
        raise TimeoutError('Live AI verification exceeded 240 seconds')
    detail = api(path)
    code = detail['code']
    result = {'source_id': source['id'], 'status': run['status'], 'new_sdk': 'HttpReader' in code and 'RequestSpec' in code,
              'debug_status': (detail.get('debug') or {}).get('status'),
              'records': (detail.get('debug') or {}).get('records_read'),
              'published': detail.get('published') is not None}
    target = Path('.local/ai-demo2-acceptance.json')
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False), flush=True)
    assert result['status'] == 'succeeded', run.get('error', run.get('message'))
    assert result['new_sdk'] and result['debug_status'] == 'succeeded'
    assert result['records'] == 3 and not result['published']

if __name__ == '__main__':
    main()
