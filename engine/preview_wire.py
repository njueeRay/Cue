"""桌面增量协议。单写者在输出锁内调用，重连、修订和最终结果保留完整快照。"""


class PreviewWire:
    def __init__(self):
        self.key = None
        self.value = ''
        self.member = ('', '')

    def encode(self, msg):
        event = msg.get('event')
        if event in ('reset', 'ready'):
            self.member = ('', '')
        if event == 'roomReply':
            key = msg.get('sid'), msg['serial'], msg['id']
            if msg.get('status') == 'writing' and isinstance(msg.get('text'), str):
                old = self.member[1] if self.member[0] == key else ''
                self.member = key, msg['text']
                return self._delta(msg, old)
            if self.member[0] == key:
                self.member = ('', '')
            return msg
        if event in ('chatPending', 'chatResult', 'chatCancelled', 'chatFailed', 'reset', 'ready'):
            self.key, self.value = None, ''
        if event != 'chatPreview' or not isinstance(msg.get('text'), str):
            return msg
        key = (msg.get('sid'), msg['serial'])
        value = msg['text']
        old = self.value if self.key == key else ''
        self.key, self.value = key, value
        return self._delta(msg, old)

    @staticmethod
    def _delta(msg, old):
        value = msg['text']
        if not old or not value.startswith(old):
            return msg
        frame = msg.copy()
        del frame['text']
        frame['delta'] = value[len(old):]
        return frame
