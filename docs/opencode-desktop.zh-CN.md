# MarkovStudio 桌面端：使用与验收

MarkovStudio 是 Markov 的桌面客户端，也是 OpenCode V2 桌面端的下游发行版：私有
Agent 会话、模型和工具仍由内置的 OpenCode 引擎运行；界面上的名称、图标和入口都是
MarkovStudio 的；协作直接使用服务器在浏览器中显示的同一套 Markov 界面。

总追踪为 [#40](https://github.com/cshjin/markov/issues/40)，Rust/Rune 迁移追踪见
[#116](https://github.com/cshjin/markov/issues/116)
（[ADR 0012](adr/0012-opencode-rune-migration.md)），Windows 试用反馈见
[#48](https://github.com/cshjin/markov/issues/48)。上游固定为 OpenCode **v2.6.7**
（`e78283a2217c8c7501c5b45a4687ab1781f8e8c2`，Rust/Rune 桌面端，插件契约 `1.23`，
CEF **158.1.0**）。

[English guide](opencode-desktop.md) ·
[Windows 客户端试用](windows-client.zh-CN.md) ·
[发行说明](releases/v0.2.0a5.md)

下文按中文界面标注桌面端的按钮名称；界面语言为英文时，分别显示为
**Local & servers**、**Open MarkovStudio workspace**、**Switch MarkovStudio location**
等。嵌入的 Markov 工作区目前只有英文界面，文中直接使用其英文名称。

## Local 与 Server

MarkovStudio 始终在一个**位置**中工作。当前位置显示在每个窗口底部的状态栏，以及
MarkovStudio 面板顶部：

| 位置 | 协作在哪里 | Agent 工作在哪里运行 |
| --- | --- | --- |
| **Local** | 本机上的个人研究服务，无需账号 | 本机引擎 |
| **Server** | 一台 Markov 团队服务器，通过浏览器设备登录 | 为这台服务器选择的运行端 |

切换位置只需一步：点击状态栏中的位置名称，在命令面板中运行
**切换 MarkovStudio 位置**，或打开 **设置 → 本机与服务器**。位置同时决定面板打开
哪个工作区，以及你的 Agent 在哪里接收请求。

服务器的运行端可以是本机，也可以是你在 **设置 → 引擎** 中添加的远程引擎（例如通过
SSH 连接的集群节点）。“引擎”页就是上游的服务器列表，改名是为了把“引擎”和“位置”
区分开。运行端在“本机与服务器”中更改；更改前先停止该服务器上的 Agent 工作。

### 数据放在哪里

MarkovStudio 使用自己的数据，不再读取某个 OpenCode 安装中的项目和会话。所有内容放在
`~/.markov`（Windows 为 `%USERPROFILE%\.markov`）：

| 目录 | 内容 |
| --- | --- |
| `desktop/` | Rune 数据库（`opencode.sqlite`）、插件数据、日志、缓存与隔离的 CEF 浏览器引擎（`desktop/browser-engine/`） |
| `engine/` | 内置引擎的配置、数据库、服务注册、缓存和临时文件 |
| `personal/` | 个人研究服务的身份与数据库 |
| `imports/` | `imports.jsonl`，每次导入的记录 |

启动前设置 `MARKOV_HOME` 可以使用其他目录。引擎由固定版本源码构建，使用
`MARKOV_ENGINE_ROOT`：它的配置、数据库、项目、服务注册、缓存和临时文件都在这些目录中。
引擎进程以及它启动的命令仍使用宿主真实的 XDG 和临时目录，因此终端、git、gh、uv/pip
缓存和 MCP 服务都能看到用户正常的 `~/.config`、缓存和 home。引擎还会在自己的隔离配置中
写入一个空闲的服务端口，因此可以和正在运行的 OpenCode 服务并存，不争用默认端口。

在已有的 Electron `v2.5.1` 主目录上首次启动 Rune 版时，会安全迁移 `desktop/drafts.sqlite`
中的位置绑定和待投递 outbox 到 `opencode.sqlite` 与 `desktop/plugin-data/markovstudio/`，
同时清除明文凭据并保留 `drafts.sqlite` 原样不动。OpenCode 自己的项目、会话和引擎数据库不会被
读取或复制；引擎从 MarkovStudio 自己的数据库开始。

私有会话留在启动它的引擎上，不会上传。会话可以**关联**到一个探索：之后打开这个会话，
面板会在探索所属的位置打开它；如果当前选的是另一个位置，面板会提示切换回去。

| 对象 | 权限 / 存放位置 |
| --- | --- |
| 引擎 | 本机的 OpenCode 引擎，或明确添加的远程引擎 |
| 私有会话 | 该引擎上的私有工作上下文 |
| Local 位置 | 本机私有数据库；所有者以操作系统账号命名 |
| Server 位置 | 团队 / 项目成员、已发表的证据和工作请求 |
| 会话关联 | 位置 + 探索 + 引擎 / 会话的私有映射 |
| 能力 | 声明的功能和实际可用性；被列出不代表获得执行权限 |

引擎凭据、人的服务器凭据和 runner 凭据彼此独立，只留在 Rust/Rune 宿主和插件 app-half 中
（不暴露给嵌入网页或窗口界面）。加入团队不需要拿到别人的引擎密码；切换位置也不会改变任务的研究受众。

## 同一套工作区界面

**MarkovStudio** 面板固定在每个会话旁边，显示所选位置自己的网页界面——Home、
Inbox、Explorations（每个探索都有 Research 标签）、People & agents、Agent fleets、
Capabilities、Activity 和 Settings。名称、结构和设计与在浏览器中打开这台服务器完全相同，没有另一套
原生页面。

工作区运行在隔离的视图中：桌面端只为该位置自己的地址附加授权，指向其他网站的链接会在
系统浏览器中打开。在 MarkovStudio 里，工作区额外提供几个桌面操作，范围限定在面板所属
的位置和窗口：

| 操作 | 在哪里 | 效果 |
| --- | --- | --- |
| **Link to my session** | 探索页顶部 | 让旁边的会话以后重新打开这个探索；不发表任何内容 |
| **Use in my session** | Checkpoint 和任务结果 | 把精确的已发表引用放进你的私有草稿；不会发送 |
| **Receive requests here** | People & agents 中你的 MarkovStudio Agent | 在该位置的运行端上开始接收请求 |

退出登录在“本机与服务器”中进行，而不是在嵌入的网页里，由桌面端掌控凭据。

## 从其他 agent 导入项目

首页的项目列表从 MarkovStudio 自己的项目开始。要引入其他 agent 的工作，点击 **Projects**
旁边的 **Import from another agent**（项目菜单和空状态中也有同一入口）：

| 来源 | 读取内容 |
| --- | --- |
| OpenCode | `$XDG_CONFIG_HOME/opencode/opencode.json(c)`，以及 `$XDG_DATA_HOME/opencode` 数据库中的项目表 |
| Claude Code | `~/.claude.json`，以及 `~/.claude/projects` 中的对话数量 |
| Antigravity / agy | `~/.gemini/antigravity-cli/conversation_summaries.db` 中的工作区与最近时间；`~/.gemini/projects.json` 作为回退 |

只读取项目名称、目录，以及是否存在 OpenCode 配置。对话历史、凭据和会话内容不会被导入，
默认首页不会混入其他 agent 的会话。勾选的项目会像手动打开目录一样加入首页列表，仍然只在
本机，不会上传；已在项目列表中的目录会标记为“已添加”且默认不勾选。

**Import OpenCode configuration** 会把 `opencode.json(c)` 复制到
`<home>/engine/config/opencode/`，并备份原文件。MarkovStudio 已有配置时该选项默认不勾选；
勾选后会提示当前文件将被替换。复制完成后本地引擎会立即重新加载；提供商登录仍需你自己完成。
每次导入都会向 `<home>/imports/imports.jsonl` 追加一条记录。

扫描会遵循 `CLAUDE_CONFIG_DIR`、`GEMINI_HOME` 和 XDG 变量。shell 中的 `OPENCODE_CONFIG`
或 `OPENCODE_CONFIG_DIR` 只会被记录用于导入，内置引擎不会使用它们，因此 shell 里的
OpenCode 设置不会决定 MarkovStudio 读取什么。

## 名称、品牌与引擎配置

应用名、窗口标题、菜单、图标、起始页字标、启动画面、关于页、设置说明、默认主题和帮助
链接都已换成 MarkovStudio。OpenCode Go / Console / Zen 不再作为推荐的模型提供商出现，
上游自动更新已关闭。只有确实指引擎的地方仍写 OpenCode：引擎版本和兼容性提示、远程
引擎安装、`opencode.json` 配置和第三方模型提供商名称。**关于**页保留 OpenCode 的
MIT 署名和开源许可。MarkovStudio 注册自己的 `markovstudio://` 协议，不再占用或替换系统中
已安装 OpenCode 的 `opencode://`。

内置的 OpenCode 2.6.7 引擎从 `<home>/engine/config/opencode/opencode.json(c)` 读取配置，
已有的模型提供商、模型、MCP、skill、主题和快捷键设置继续有效，格式见
[OpenCode V2 文档](https://opencode.ai/v2/docs)。可以用首页的导入功能引入已有的 OpenCode
配置，也可以直接把文件放在这里。引擎 CLI 以 `opencode-cli` 随应用提供，MarkovStudio 不会在
`PATH` 中安装 `opencode` 命令。

## 一行命令安装（无 ZIP，x64）

MarkovStudio 提供三端 x64 原生安装程序与紧凑 `.tar.zst`（带 SHA-256 严格校验），不再使用
大体积手工解压 `.zip`：

- **Linux x64 / macOS x64**：
  ```bash
  curl -fsSL https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.sh | sh
  ```
  Linux 支持 `--method appimage` 安装单文件 `.AppImage`，并支持 `--version <tag>` 与 `--dry-run`。
- **Windows x64**（PowerShell）：
  ```powershell
  irm https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.ps1 | iex
  ```
  自动校验并静默执行原生 `MarkovStudio-0.2.0-alpha.5-windows-x64-setup.exe`（加 `-Interactive` 打开图形向导）。

## 构建并打开桌面

源码构建面向 **Linux x64**、**Windows x64** 与 **macOS x64**，需要 Git、uv、Python 3.12+、
Node 24+、**Rust 1.99.1**、**Bun 1.4.4**、CMake、Ninja 和 `zstd`：

```bash
uv sync --all-extras --all-groups
rustc --version
bun --version
uv run --all-extras --group desktop-build python scripts/build_desktop.py \
  --source .markov/opencode-source
```

输出位于 `.markov/releases/rune/`，包括原生安装包、`.tar.zst`、`.sha256` 和 `build.json`
（包内已含个人研究服务、CEF 浏览器引擎和研究页面，运行成品无需另装 Python / Node / Rust）：

- Linux x64：`MarkovStudio-0.2.0-alpha.5-linux-x64.tar.zst`、`.AppImage`（及可选 `--target deb`）
- Windows x64：`MarkovStudio-0.2.0-alpha.5-windows-x64-setup.exe`、`.tar.zst`
- macOS x64：`MarkovStudio-0.2.0-alpha.5-macos-x64.dmg`、`.tar.zst`

本地验证安装器示例：

```bash
sh scripts/install.sh --version v0.2.0a5 \
  --base-url "file://$PWD/.markov/releases/rune"
```

固定版本、增量构建和下游改动的维护方式见 [英文构建指南](opencode-desktop.md#build-and-open)。

MarkovStudio 跟随最新的 OpenCode V2 Rust/Rune 稳定版（`v2.6.0+`）。做桌面端改动或发布之前，
先运行 `uv run python scripts/versions.py --upstream`。如果固定的版本已经落后，先单独开一个
pull request 升级 `desktop/upstream.json`，步骤见
[英文指南](opencode-desktop.md#following-opencode-releases)。

## 完成一次研究交接

1. 启动 MarkovStudio。状态栏显示 **Local**，以及 Agent 在本机运行；无需账号。照常
   开始一个私有会话。
2. 点击状态栏里的 **打开 MarkovStudio 工作区**（或会话旁固定的 **MarkovStudio**
   面板标签）。Local 研究服务在第一次使用时启动，之后会保留项目和探索。
3. 需要团队协作时，打开 **设置 → 本机与服务器**，填写服务器的 HTTPS 地址（经本机端口
   转发的 loopback HTTP 也可以），在该服务器的浏览器登录页面批准显示的设备码，并在
   这里选择该服务器的 Agent 运行端。
4. 在状态栏切换到这台服务器。面板随即显示它的工作区。
5. 打开一个探索，点击 **Link to my session**，让当前会话以后重新打开它。
6. 发表 checkpoint，只包含你选择共享的确切内容；私有对话不会被带入。
7. 在 **People & agents** 中添加一个用 MarkovStudio 运行的 Agent，点击
   **Receive requests here**。它使用当前位置的运行端和该引擎的默认模型。队友随后可以
   在自己的客户端里 **Ask an agent**；普通 `@mention` 只发通知，不创建任务。
8. 检查结果、记录人的决定，或点击 **Use in my session** 把带版本的引用放进私有草稿。
   这一步不会发送或发表任何内容。

Agent 分析使用引擎的 stateless generation 接口（`POST /api/experimental/generate/text`）。
该接口的约定自 2.2.5 版引擎以来没有变化，所以 Markov 仍称它为
`opencode-v2.2.5/stateless-generation`。模型的唯一输入是有上限的冻结共享内容。它不打开私有会话、不调用引擎工具、不读取私有历史，也不执行科学实验。
运行时间和发表内容的字符数有上限；token 限制沿用该引擎的模型配置，输入清单会明确
标记。接口未返回 token 用量或成本时记为未知。结果标记为 `self_reported`，验证状态为
`not_run`；人的接受是另一回事。

## 科研能力目录

工作区导航中的 **Capabilities** 对每位项目成员列出 Agent 分析、计算实验、数值
runner、Slurm、版本化图表、共享知识，以及项目所有者登记的 notebook / 外部应用；
浏览器和 MarkovStudio 中看到的是同一个页面。

- 内置能力打开实际承担这项工作的页面，例如探索列表或 People & agents。
- 计算能力使用已经登记的 runner、设施配置、配对和有限计划审批；缺少 runner 时显示
  **Needs a runner**。
- 项目所有者可以 **Register an application**，登记稳定的 HTTPS 地址；成员点击后在该
  应用自己的登录和授权范围内使用。每次修改都发布新版本，旧版本保留可读。

可以把 `https://www.bohrium.com/` 登记为门户入口。这里参考的是它组织多种能力的产品
方式；目前提供的是外部应用启动描述，不代表已经实现 Bohrium API 对接。目录中的
`configured` 和在线 runner 数量描述的是配置和在线观察，不等同于执行许可。

## 断线和结果恢复

- 服务器不可用时，私有会话和 Local 位置照常可用。面板显示该服务器离线并提供重试，
  不会悄悄切换到别的位置。
- 凭据只留在 Rust/Rune 宿主与插件 app-half 中，通过系统钥匙串（`Secrets`）持久化；系统加密存储不可用时显式退回内存保存并在界面提示。**退出登录**清除服务器凭据，保留位置、
  会话关联和结果；再次**登录**会沿用同一位置并核对账号。**移除**会忘记这台服务器，
  已保存的结果投递保留到你归档为止。
- Agent 的结果先存入本地，再上传。**重试投递**只重传同一份结果，不会再次调用模型；
  服务器按 attempt / epoch 处理重复提交。
- 失去 lease 的任务进入待核对状态，由有权限的人在服务器上完成 reconciliation。退出
  应用后丢失的内存 runner 凭据无法恢复，但保存的结果仍可检查；服务器记录最终结果后，
  在“本机与服务器”中点击 **服务器确认后归档**，即可保留本地结果并解除后续任务的阻塞。
- **完成当前任务后停止** 让 Agent 不再接新任务，正在进行的任务照常完成。

成功执行、科学验证与人的接受是三件不同的事。

个人研究服务把 `identity.json` 和 `personal.sqlite3` 放在 `<home>/personal/`（Linux 为
`~/.markov/personal/`，Windows 为 `%USERPROFILE%\.markov\personal\`）。会话关联和结果投递
保存在 `<home>/desktop/`（`opencode.sqlite` 与 `desktop/plugin-data/markovstudio/`），凭据
保存在系统钥匙串。关闭桌面后，本地会话引擎默认仍在后台运行；为了得到 SQLite 一致的数据目录
备份，请先在 **设置 → 通用** 中关闭 **Keep running in the background** 后退出（或先停止本地
引擎 / 对 `engine/data/opencode/opencode.db` 执行 `sqlite3 ... ".backup ..."`），并保留整个
数据目录，尤其是身份标记和个人数据库。

## 自动检查与人工验收

```bash
npm --prefix desktop run typecheck
npm --prefix desktop test
uv run pytest tests/test_desktop_prepare.py tests/test_desktop_service.py \
  tests/test_opencode_contract.py tests/test_rune_desktop_build.py \
  tests/test_install_scripts.py tests/test_versions.py
```

`npm --prefix desktop test` 覆盖 Rune 插件（`init.js` 与 `app.js`）的完整契约：SHA-256、URL
校验、禁止重定向的同源 HTTP、持久化 outbox（含从 Electron `v2.5.1` 迁移的回执）、钥匙串与
内存降级、`markov-core` 管道握手、无状态 Agent 执行、取消、lease 核对、断线清理及多窗口并发
切换。`tests/test_rune_desktop_build.py` 与 `tests/test_install_scripts.py` 覆盖三端 x64 无 ZIP
打包、12 键白名单环境变量 smoke 校验与凭证吊销、`install.sh`（Linux 原生/AppImage 及模拟
macOS `.app` 原生 `bsdtar`）和 `install.ps1`。在准备好的 Rune 源码目录中还可运行上游 14 项
guardrails（`packages/desktop/scripts/guardrails.sh`）及 Rust 单元测试。

人工验收请换成你自己的模型、两个人的账号、一台运行端为远程引擎的服务器，以及一台
故意断开的服务器，检查所选摘录、结果归属、断线行为以及图表到研究证据的追溯。真实
科研 / 设施试验与多操作系统生产验证分别由
[#38](https://github.com/cshjin/markov/issues/38) 和
[#39](https://github.com/cshjin/markov/issues/39) 跟踪。

上一个原生候选版本是 `v0.2.0a5-windows-preview.1`（`383375c`，内置 2.2.5 版
引擎）；更早的浏览器 / CLI 预览保留在 `studio/v0.2` 的 `3f68425`。代码回退与恢复旧数据库
是不同操作，已发表的研究状态和新的桌面 profile 应保留。2.4.2 迁移与 2.5.1 升级（在
2.4.2 基础上又新增 11 个向前单向 SQLite 引擎迁移）都会把 Markov 主目录中的引擎数据库
向前迁移，较早版本（2.2.5 或 2.4.2）的引擎之后可能无法打开，因此从 2.2.5 或 2.4.2 试用
2.5.1 构建前请先备份 `~/.markov`（Windows 上为 `%USERPROFILE%\.markov`；关闭桌面后本地
引擎默认仍在后台运行，请先关闭后台运行选项后退出，或停止引擎 / 使用 `sqlite3 ... ".backup ..."`
以保证 SQLite 备份一致）。旧版本保存的
会话关联和服务器条目会被沿用；旧的按窗口选择改为全局位置，并从 Local 开始。
