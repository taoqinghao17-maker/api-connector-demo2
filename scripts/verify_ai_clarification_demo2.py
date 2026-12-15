"""Live-model acceptance: observe, clarify, resume, and debug nested API data."""
import json
import time
from pathlib import Path
from urllib.request import Request, urlopen

BASE = 'http://127.0.0.1:8788'
EVIDENCE = Path('.local/clarification-live-result.json')


def api(path, body=None):
    req = Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                  headers={'Content-Type': 'application/json', 'X-Connector-Demo': 'local-ui'})
    with urlopen(req, timeout=20) as response:
        return json.load(response)


def main():
    source = api('/api/sources', {'name': 'AI 追问验收 · 订单 API', 'template': 'blank'})
    endpoint = '/api/sources/' + source['id']
    url = source['demo']['base_url']
    request = f'''帮我把这个订单查询 API 接成连接器。请实际试调，根据响应完成开发，保留为草稿，不发布。
POST {url}/orders/search 是只读查询，JSON请求体 {{"page":1,"per_page":2}}，Bearer Token 通过 api_token 安全表单提供。
真实接口文档：响应 {{"data":[订单记录],"next_page":整数或null}}。page从1开始，per_page范围1到1000，next_page为null表示最后一页。可选的 updated_since 是更新时间下界，首次不传时返回所有订单，服务端按 updated_at 和 id 排序。
订单字段 id/updated_at 为字符串，amount为数字，items和payments为对象数组；items对象字段 line_id/product_name字符串、quantity整数；payments对象字段 payment_id/method字符串、amount数字。订单id稳定唯一，line_id/payment_id在同一订单内稳定唯一。
本地演示端口可能变化，生成的连接器用 ctx.config.get('_base_url', BASE_URL) 取得内部注入地址。'''
    run = api(endpoint + '/ai/agent', {'message': request, 'code': source['code']})['run']
    original_run = run['id']
    questions = []
    answered = False
    previous = None
    started = time.monotonic()
    choices = ('采用全量刷新，不做增量；遍历所有分页直到 next_page=null。'
               '把 items 和 payments 都设置为主子表：主表 orders 主键 id；'
               '子表 order_items 主键 order_id+line_id，子表 order_payments 主键 order_id+payment_id，'
               '两者的 order_id 从主表 id 注入。保留完整字段与集合；读取全部页面，调试成功后保存草稿，不发布。')
    try:
        while time.monotonic() - started < 360:
            state = (run['status'], run.get('stage'), len(run.get('events', [])))
            if state != previous:
                print(json.dumps({'status': state[0], 'stage': state[1], 'events': state[2]}, ensure_ascii=False), flush=True)
                previous = state
            assert run['id'] == original_run, 'Clarification must resume the same task'
            if run['status'] == 'waiting_parameters':
                definitions = run['parameters']
                assert set(definitions) <= {'api_token'}, 'Unexpected test parameters'
                run = api(endpoint + '/ai/agent/response', {'run_id': original_run, 'configuration': {'api_token': 'demo-token'}})['run']
                continue
            if run['status'] == 'waiting_user':
                question = run.get('question', '')
                questions.append(question)
                print(json.dumps({'question': question}, ensure_ascii=False), flush=True)
                if not answered:
                    current = api(endpoint)
                    assert current['code'] == source['code'], 'Candidate applied before clarification'
                    assert not any(e['stage'] == 'debug_result' for e in run['events']), 'Debug ran before clarification'
                    assert '全量' in question and '增量' in question, 'Missing sync mode clarification'
                    assert '分页' in question or '所有页' in question, 'Missing pagination scope clarification'
                    assert 'JSON' in question or '主子' in question or '子表' in question, 'Missing nested arrays clarification'
                    answered = True
                    run = api(endpoint + '/ai/agent/response', {'run_id': original_run, 'message': choices})['run']
                    continue
                raise AssertionError('Agent asked again after all required choices were supplied: ' + question)
            if run['status'] in {'succeeded', 'failed', 'cancelled'}:
                break
            time.sleep(1)
            run = api(endpoint + '/ai/agent')['run']
        else:
            raise TimeoutError('Live acceptance observation limit exceeded')
        current = api(endpoint)
        counts = {t['table']: t['records_read'] for t in (current.get('debug') or {}).get('tables', [])}
        result = {'source_id': source['id'], 'run_id': original_run, 'status': run['status'],
                  'questions': questions, 'same_task_resumed': run['id'] == original_run,
                  'confirmed_before_code': answered, 'debug_status': (current.get('debug') or {}).get('status'),
                  'table_records': counts, 'published': current.get('published') is not None,
                  'duration_seconds': round(time.monotonic() - started, 2)}
        EVIDENCE.write_text(json.dumps(result, ensure_ascii=False, indent=2))
        print(json.dumps(result, ensure_ascii=False), flush=True)
        assert result['status'] == 'succeeded', run.get('error', run.get('message'))
        assert answered and result['debug_status'] == 'succeeded'
        assert counts == {'orders': 3, 'order_items': 3, 'order_payments': 2}, counts
        assert not result['published']
    except Exception:
        if run['status'] in {'running', 'waiting_user', 'waiting_parameters'}:
            api(endpoint + '/ai/agent/cancel', {'run_id': original_run})
        raise


if __name__ == '__main__':
    main()
