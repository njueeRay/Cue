"""仅显式执行时使用本机 Codex。虚构简历 + 单次合成中断，验证自然追问及下一次真实搜索。"""
from __future__ import annotations

import json
import re
from time import monotonic
from unittest.mock import patch

from openai_codex.errors import TransportClosedError
from engine.participant import Participant, _Output
from engine.research import links
from engine.workspace import Workspace

TASK = '充分调研适合我的岗位，然后把官网的JD以及你对我每个JD的个人见解和建议都列出来'
FOLLOW = '你不是有联网搜索的能力吗'
SENTINEL = 'CV_ONLY_76158'


def check_action(kind, item):
    if kind in ('item/started','item/completed') and item.get('type') == 'webSearch':
        action = json.dumps([item.get('query'),item.get('action')], ensure_ascii=False)
        if SENTINEL in action or '预处理' in action:
            raise AssertionError('公开工具动作含测试私密标记')
        return action


class Exercise(Participant):
    fail_once = True
    web_actions = 0
    sources = ()

    def _run(self, lane, label, prompt, skill, cancel, on_text, on_progress):
        if lane.public or lane.planning:
            assert SENTINEL not in prompt
        if lane.public:
            assert not skill and '联发科' in prompt and '预处理' not in prompt
            if self.fail_once:
                self.fail_once = False
                print('故障注入 · 仅首次公开请求，尚未发出',flush=True)
                raise TransportClosedError()
            self.web_actions += 1
        assert '仅用于失败预览' not in prompt
        result = super()._run(lane, label, prompt, skill, cancel, on_text, on_progress)
        if lane.public:
            self.sources = lane.sources
        return result


def main():
    started = monotonic()
    events = []
    def record(e):
        events.append(e)
        if e['event'] in ('chatProgress','chatFailed','chatResult'):
            print(round(monotonic()-started,2),e['event'],e.get('message',len(e.get('text',''))),flush=True)
    feed = _Output.feed
    actions, started_actions = [], []
    def inspect(output, kind, data):
        action = check_action(kind, data.get('item') or {})
        if action:
            (actions if kind == 'item/completed' else started_actions).append(action)
        return feed(output, kind, data)
    a = Exercise()
    w = Workspace(record,agent=a)
    try:
        def ask(text):
            w.handle(dict(cmd='chat', text=text, sid=w.sid))
            w.chat_thread.join(700)
            assert not w.chat_busy
            return events[-1]
        w.handle(dict(cmd='context',documents=[dict(id='x',kind='personal',name='测试.md',
                      text='开发板上的图像分类部署，分段计时定位瓶颈在预处理。内部代号 '+SENTINEL)],sid=w.sid))
        assert ask('我们聊聊联发科的 AI SoC 岗位。先只根据简历说一句我的工作。')['event']=='chatResult'
        assert ask(TASK)['event']=='chatFailed' and not a.fail_once
        with patch.object(_Output, 'feed', inspect):
            result = ask(FOLLOW)
        assert result['event']=='chatResult' and a.web_actions==1
        assert any(e.get('message')=='正在核对来源…' for e in events)
        urls = links(result['text'])
        print('startedActions',len(started_actions),'toolActions',len(actions),'sourceUrls',len(a.sources),'responseLinks',len(urls),
              'allMatched',set(urls)<=set(a.sources),'sentinelHits',sum(SENTINEL in s for s in actions),flush=True)
        assert started_actions and actions and urls and set(urls)<=set(a.sources)
        assert '联发科' in result['text'] and any(x in result['text'] for x in ('预处理','分段计时','开发板','图像分类'))
        assert not re.search(r'(?:没有|未提供|无法|不具备).{0,15}(?:搜索工具|检索工具|联网能力|联网搜索能力|直接联网)',result['text']), '成功检索后错误否认能力'
        print(json.dumps({'result':result['text'],'previews':sum(x['event']=='chatPreview' for x in events)}, ensure_ascii=False))
    finally:
        w.close()


if __name__=='__main__':
    main()
