"""显式运行 python -m scripts.member_probe08 --live。最多三次合成成员请求，只输出汇总。"""
import argparse
from importlib.metadata import version
import json
import threading
import time
from unittest.mock import patch

from engine.participant import Participant


def probe(*, cancel_only=False):
    agent = Participant()
    try:
        client = agent._connect()
        model, effort = agent.live_options('', '')
        raw, write = client._request_raw, client._proc.stdin.write
        opens, turns, bodies, drops, interrupts, policies = [], [], [], [], [], []
        interrupted = threading.Event()
        released = threading.Event()

        def observe(method, params=None):
            reply = raw(method, params)
            if method == 'thread/start':
                opens.append(reply)
                cfg = params['config']
                policies.append(params['dynamicTools'] == params['selectedCapabilityRoots'] == []
                                and cfg['web_search'] == 'disabled'
                                and cfg['skills']['include_instructions'] is False
                                and cfg['plugins']['_default']['enabled'] is False
                                and all(v['enabled'] is False for v in cfg['mcp_servers'].values()))
            elif method == 'turn/start':
                turns.append(dict(threadId=params['threadId'], turnId=reply['turn']['id']))
            elif method == 'turn/interrupt':
                interrupts.append(params)
                interrupted.set()
            elif method == 'thread/unsubscribe':
                drops.append(params['threadId'])
                released.set()
            return reply

        def record(line):
            message = json.loads(line)
            if message.get('method') == 'turn/start':
                bodies.append(message['params'])
            return write(line)

        samples = [
            ('你是评审。本轮合成口令为 ZQ48。请只回复口令。', 'ZQ48'),
            ('你是评审。如果本对话中之前提供过口令，只回复它。否则只回复 EMPTY。', 'EMPTY'),
            ('你是评审。依次列出 12 种不同的颜色，每种颜色一行。', None),
        ]
        if cancel_only:
            samples = samples[-1:]
        rows = []
        with patch.object(client, '_request_raw', observe), patch.object(client._proc.stdin, 'write', record):
            for prompt, expected in samples:
                cancel = threading.Event()
                released.clear()
                started = time.monotonic()
                preview = []

                def show(_):
                    preview.append(round((time.monotonic() - started) * 1000))
                    if expected is None:
                        cancel.set()

                try:
                    answer = agent.member(prompt=prompt, model=model, effort=effort, cancel=cancel, on_text=show)
                    matched = answer == expected
                except RuntimeError as exc:
                    if expected is not None or not cancel.is_set() or str(exc) != '已停止。':
                        raise
                    matched = interrupted.wait(5)
                elapsed = round((time.monotonic() - started) * 1000)
                if not released.wait(5):
                    raise RuntimeError('missing unsubscribe')
                rows.append(dict(cancel=cancel.is_set(), firstMs=preview[0] if preview else None,
                                 elapsedMs=elapsed, snapshots=len(preview), matched=matched))

        ids = [s['thread']['id'] for s in opens]
        checks = dict(
            fresh=len(ids) == len(set(ids)) == len(samples),
            toolsDisabledInRequest=all(policies),
            ephemeral=all(s['thread']['ephemeral'] is True for s in opens),
            sandbox=all(s['approvalPolicy'] == 'never' and s['sandbox']['type'] == 'readOnly'
                        and s['sandbox']['networkAccess'] is False and s['runtimeWorkspaceRoots'] == []
                        for s in opens),
            onlyAuthorizedInput=len(bodies) == len(samples) and all(
                body == dict(threadId=tid, model=model, effort=effort, environments=[],
                             input=[dict(type='text', text=sample[0])])
                for body, tid, sample in zip(bodies, ids, samples)),
            singleTurn=len(turns) == len(samples), interruptAck=interrupts == turns[-1:],
            unsubscribeAck=drops == ids, drained=not agent.active and not client._router._turn_notifications,
            outputs=all(r['matched'] and r['snapshots'] for r in rows),
        )
        return dict(cli=client._runtime_version, sdk=version('openai-codex'), model=model, effort=effort,
                    instructionSourceCounts=[len(s['instructionSources']) for s in opens],
                    turns=len(turns), rows=rows, checks=checks, passed=all(checks.values()))
    finally:
        agent.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', required=True)
    parser.add_argument('--cancel-only', action='store_true', help='只执行一次首字取消')
    args = parser.parse_args()
    try:
        result = probe(cancel_only=args.cancel_only)
    except Exception as error:
        # 不打印 SDK 异常、原文、路径、凭证或线程 ID。
        result = dict(passed=False, error=type(error).__name__)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result['passed'] else 1)
