"""只用合成资料，显式 --codex 时连接本机 ChatGPT，测试产生用量。"""
import argparse
import json
import re
import threading
import time
from engine.participant import Participant


def verify(agent):
    info = agent.catalog()
    names = {i['id'] for i in info['items']}
    assert names
    default = next((row for row in info['items'] if row.get('default')), info['items'][0])
    alternative = next((row for row in info['items'] if row!=default and 'low' in row['efforts']),default)
    selected = dict(model=default['id'], effort='low' if 'low' in default['efforts'] else '')
    print(json.dumps(dict(models=len(names), skills=len(info["skills"]))))
    def run(text, *, live=True, docs=None, history=None, turns=None, model="", effort="", skill=""):
        started=time.monotonic()
        chunks=[]
        kwargs=dict(model=model, effort=effort, messages=history or [], documents=docs or [], turns=turns or [],
                    cancel=threading.Event(), on_text=lambda t: chunks.append((time.monotonic(),t)), on_progress=lambda s:None)
        if live:
            out=agent.cue(action='cue',focus=dict(text=text),previous='',**kwargs)
        else:
            out=agent.chat(text=text,skill=skill,**kwargs)
        elapsed=round((time.monotonic()-started)*1000)
        print(json.dumps(dict(input=text,live=live,model=agent.live.model if live else agent.work.model,
                                  output=out,ms=elapsed,chunks=len(chunks)),ensure_ascii=False),flush=True)
        return out
    question="那模型量化也是你做的吗？"
    doc=dict(id='d',name='分工.md',kind='project',text="量化是同事做的。")
    other=run(question,docs=[doc])
    mine=run(question,docs=[dict(doc,text="量化是我做的。")])
    withdrawn=run(question)
    prep=run(question,docs=[dict(doc,kind="prep")])
    meeting=run("Can we guarantee the deadline?",history=[dict(role='user',text='此后只用英文口语回答。')],
                turns=[dict(speaker="other",text="之前说周五交。"),dict(speaker="other",text="Friday is a target, not a commitment.")])
    follow=run("Why that trade-off?",history=[dict(role="user",text="一直用英文。内存只有 8 MB，我牺牲了一部分精度，把模型压进设备。")],
               model=alternative["id"],effort="low" if "low" in alternative["efforts"] else "")
    agent.invalidate()
    regular=dict(live=False,**selected)
    skill=run("请用所选技能，只返回其路由表中第一项对应的 reference 文件名。",
              skill="ai-collaboration-prompts",**regular)
    agent.invalidate()
    history=[]
    before=None
    for prompt in ["我们做技术面试练习，我负责复测，量化是同事做的。只需说收到。",
                   "我的职责是什么？用八个字以内概括。","那另一项呢？不要超过一句话。"]:
        out=run(prompt,history=history,**regular)
        assert not before or agent.work.thread==before
        before=agent.work.thread
        history.extend([dict(role="user",text=prompt),dict(role="assistant",text=out)])
    print(json.dumps(dict(same_thread=True,skill="expert-intent-reconstruction.md" in skill,other="同事" in other,
                          mine="我" in mine and "同事" not in mine,withdrawn=withdrawn,prep=prep,
                          english=not bool(re.search(r"[一-龥]",meeting)),language_change=not bool(re.search(r"[一-龥]",follow))),ensure_ascii=False))
    # 真实轮次回执、补充、显式中断。临时线程只带这条合成消息。
    cancel=threading.Event()
    errors=[]
    def generate():
        try:
            agent.chat(text="请为一场产品练习编一份较长的访谈提纲。",skill="",messages=history,
                       documents=[],turns=[],**selected,cancel=cancel,
                       on_text=lambda _:None,on_progress=lambda _:None)
        except Exception as e:
            errors.append(str(e))
    t=threading.Thread(target=generate)
    t.start()
    end=time.monotonic()+45
    while t.is_alive() and time.monotonic()<end:
        with agent.lock:
            active=agent.active.get("chat")
            if active and not (active[0].planning or active[0].public):
                break
        time.sleep(.01)
    ok=agent.steer("改成只问一个问题。",cancel)
    cancel.set()
    t.join(12)
    print(json.dumps(dict(steer_ack=ok,stopped=not t.is_alive(),retired=not agent.work,errors=errors),ensure_ascii=False))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--codex",action="store_true",required=True)
    parser.parse_args()
    agent=Participant()
    try:
        verify(agent)
    finally:
        agent.close()
