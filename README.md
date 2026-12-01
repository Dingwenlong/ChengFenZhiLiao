# 成分知了

Windows 单路电话工作台。操作员管理已同意接收营销电话的客户。可分别安排产品推荐或个性化客户通知。推荐电话在拨号前按客户需求匹配产品，通话中使用已发布且有效的产品答复。支持坐席逐通操作，也可显式启动今天的单路 ADB 无人值守批次。首页显示数字人动作、运行日志和当日通话结果。[使用说明](使用说明.md)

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

客户库使用本机 SQLite。可在启动前给当前 PowerShell 进程设置 `CALL_DESK_DATA`，指定独立的测试目录。产品匹配和文字问答预演均在本地运行。真实通话还需要可用的手机通话链路、已验证的双向音频端点。录音使用支持 DirectShow 的 FFmpeg。实时来话可用发行包内的普通话模型识别，也可选择北京百炼。事后云转写使用北京百炼，默认文字要点由客户单独授权的方舟模型提取。三星 S24 Ultra 的无线拨号、两路音频和真实电话验收步骤见使用说明第 3 节。

正式工作台默认使用火山 RTC 纯音频与北京火山方舟标准 API 的 DeepSeek‑V4.1‑Flash（模型 ID 为 `deepseek-v4-1-flash-261017`）。接通并登记本通授权后，电话端和 AI 端在临时房间双向传输音频。本机可以完成识别与合成，Agents SDK 调用选定的文字模型识别产品需求和审核话题。播报原文、版本、有效期和适用客户由本机再次核对。通知按本事项审核正文与问答执行。独立模拟窗口继续使用本机音频和离线模拟模型。

正式版在「设备设置」保存后，会把 RTC、推理模型、数字人及音频端点设置写入「成分知了.exe」旁的 `成分知了配置.json`。将已配置的整个程序目录复制到机主自己的目标电脑即可携带这些设置。界面中填写的服务密钥以明文写入该文件。也可通过启动环境提供 `VOLC_RTC_APP_ID`、`VOLC_RTC_APP_KEY`、`ARK_API_KEY` 等值；仅来自环境的密钥不会因保存其他设置而被复制进文件。换机时，程序按设备全名、音频接口和方向重新匹配端点。客户库、通话记录和录音单独保存在 Windows 用户数据目录。

在「现场 → 开始无人值守」指定实际来电单位，可在单台已授权安卓手机上逐个处理本批已排期、已获联系许可的任务。手机状态受支持时，工作台依据对应蜂窝呼叫的接通和释放事件推进。接通后使用本地语音征询本次同意，明确同意后才启动业务对话和选定的云处理。详情见[使用说明](使用说明.md)。

## 验证和打包

从同一虚拟环境在仓库根目录运行测试。媒体测试使用本机 FFmpeg 和合成音频，电话与云服务边界在回归测试中使用替身。

```powershell
python -B -m unittest discover -v
node --test electron/test-agents-worker.mjs electron/test-rtc-audio.cjs
```

构建 Windows x64 便携目录时，请先完成上述前端依赖安装与 `build:ui`，再运行以下命令。输出目标应为新目录。构建完成后，直接打开 `发布版\成分知了\成分知了.exe`，分发时保留整个目录。

```powershell
python -m pip install -r requirements-build.txt
python electron/prepare_voices.py
python -m PyInstaller --noconfirm --distpath dist --workpath build electron/engine.spec
npm.cmd --prefix electron run package:win -- ../dist/call-engine.exe
```

构建脚本只使用仓库内的 `electron/portable-settings.template.json` 写入公开发行配置。模板预置 RTC 纯音频和方舟 DeepSeek‑V4.1‑Flash，机主凭证、单位名称和音频设备名留空。构建前会校验模板内容。
