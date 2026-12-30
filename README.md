# 成分知了 3.0

Windows 单路 AI 外呼与客户跟进工作台。用「任务中心」保存外呼计划，通过「AI 助手」绑定版本化文章和问答策略，在「跟进」核对收悉、成交及回拨事项。[使用说明](使用说明.md)

## 先做一次离线演练

在「设备设置」点「打开模拟客户工作台」，进入「任务中心」。程序预置到店提醒和随身杯介绍两个草稿。选择一个，点「预演与检查 → 预演开场 → 检查任务」，核对模拟名单后点「演练下一位」。现场使用虚构资料手动登记接通和同意，结束后可核对任务结果并安排跟进。独立演练无需手机、网络或密钥。

## 模块与数据

- `outreach.py` 管理任务、名单、执行进度、排期和批次归属。`article_runs.py` 将名单复核和排期写入同一 SQLite 事务，`auto_calls.py` 负责单路执行。快捷外呼也会形成可复盘的任务。
- `assistant_profiles.py` 管理助手和文章版本。助手仅从预设问题中选择开场与追问。主文章负责价格、预约时间、地址和客户专属字段，补充资料只支持能明确定位的普通问答。
- `crm.py` 管理客户档案、回拨提醒与人工复盘。联系人停联会取消未完成的跟进，清除通话内容会一并删除以该通话为来源的待办。
- 现有工作库启动时增建所需表和视图。正式工作台和独立模拟工作台使用不同目录，同一套件的不同版本默认共用正式数据目录。升级前请退出旧版本，并按现有备份流程保留原始资料。

计划日期和回拨时间用于提醒。启动、恢复或重试均需人工确认。当前版本不提供定时自动拨号、多线路或团队共享。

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

客户库使用本机 SQLite。可在启动前给当前 PowerShell 进程设置 `CALL_DESK_DATA`，指定独立的测试目录。独立演练在隔离数据目录中使用虚构客户和文章，本机即可试问。真实通话还需要可用的手机通话链路、已验证的双向音频端点。录音使用支持 DirectShow 的 FFmpeg。实时来话可用发行包内的普通话模型识别，也可选择北京百炼。事后云转写使用北京百炼，默认文字要点由客户单独授权的方舟模型提取。三星 S24 Ultra 的无线拨号、两路音频和真实电话验收步骤见使用说明的「连接手机」一节。

正式工作台默认使用火山 RTC 纯音频与北京火山方舟标准 API 的 DeepSeek‑V4.1‑Flash（模型 ID 为 `deepseek-v4-1-flash-261017`）。接通并登记本通授权后，电话端和 AI 端在临时房间双向传输音频。工作台按文章版本核对引用段落，在本机填入逐客字段。设备设置可选择本机或百炼来话识别，以及离线或 Fish 音色。

## 试用 Gemini 4 Live

在「设备设置 → 通话模型」选择 Google Gemini 4 Live。启动时可从 `GEMINI_API_KEY` 读取凭证，界面手填的 Gemini 密钥只在当前进程有效。保存模式后，在正式工作台的「模拟通话」选择虚构文章，勾选本次 Gemini 授权并接听。首次提交发言时建立会话。未勾选时，Gemini 模式下的模拟通话使用本机规则。独立演练工作台始终离线。

使用 [Gemini Live API](https://aistudio.google.com/docs/models/gemini-4-live) 的 `gemini-4-live`，通过 WebSocket 发送 16 kHz 单声道 PCM，接收 24 kHz PCM。正式通话使用本机 A/B 端点，先用本地语音征询同意。获准后才发送原始来话和文章模板，逐客字段由本机填入。回复按轮核对转写与文章，核对通过的普通答复使用模型语音，数字、价格、逐客字段及转写不一致的答复使用本机清禾播报。网络异常时暂停批次并提示人工接手。录音和事后分析单独授权，后者仍使用百炼和方舟。

测试 `python -B -m unittest test_gemini_live test_gemini_settings test_sim_call` 使用虚构资料、替身设备和本地回环 WebSocket。测试无需真实密钥，不会向 Google 发请求或操作手机。

正式版在「设备设置」保存后，会把 RTC、推理模型、数字人及音频端点设置写入「成分知了.exe」旁的 `成分知了配置.json`。将已配置的整个程序目录复制到机主自己的目标电脑即可携带这些设置。界面中填写的服务密钥以明文写入该文件。也可通过启动环境提供 `VOLC_RTC_APP_ID`、`VOLC_RTC_APP_KEY`、`ARK_API_KEY` 等值；仅来自环境的密钥不会因保存其他设置而被复制进文件。换机时，程序按设备全名、音频接口和方向重新匹配端点。客户库、通话记录和录音单独保存在 Windows 用户数据目录。首次打开已有的历史库时，工作台以只读方式读取原库，在同一数据目录创建文章工作库。之后的文章、客户许可和新通话写入工作库，原有通话可查阅和播放。

在「现场 → 开始无人值守」指定实际来电单位，可在单台已授权安卓手机上逐个处理本批检查通过、已获联系许可的客户。手机状态受支持时，工作台依据对应蜂窝呼叫的接通和释放事件推进。接通后使用本地语音征询本次同意，明确同意后才启动业务对话和选定的云处理。详情见[使用说明](使用说明.md)。

## 液态玻璃球

「现场」和「模拟通话」共用 13 套本地样式。WebGPU 渲染器、预设与缩略图来自 [Liquid Orb Editor](https://github.com/LerSent001/orb/tree/8d1736e1fc5b41a5037b524403f35b7952b038f0)，遵循 [MIT 许可](electron/renderer/orb/LICENSE)。工作台按通话状态控制动效，不启用编辑器或音频采集。窗口隐藏时暂停渲染，不支持 WebGPU 的设备使用内置预览图。

## 验证和打包

从同一虚拟环境在仓库根目录运行测试。媒体测试使用本机 FFmpeg 和合成音频，电话与云服务边界在回归测试中使用替身。

```powershell
python -B -m unittest discover -v
node --test electron/test-*.?js
```

构建 Windows x64 便携目录时，请先完成上述前端依赖安装与 `build:ui`，再运行以下命令。输出目标应为新目录。构建完成后，直接打开 `发布版\成分知了\成分知了.exe`，分发时保留整个目录。

```powershell
python -m pip install -r requirements-build.txt
python electron/prepare_voices.py
python -m PyInstaller --noconfirm --distpath dist --workpath build electron/engine.spec
npm.cmd --prefix electron run package:win -- ../dist/call-engine.exe
```

构建脚本只使用仓库内的 `electron/portable-settings.template.json` 写入公开发行配置。模板预置 RTC 纯音频和方舟 DeepSeek‑V4.1‑Flash，机主凭证、单位名称和音频设备名留空。构建前会校验模板内容。
