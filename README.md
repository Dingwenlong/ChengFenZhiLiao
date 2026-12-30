# 成分知了 3.1

Windows 单路 AI 外呼与客户跟进工作台。用「任务中心」保存外呼计划，通过「AI 助手」绑定版本化文章和问答策略，在「跟进」核对收悉、成交及回拨事项。[使用说明](docs/使用说明.md)

## 先做一次离线演练

在「设备设置」点「打开模拟客户工作台」，进入「任务中心」。程序预置到店提醒和随身杯介绍两个草稿。选择一个，点「预演与检查 → 预演开场 → 检查任务」，核对模拟名单后点「演练下一位」。现场使用虚构资料手动登记接通和同意，结束后可核对任务结果并安排跟进。独立演练无需手机、网络或密钥。

## 项目结构与数据

桌面端通过本机标准输入输出与一个 Python 进程通信，每次只管理一台手机上的一通电话。所有外呼均需坐席明确发起。计划日期和回拨时间仅作提醒，不会到点自动拨号。

| 目录 | 职责 |
| --- | --- |
| `electron/` | Electron 主进程、React 界面、音频传输和桌面端测试 |
| `backend/app/` | 本机通信协议、应用装配、设置、客户与文章操作入口 |
| `backend/customers/` | 联系许可与依据、客户档案、跟进、人工复盘 |
| `backend/tasks/` | 任务、排期、拨前检查、逐客字段、异常拨号核实 |
| `backend/calls/` | 单通状态、批次执行、开场与末句授权、对话控制和人工接管 |
| `backend/dialogue/` | 文章版本、产品范围、价格有效性、问答与通知必播内容 |
| `backend/integrations/` | 安卓手机、音频设备、识别、合成、模型服务与 RTC |
| `backend/storage/` | SQLite、历史资料、录音归档、事后处理和受保护的设置 |
| `backend/simulation/` | 模拟客户和独立演练 |
| `tests/`、`scripts/`、`docs/` | 后台测试、构建脚本、操作说明和导入模板 |

启动路径为 `python -m backend`。服务只注册各模块显式提供的操作，界面还需通过 Electron 主进程的许可列表。客户资料和任务导入都默认待核实，只有登记适用范围和真实依据后才能进入对应的有效名单。任务与现场快捷入口共用启动、单通检查和排期事务。已提交但未确认结果的呼叫须先核实，不能直接恢复或重拨。

**升级前请先退出所有版本，并独立备份当前数据目录与录音。** 3.1 会对缺少明确用途的旧许可标记待核实，保留原依据、停联和历史记录。不同正式版本共用用户数据目录，不能交替操作新库。回退前保留新增数据与停联变更，在隔离环境的原绝对路径还原升级前副本供旧版核对（旧录音使用绝对路径），避免覆盖新记录。正式与独立演练使用不同目录。

## 从源码运行

