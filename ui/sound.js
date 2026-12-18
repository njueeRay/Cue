'use strict';

// 所有采集、播放和停采均由原生层执行。仅在收到 testEnded 后退出试音。
let audio = {}, timer = null, toneUntil = 0, beforeTest = '', stoppingTest = false;
const soundNames = {mic:'麦克风', system:'系统声音'};
function stopSound() {
  clearInterval(timer);
  audio = {};
  toneUntil = 0;
  $('channels').replaceChildren();
  $('diagnosis').replaceChildren();
  show('sound', false);
}
function initSound(value) {
  stopSound();
  if (value === 'text') return;
  $(phase === 'testing' ? 'testDock' : 'soundDock').append($('sound'));
  show('sound', true);
  for (const channel of value === 'both' ? ['system','mic'] : [value]) {
    const row = el('div', 'lane');
    const label = el('span');
    const meter = el('meter');
    meter.setAttribute('aria-label', soundNames[channel] + '电平');
    row.append(value === 'mic' ? '麦克风' : soundNames[channel], label, meter);
    $('channels').append(row);
    audio[channel] = {row, label, meter};
    setLane(channel, 'loading');
  }
  timer = setInterval(clock, 500);
}
function setLane(channel, state, message = '') {
  const lane = audio[channel];
  if (!lane) return;
  Object.assign(lane, {state, message, since:Date.now(), last:Date.now(), frame:Date.now(), heard:false, reference:false, recognized:0});
  lane.repair?.remove();
  lane.repair = null;
  lane.meter.value = 0;
  lane.row.title = message;
  clock();
}
function level(channel, value) {
  const lane = audio[channel];
  if (!lane || !['running','stall'].includes(lane.state)) return;
  if (lane.state === 'stall') setLane(channel, 'running');
  lane.frame = Date.now();
  lane.meter.value = Math.sqrt(Math.max(0, value));
  if (value > .041) {
    lane.reference = phase === 'testing' && lane.frame < toneUntil;
    if (!lane.reference) {
      lane.last = lane.frame;
      lane.heard = true;
    }
    clock();
  }
}
function heardTurn(channel) {
  if (audio[channel]) {
    audio[channel].recognized = Date.now();
    clock();
  }
}
function clock() {
  const now = Date.now();
  let ok = 0, reference = false;
  for (const [channel, lane] of Object.entries(audio)) {
    if (lane.state === 'running' && now - lane.frame > 8000) lane.state = 'stall';
    const running = lane.state === 'running';
    const failed = ['error','ended','stall'].includes(lane.state);
    const waiting = lane.state === 'connecting' && now - lane.last > 6000;
    const quiet = running && now - lane.last >= 8000;
    const recent = running && lane.heard && !quiet && !lane.reference;
    if (recent) ok++;
    if (lane.reference) reference = true;
    lane.row.className = 'lane ' + (failed ? 'error' : lane.state);
    const status = running ? lane.reference ? '测试音时段' : quiet ? '已连接 · 安静' :
      now - lane.recognized < 5000 ? '已识别' : recent && lane.recognized < lane.last-7000 && now-lane.since > 7000 && phase==='live' ? '有声未识别' : recent ? '有声音' : '已连接' :
      ({finished:'样例已播完', loading:'准备中', connecting:'连接中', ended:'已断开', error:'未连接', stall:'没有数据'})[lane.state] || lane.state;
    if (lane.label.textContent !== status) lane.label.textContent = status;
    const repair = failed || waiting || status==='有声未识别' || (quiet && phase === 'testing');
    if (!repair) {
      lane.repair?.remove();
      lane.repair = null;
    } else if (!lane.repair || lane.repair.dataset.state !== status) {
      lane.repair?.remove();
      const row = el('div', 'repair');
      row.dataset.state = status;
      const hint = channel === 'system' ? '请检查「仅录制系统音频」权限。' : '请检查麦克风权限和输入设备。';
      row.append(el('span', '', quiet ? soundNames[channel] + '安静，请确认有实际声音。' : soundNames[channel]+' · '+(lane.message || (status==='有声未识别'?'有声音但未识别，请确认转写语言。':hint))),
        button('系统设置', () => send('settings', {channel})));
      if (!waiting) row.append(button('重试', () => {
        setLane(channel, 'connecting');
        send('retry', {channel});
      }));
      if (phase === 'live' && channel==='system' && failed && scope==='tencent') {
        row.append(button('改用系统声音（含其他应用）', () => {
          scope = $('remote').value = 'system';
          soundNames.system = '系统声音';
          lane.row.firstChild.textContent = soundNames.system;
          lane.meter.setAttribute('aria-label','系统声音电平');
          setLane(channel,'connecting');
          renderLive();
          send('retry',{channel,scope});
        }));
      }
      if (phase === 'live') row.append(button('补录问题', () => compose('other')));
      lane.repair = row;
      $('diagnosis').append(row);
    }
  }
  if (phase === 'live') renderSource();
  if (phase !== 'testing') return;
  $('tone').disabled = stoppingTest || audio.system?.state !== 'running' || now < toneUntil;
  const count = Object.keys(audio).length;
  text('testSummary', stoppingTest ? '正在停止试音…' : reference ? '检测到测试时段的声音，请再播放实际内容。' :
    ok === count ? (count === 2 ? '两路都已收到声音。' : '已收到声音。') :
    ok ? '请检查另一路声音。' : '等待声音信号…');
}
function endTest() {
  if (phase !== 'testing' || stoppingTest) return;
  stoppingTest = true;
  $('endTest').disabled = true;
  clock();
  send('endTest');
}
function testEnded() {
  if (phase !== 'testing') return;
  phase = beforeTest;
  stopSound();
  layout();
  setupAudio();
}
