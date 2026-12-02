# AI Avatar Voice Chat
A Windows desktop app that lets players talk to an AI through a VRChat avatar. Choose an OpenAI real-time voice, chat in Chinese, Japanese or English, and hold F8 to take over the avatar’s microphone. The app also works in desktop chat mode with VRChat closed.

一个 Windows 桌面语音插件，让玩家直接和 VRChat 里的 AI 角色交谈。支持中、日、英实时对话、自选模型和音色，以及按住 F8 人工接管麦克风。也可以关闭 VRChat，在桌面独立试聊。

## Getting started

On Windows with 64-bit Python 3.12, open PowerShell in the extracted project folder and run the following commands.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\start.cmd
```

1. Open **模型与角色** (Model & character). Enter your own OpenAI API key with access to the selected voice model. Live sessions use your API account and incur charges. Windows Credential Manager can remember the key locally.
2. Under **语音与设备** (Voice & devices), select **桌面试聊** for desktop chat. Choose a physical microphone and headphones, then click **开始对话** to start and **结束** to disconnect.
3. For VRChat, select **VRChat 角色**, select the AI account’s game process, and route the character output to the virtual microphone used by that account. With VoiceMeeter Banana, route the AUX input strip to B2, and choose VoiceMeeter Aux Output as the in-game microphone. Keep the game’s playback on headphones.
4. Set the takeover microphone to use F8 while the game is in the foreground. Enable optional monitoring to hear the character in your own headphones. The app hears the selected game process’s mixed audio. Speaker intent is inferred from conversation and can be ambiguous in a busy room.
5. To integrate another Python app, enable local OSC. See [the example](examples/osc_peer.py) for speech activity and gesture messages.

The current desktop interface is in Chinese. This version provides voice chat and a local Python integration for future avatar features.

[中文安装与接线说明](README.zh-CN.md)
