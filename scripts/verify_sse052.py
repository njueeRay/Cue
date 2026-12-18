"""用一次真实的合成请求验证 SDK → SSE → 客户端。只绑定本机随机端口。"""
import argparse
from http.client import HTTPConnection
import json
import threading
import time
from engine.codex_http import Adapter, MODEL


def verify():
    with Adapter(0) as server:
        runner = threading.Thread(target=server.serve_forever, daemon=True)
        runner.start()
        client = HTTPConnection(*server.server_address, timeout=55)
        try:
            start = time.monotonic()
            prompt = "只输出下列原文，不要加引号：先核对数据来源，再确认复测条件，最后列出两项可以验证的改进。"
            payload = dict(model=MODEL, stream=True, messages=[dict(role='user', content=prompt)])
            client.request("POST", "/v1/chat/completions", json.dumps(payload).encode(),
                           {"Authorization": "Bearer " + server.token, "Content-Type": "application/json"})
            response = client.getresponse()
            assert response.status == 200 and response.headers.get_content_type() == "text/event-stream"
            parts = []
            stopped = False
            for raw in response:
                if not raw.startswith(b'data:'):
                    continue
                data = raw[5:].strip()
                if data == b'[DONE]':
                    break
                event = json.loads(data)
                assert 'error' not in event, event
                item = event['choices'][0]
                if piece := item['delta'].get('content'):
                    parts.append((round((time.monotonic()-start)*1000), piece))
                stopped |= item.get('finish_reason') == 'stop'
            else:
                raise AssertionError("缺少 DONE")
            answer = ''.join(text for _, text in parts)
            assert stopped and len(parts)>1 and answer == prompt.split('：')[1], (stopped, parts)
            print(json.dumps(dict(chunks=len(parts), first_ms=parts[0][0], last_ms=parts[-1][0],
                                  stopped=stopped, done=True, answer=answer), ensure_ascii=False))
        finally:
            client.close()
            server.shutdown()
            runner.join()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', required=True)
    parser.parse_args()
    verify()
