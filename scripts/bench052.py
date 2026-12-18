"""隔离进程比较同批样本。只计本机 CPU，不连接服务或打开设备。"""
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]


def digest(value):
    return hashlib.sha256(value).hexdigest()


def measure(root):
    sys.path.insert(0, str(root))
    from engine import research
    from engine.asr import _Channel
    from engine.workspace import Workspace
    from engine.participant import Participant
    from engine import session
    import numpy as np
    legacy = [mod for mod in ('coach','conversation','stream','dialogue','codex_bridge')
              if 'engine.'+mod in sys.modules]
    modern = (root/'engine/preview_wire.py').exists()
    if modern:
        from engine.preview_wire import PreviewWire

    turns = []
    protected = frozenset()
    for i in range(240):
        value = (f'内部代号 SKYLARK {i}。'+'资料内容'*130 if i%10==0 else f'第{i}轮讨论。'+'讨论内容'*40)
        turns.extend([dict(role='user', text=value),dict(role='assistant', text='收到。')])
        protected |= research.protection(value)
    state = research.Research('查询联发科和 SKYLARK',protected=protected)
    def plan():
        prompt, scope = research.plan_inputs(state,turns)
        return (digest(prompt.encode()), research._allowed('联发科',scope), research._allowed('SKYLARK',scope))

    samples = np.random.default_rng(52).integers(-1800,1800,(600,1600),dtype='<i2')
    samples[np.arange(600)%40 >= 32]=0
    chunks = [x.tobytes() for x in samples]
    def audio():
        channels = [_Channel(),_Channel()]
        segments = []
        for i, block in enumerate(chunks):
            for channel in channels:
                channel.received_at = 100+i/10
                segments.extend(v for v in channel.feed(block) if v)
        segments.extend(channel.flush() or b'' for channel in channels)
        return (len(segments),digest(b''.join(segments)))

    answer = '每次只发送新增文本。'*1200
    frames = [dict(event='chatPreview',serial=2,sid=1,text=answer[:n]) for n in range(8,len(answer)+1,8)]
    frames.append(dict(event='chatResult',serial=2,sid=1,text=answer))
    def stream():
        wire = PreviewWire() if modern else None
        return sum(len(json.dumps(wire.encode(obj) if wire else obj, ensure_ascii=False).encode())+1
                   for obj in frames)

    def timing(fn):
        check = fn()
        samples = []
        for _ in range(9):
            start = time.process_time_ns()
            result = fn()
            samples.append(round((time.process_time_ns()-start)/1e6,4))
            assert result == check
        return dict(value=check, median_ms=statistics.median(samples), samples_ms=samples)
    print(json.dumps(dict(legacy_imports=legacy, plan=timing(plan), audio=timing(audio),
                          stream=timing(stream), preview_frames=len(frames)-1, chars=len(answer))))


def compare():
    def run(base):
        return json.loads(subprocess.check_output([sys.executable, '-B', __file__, str(base)],cwd=base))
    old, new = run(ROOT/'build/before-052'),run(ROOT)
    for key in ('plan','audio'):
        assert old[key]['value'] == new[key]['value']
    assert new['plan']['value'][1:]==[True,False]
    assert new['stream']['value'] < old['stream']['value']
    print(json.dumps(dict(before=old, after=new),ensure_ascii=False,indent=2))


if __name__=='__main__':
    if len(sys.argv)==2:
        measure(Path(sys.argv[1]))
    else:
        compare()
