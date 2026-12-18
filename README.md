![Cue · 从会前准备到现场应答](docs/brand/github-header.svg)

# Cue

Cue 是一个 macOS 实时上下文协作助手。带着资料开始讨论，开会时选中一句原话让 Cue 帮你回应，散会后在同一段对话里继续追问。

**源码公开 · 保留版权 · 暂未授予开源许可**　[权利说明](NOTICE.md) · [反馈与贡献](CONTRIBUTING.md) · [维护指南](docs/MAINTAINERS.md) · [图标](docs/brand/cue-icon.svg)

![合成示意图，选中发布计划的问题后，Cue 给出可直接讨论的建议](docs/brand/product-scene.svg)

## 第一次使用

1. **带上资料**　添加一份虚构的发布计划，输入「找出影响上线的两个条件」。可以先打字再添附件，也可以反过来。支持 TXT、Markdown、PDF、DOCX 和 PPTX，扫描件需要先提取文字。
2. **选一句来问**　点击「开始听」，选择需要的音源。也可以关闭两个音源，用文字补录「明天能全量发布吗？」。点击「回答这段」，或按 ⌃⌥空格回答最新问题。新转写继续进入对话，旧答仍可阅读。
3. **换个视角**　从「＋」邀请 AI 成员，只需写下职责。默认只看发给它的消息。要共享资料、后续转写或进行练习，请展开「共享与练习」并预览范围。点击输入区的成员名即可切换，多人与仅记录在收件人菜单的「更多」里。多人点名时，回答者只按职责处理本条消息，不会带入单独授权的资料、转写或历史。任一成员离场或暂停后都不会自动改投。切换后可在「＋」中找回未发送的成员草稿。停听后可以继续问「把已经确认的事和待验证的假设分开」。

## 资料会去哪里

- 启动时不录音。采集需要对应的 macOS 权限。系统声音可能包含其他应用，外放可能被麦克风再次拾取。音源标签不能证明发言人身份。请在参与者知情同意后开启采集。
- 语音在本机转写。请求回答时，相关文字、转写与授权的资料片段可能发送给 Codex，使用已登录账号的额度。检查检索范围后再授权外部查询。已经发出的内容无法撤回。
- 请用合成资料体验。历史保留取决于保存选项，公开反馈中请勿附带真实会话或诊断包。

## 开发环境

当前桌面目标为 Apple Silicon、macOS 15 及以上。维护者需准备 Xcode 命令行工具、Flutter 的 macOS 构建环境、uv、系统中文语音及已登录的 Codex CLI。版本和依赖见 [Flutter 清单](client/pubspec.yaml)、[Flutter 锁文件](client/pubspec.lock) 和 [Python 锁文件](requirements.lock)。

在仓库根目录准备可打包的 Python 环境并检查核心逻辑。

```sh
uv venv --managed-python --python 3.11 .venv
uv pip sync --python .venv/bin/python requirements.lock
make check-limits
.venv/bin/python -B -m unittest tests.test_context_privacy tests.test_capture07 tests.test_workspace07
```

构建时需要联网获取第三方依赖和语音模型。[下载脚本](scripts/prepare_asr.py) 会校验模型文件摘要。仓库不包含模型、账号或预编译安装包。

```sh
.venv/bin/python -B scripts/prepare_asr.py
make flutter-mac
```

构建脚本最后打印生成的应用路径。开发包使用本机签名，构建不会自动安装桌面入口。

## 双讲实验

如需复现离线对照，先完成上述模型准备，确保 macOS 已有 Tingting 语音。运行 `sh scripts/aec09_setup.sh` 在项目缓存构建 SpeexDSP 1.2.1，再运行 `.venv/bin/python -B -m scripts.aec09`。详见[合成方法与结果](docs/aec09.md)。实验不启用麦克风，桌面应用未启用该滤波器。

## 从哪里读代码

| 想了解 | 入口 |
| --- | --- |
| 主窗、紧凑窗与输入体验 | [Flutter 界面](client/lib/) |
| 音源采集与转写归属 | [macOS 采集](native/MCAudio.m) · [双路处理](engine/capture.py) |
| 同一对话如何延续 | [工作区](engine/workspace.py) · [成员共享](engine/room.py) |
| 请求、流式输出与运行时 | [Codex 连接](engine/codex_bridge.py) · [运行时](engine/codex_runtime.py) |
| 回归验证 | [核心测试](tests/) · [界面测试](client/test/) |