在 Windows 上准备 Python 3.12、Node.js 24 和 npm。在仓库根目录的 PowerShell 中执行以下命令。开发模式的 Electron 会从当前进程的 `PATH` 查找 `python`，请在已激活的虚拟环境中启动。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python scripts/prepare_voices.py
npm.cmd --prefix electron ci
npm.cmd --prefix electron run build:ui
npm.cmd --prefix electron start
```

客户库使用本机 SQLite。可在启动前给当前 PowerShell 进程设置 `CALL_DESK_DATA`，指定独立的测试目录。独立演练在隔离数据目录中使用虚构客户和文章，本机即可试问。真实通话还需要可用的手机通话链路、已验证的双向音频端点。录音使用支持 DirectShow 的 FFmpeg。实时来话可用发行包内的普通话模型识别，也可选择北京百炼。事后云转写使用北京百炼，默认文字要点由客户单独授权的方舟模型提取。三星 S24 Ultra 的无线拨号、两路音频和真实电话验收步骤见使用说明的「连接手机」一节。

正式工作台默认使用火山 RTC 纯音频与北京火山方舟标准 API 的 DeepSeek‑V4.1‑Flash（模型 ID 为 `deepseek-v4-1-flash-261017`）。接通并登记本通授权后，电话端和 AI 端在临时房间双向传输音频。工作台按文章版本核对引用段落，在本机填入逐客字段。设备设置可选择本机或百炼来话识别，以及离线或 Fish 音色。

## 试用 Gemini 4 Live

在「设备设置 → 通话模型」选择 Google Gemini 4 Live。启动时可从 `GEMINI_API_KEY` 读取凭证，界面手填的 Gemini 密钥只在当前进程有效。保存模式后，在正式工作台的「模拟通话」选择虚构文章，勾选本次 Gemini 授权并接听。首次提交发言时建立会话。未勾选时，Gemini 模式下的模拟通话使用本机规则。独立演练工作台始终离线。

使用 [Gemini Live API](https://aistudio.google.com/docs/models/gemini-4-live) 的 `gemini-4-live`，通过 WebSocket 发送 16 kHz 单声道 PCM，接收 24 kHz PCM。正式通话使用本机 A/B 端点，先用本地语音征询同意。获准后才发送原始来话和文章模板，逐客字段由本机填入。回复按轮核对转写与文章，核对通过的普通答复使用模型语音，数字、价格、逐客字段及转写不一致的答复使用本机清禾播报。网络异常时暂停批次并提示人工接手。录音和事后分析单独授权，后者仍使用百炼和方舟。

测试 `python -B -m unittest tests.test_gemini_live tests.test_gemini_settings tests.test_sim_call` 使用虚构资料、替身设备和本地回环 WebSocket。测试无需真实密钥，不会向 Google 发请求或操作手机。

普通设置保存在程序旁的 `成分知了配置.json`。Windows 会使用当前用户的 [DPAPI](https://learn.microsoft.com/zh-cn/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata) 保护主动保存的服务密钥。更换电脑或用户后需重新填写。旧版明文配置重新保存后才会升级。Gemini 界面密钥仅本次有效。直接从环境读取的密钥不会写入配置。换机后按设备名、音频接口和方向重新匹配端点。客户库、通话记录和录音单独保存在 Windows 用户数据目录。首次打开已有的历史库时，工作台以只读方式读取原库，在同一数据目录创建文章工作库。之后的文章、客户许可和新通话写入工作库，原有通话可查阅和播放。

在「现场 → 开始无人值守」指定实际来电单位，可在单台已授权安卓手机上逐个处理本批检查通过、已获联系许可的客户。手机状态受支持时，工作台依据对应蜂窝呼叫的接通和释放事件推进。接通后使用本地语音征询本次同意，明确同意后才启动业务对话和选定的云处理。详情见[使用说明](docs/使用说明.md)。

## 液态玻璃球

「现场」和「模拟通话」共用 13 套本地样式。WebGPU 渲染器、预设与缩略图来自 [Liquid Orb Editor](https://github.com/LerSent001/orb/tree/8d1736e1fc5b41a5037b524403f35b7952b038f0)，遵循 [MIT 许可](electron/renderer/orb/LICENSE)。工作台按通话状态控制动效，不启用编辑器或音频采集。窗口隐藏时暂停渲染，不支持 WebGPU 的设备使用内置预览图。

## 验证和打包

从仓库根目录启动测试。媒体测试使用本机 FFmpeg 和合成音频。通话测试使用虚构名单、临时数据库和替身设备，RTC 回环测试在本机运行。要覆盖本地音色，先准备语音模型。

```powershell
$env:PYTHONUTF8 = "1"
python -B -m unittest discover -s tests -t . -v
$tests = Get-ChildItem -LiteralPath electron/tests -Filter 'test-*.cjs' -File
node.exe --test $tests.FullName
```

在干净检出的 Windows x64 源码上构建。需要 Python 3.12、Node.js 24、npm、Git 和 .NET Framework 4 的 C# 编译器。仅发布已提交源码，旧发行目录不会被覆盖。

```powershell
python -m pip install -r requirements-build.txt
npm.cmd --prefix electron ci
python scripts/release.py
```

也可运行 `npm.cmd --prefix electron run package:win`。离线模型构建使用 `--archive` 和 `--asr-archive` 指定官方压缩包路径，校验值与在线构建相同。使用 `--output` 选择另一个输出根目录。脚本会生成语音资源、编译页面、打包引擎、编译启动器、核对版本与提交号，最后一次性发布完整目录。公开设置只从仓库内的空凭证模板产生。

分发整个 `发布版/3.1.0/`，入口为 `成分知了.exe`。启动前核对内嵌提交号及 `resources/release.json` 中的界面、引擎和语音资源校验值。构建脚本不支持只替换界面。清单用于发现版本混用和不完整复制，不提供发行者签名。
