# 成分知了

Windows 单路电话工作台。操作员管理已同意接收营销电话的客户。可分别安排产品推荐或个性化客户通知。推荐电话在拨号前按客户需求匹配产品，通话中使用已发布且有效的产品答复。首页显示数字人动作、运行日志和当日通话结果。[使用说明](使用说明.md)

## 从源码运行

在 Windows 上准备 Python 3.12、Node.js 24 和 npm。在仓库根目录的 PowerShell 中执行以下命令。开发模式的 Electron 会从当前进程的 `PATH` 查找 `python`，请在已激活的虚拟环境中启动。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python electron/prepare_voices.py
npm.cmd --prefix electron ci
npm.cmd --prefix electron run build:ui
npm.cmd --prefix electron start
```

客户库使用本机 SQLite。可在启动前给当前 PowerShell 进程设置 `CALL_DESK_DATA`，指定独立的测试目录。产品匹配和文字问答预演均在本地运行。真实通话还需要可用的手机通话链路、已验证的双向音频端点。录音使用支持 DirectShow 的 FFmpeg。语音识别及通话后分析使用在设置页填写的北京百炼凭证。

「单通自动」使用 [OpenAI Agents SDK for TypeScript](https://github.com/openai/openai-agents-js) 判断客户这一轮的需求或问题，调用受限工具选择产品或话题。业务服务在本机查询当前客户可用的目录，复核版本、有效期和本次授权，再朗读审核原文。使用在线模式前，在设备设置填写 OpenAI 凭证并登记客户当次同意。产品手册中的「问答预演」仍可单独使用。通过设备设置打开的「模拟客户工作台」使用独立数据库、文字输入和 SDK 的模拟模型，无需连接真实手机。

## 验证和打包

从同一虚拟环境在仓库根目录运行测试。媒体测试使用本机 FFmpeg 和合成音频，电话与云服务边界在回归测试中使用替身。

```powershell
python -B -m unittest discover -v
```

构建 Windows x64 便携目录时，请先完成上述前端依赖安装与 `build:ui`，再运行以下命令。输出目标应为新目录。构建完成后，直接打开 `发布版\成分知了\成分知了.exe`，分发时保留整个目录。

```powershell
python -m pip install -r requirements-build.txt
python electron/prepare_voices.py
python -m PyInstaller --noconfirm --distpath dist --workpath build electron/engine.spec
npm.cmd --prefix electron run package:win -- ../dist/call-engine.exe
```
