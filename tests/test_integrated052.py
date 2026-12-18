import threading
import unittest
from unittest.mock import Mock

from engine.context import Context
from engine.limits import MAX_DOCUMENTS, MAX_DOCUMENT_CHARS, MAX_NAME_CHARS, MAX_TOTAL_CHARS
from engine.participant import Participant, _Lane
from engine.preview_wire import PreviewWire
from engine.research import Research, plan_inputs, protection


class Boundaries(unittest.TestCase):
    def test_codepoints_caps_and_atomic_rejection(self):
        def doc(idx, size):
            return dict(id=str(idx), name='😀'*MAX_NAME_CHARS, text='𠀀'*size, kind='project')
        items = [doc(1, MAX_DOCUMENT_CHARS), doc(2, MAX_DOCUMENT_CHARS),
                 doc(3, MAX_TOTAL_CHARS-2*MAX_DOCUMENT_CHARS)]
        current = Context().apply(dict(documents=items))
        self.assertEqual(MAX_TOTAL_CHARS, sum(len(x.text) for x in current.documents))
        for docs in ([doc(1, MAX_DOCUMENT_CHARS+1)], [dict(doc(1,1), name='a'*(MAX_NAME_CHARS+1))],
                     items+[doc(4,1)], [doc(1,1)]*2, [doc(i,1) for i in range(MAX_DOCUMENTS+1)]):
            with self.assertRaises(ValueError):
                current.apply(dict(documents=docs))
        self.assertEqual(len(current.documents), 3)

    def test_stream_boundary(self):
        wire = PreviewWire()
        def packet(value, s=1, n=1):
            event = dict(event='chatPreview', sid=s, serial=n, text=value)
            frame = wire.encode(event)
            self.assertEqual(event['text'],value)
            return frame
        self.assertEqual(packet('一')['text'], '一')
        self.assertEqual(packet('一𠀀')['delta'], '𠀀')
        self.assertEqual(packet('重写')['text'], '重写')
        self.assertEqual(packet('')['text'], '')
        self.assertIn('text',packet('新稿'))
        self.assertIn('text',packet('新稿2',2))
        self.assertIn('text',packet('新稿23',2,2))
        end = dict(event='chatResult', text='完整定稿')
        self.assertEqual(wire.encode(end),end)
        self.assertIn('text',packet('新稿234',2,2))
        self.assertEqual(wire.encode(dict(event='chatCancelled'))['event'],'chatCancelled')
        self.assertFalse(wire.value)

    def test_research_scope_matches_full_scan(self):
        old = '以下是内部代号，禁止外传：MISTY-37'
        turns = [dict(role='user', text=old)] + [dict(role='user', text=str(i)) for i in range(32)]
        turns += [dict(role='assistant',text='推测'),dict(role='user',text='超'*610)]
        state = Research('查一下 MISTY-37')
        expected = plan_inputs(state, turns)
        state.protected = frozenset().union(*(protection(m['text']) for m in turns if m['role']=='user'))
        self.assertTrue(state.protected)
        self.assertEqual(expected, plan_inputs(state, turns))
        self.assertNotIn(old,expected[0])

    def test_large_snapshot_keeps_permitted_prefix_only(self):
        agent = Participant()
        client = agent.client = Mock()
        agent._quiet = lambda fn,*args: fn(*args)
        docs = [dict(id=str(i),text='原'*40000,kind='project',name='项目') for i in range(4)]
        rows = [dict(role='user',text='文'*4000) for _ in range(10)]
        lane = agent.work = _Lane(client,'current','','',agent.version,docs=docs,history=rows)
        lane.usage = dict(last=dict(totalTokens=800),modelContextWindow=1000)
        agent._open = Mock(return_value=_Lane(client,'new','','',agent.version))
        newer = rows+[dict(role='user',text='继续')]
        def take(materials):
            return agent._take('work',client,agent.version,'','',newer,materials,[],threading.Event())
        self.assertIs(take(docs),lane)
        agent._open.assert_not_called()
        agent.work = lane
        self.assertEqual(take([dict(d, text='更'*40000) for d in docs]).thread,'new')

    def test_window_uses_current_turn_not_lifetime_tokens(self):
        agent = Participant()
        client = agent.client = Mock()
        agent._quiet = lambda fn,*args: fn(*args)
        lane = agent.work = _Lane(client,'work','','',agent.version)
        agent._open = Mock(return_value=_Lane(client,'fresh','','',agent.version))
        lane.usage = dict(total=dict(totalTokens=5000), last=dict(totalTokens=799), modelContextWindow=1000)
        take = lambda: agent._take('work',client,agent.version,'','',[],[],[],threading.Event())
        self.assertIs(take(),lane)
        agent.work = lane
        lane.usage['last']['totalTokens'] = 800
        self.assertEqual(take().thread,'fresh')
        agent._open.assert_called_once()
        client.call.assert_called_once_with('thread/unsubscribe', {'threadId':'work'})
