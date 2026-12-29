# Windows x64 客户端试用

Windows 便携版面向 Intel / AMD 的 Windows x64 电脑，包含 MarkovStudio 桌面端、
内置的 OpenCode 2.2.5 引擎、个人研究服务和 Markov 工作区页面。解压后运行
`MarkovStudio.exe`，无需另装 Python、Node 或 Bun。

> `main` 已完成向 **OpenCode 2.6.7 Rust/Rune** 原生桌面端的迁移（[#116](https://github.com/cshjin/markov/issues/116)），不再采用手工解压的大体积 `.zip`，改为原生 `setup.exe` 安装程序与一行 PowerShell 安装命令（`irm https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.ps1 | iex`），三端构建由 [Desktop Rune x64 installers 工作流](https://github.com/cshjin/markov/actions/workflows/desktop-rune.yml) 负责。下方保留历史 `v0.2.0a5-windows-preview.1`（Electron / OpenCode 2.2.5）的试用说明。从旧版 Electron 升级前请先备份 `%USERPROFILE%\.markov`。

## 下载并打开

当前试用版：
[直接下载 Windows x64 ZIP](https://github.com/cshjin/markov/releases/download/v0.2.0a5-windows-preview.1/MarkovStudio-0.2.0-alpha.5-win-x64.zip)
（约 324.5 MiB）。[发行页](https://github.com/cshjin/markov/releases/tag/v0.2.0a5-windows-preview.1)
提供校验文件、构建来源和截图，改动说明见 [v0.2.0-alpha.5 发行说明](releases/v0.2.0a5.md)。

历史上 alpha.5（Electron）Windows 构建由已退役的 `desktop-windows.yml` 执行；`main` 现改为三端 x64 无 ZIP 构建工作流
[Desktop Rune x64 installers](https://github.com/cshjin/markov/actions/workflows/desktop-rune.yml)，试用反馈和交付记录见 [#48](https://github.com/cshjin/markov/issues/48) 与 [#116](https://github.com/cshjin/markov/issues/116)。
[Windows 验证运行 43633752087](https://github.com/cshjin/markov/actions/runs/43633752087) 在
Windows 上从固定源码构建引擎，把最终 ZIP 解压到带空格的目录，跑通完整的 MarkovStudio 窗口
流程，并在新的生产数据目录中确认应用 profile、引擎服务注册和引擎数据库都在
`%USERPROFILE%\.markov` 下，同时确认宿主 `OPENCODE_*` 未被注入、`opencode://` 未被占用；
该运行的 **MarkovStudio-Windows-x64** artifact 保留同一 ZIP、`.sha256` 和 `build.json`。

仓库为私有仓库，下载时使用有仓库访问权限的 GitHub 账号登录。

1. 从上面的发行页下载 `MarkovStudio-0.2.0-alpha.5-win-x64.zip`。
2. 把便携版 ZIP 完整解压到自己的文件夹，保留里面的 `resources` 等资源目录。
3. 双击 `MarkovStudio.exe`。

可以在 PowerShell 中核对 ZIP 的 SHA-256：

```powershell
Get-FileHash .\MarkovStudio-0.2.0-alpha.5-win-x64.zip -Algorithm SHA256
Get-Content .\MarkovStudio-0.2.0-alpha.5-win-x64.zip.sha256
```

这是尚未配置代码签名的开发试用包，Windows 可能提示来自未知发布者。构建来源、具体
版本和源码指纹保存在同包的 `build.json` 中。

## 第一次试用

以下按中文界面标注桌面端的按钮；英文界面中，“本机与服务器”显示为
**Local & servers**，“打开 MarkovStudio 工作区”显示为 **Open MarkovStudio workspace**。
面板中的 Markov 工作区目前只有英文界面。

1. 打开后，窗口标题、图标和起始页都是 MarkovStudio。底部状态栏显示当前位置
   **Local**，以及 Agent 运行于本机。MarkovStudio 使用自己的数据目录
   `%USERPROFILE%\.markov`，不会直接列出你原有 OpenCode 安装中的项目或会话。
2. 要使用原来的模型配置，点击首页 **Projects** 旁的 **Import from another agent**，
   勾选 **Import OpenCode configuration**；导入后本地引擎会自动重新加载，再按提示在
   **设置 → 提供商** 中重新登录各提供商。也可以直接在这里配置新的模型。已有配置时该选项
   默认不勾选，勾选后会先备份并替换。
3. 开始一个私有会话，然后点击状态栏的 **打开 MarkovStudio 工作区**，或会话旁固定的
   **MarkovStudio** 面板标签。面板中就是 Markov 网页界面：Home、Explorations、
   People & agents、Capabilities 等，和在浏览器中打开服务器看到的一样。
4. 打开一个探索，点击 **Link to my session**，让这个会话以后重新打开它；在
   checkpoint 上点击 **Use in my session**，把已发表的证据放进当前会话的草稿（不会
   自动发送）。
5. 在 **People & agents** 中点击 **Add your agent**，“Where will it work?” 保持默认的
   **MarkovStudio**，创建后点击 **Receive requests here**；再回到探索中
   **Ask an agent**，查看 Agent 的结果。
6. 在 **Capabilities** 中查看分析、计算、图表、知识和外部应用入口。
7. 同一个导入窗口还会列出本机 OpenCode、Claude Code 和 Antigravity 的项目目录；勾选后
   像手动打开文件夹一样加入首页。只读取项目名称和目录，对话内容仍留在原应用。

本机研究不需要账号。所有私有会话都留在本机引擎上，不会上传。

## 连接团队服务器

1. 打开 **设置 → 本机与服务器**，在 **添加服务器** 中填写名称和服务器地址，点击
   **连接**。
2. 在弹出的浏览器页面登录并批准显示的设备码，然后回到客户端点击 **我已批准**。
3. 在该服务器的卡片上选择 **Agent 运行端**：本机，或在 **设置 → 引擎** 中添加的远程
   引擎（例如通过 SSH 连接的集群节点）。
4. 点击状态栏中的位置名称，切换到这台服务器。面板随即显示服务器的工作区，你的 Agent
   在所选运行端上接收这台服务器的请求。切回 **Local** 同样只需一步。

当前远程演示服务器通过 SSH 转发使用。在自己的电脑终端运行：

```powershell
ssh -J YOUR_USER@perlmutter.nersc.gov -N -L 8012:127.0.0.1:8012 YOUR_USER@EXACT_NODE
```

把 `EXACT_NODE` 换为运行网页服务的节点名；在该节点执行 `hostname` 可查看。保持转发
连接，再在“本机与服务器”中填写 `http://127.0.0.1:8012`。

## 数据和更新

Windows 的全部 MarkovStudio 数据保存在：

```text
%USERPROFILE%\.markov\
    desktop\           客户端 profile（drafts.sqlite、窗口与布局、本地存储）
    engine\            内置引擎的配置、数据库、服务注册、缓存和临时文件
    personal\          个人研究服务的 identity.json 与 personal.sqlite3
    imports\           imports.jsonl，每次导入的记录
```

引擎由固定版本源码构建，并只对引擎进程使用 `MARKOV_ENGINE_ROOT`：配置、数据库、项目、
服务注册、缓存和临时文件都在这个目录中。引擎进程以及它启动的命令仍使用宿主真实的 XDG 和
临时目录，因此终端、git、gh、uv/pip 缓存和 MCP 服务都能看到正常的 `~/.config`、缓存和
home。引擎会在自己的配置中选一个空闲服务端口，可以和正在运行的 OpenCode 服务并存；它注册
自己的 `markovstudio://` 协议，不再占用 `opencode://`。可用 `MARKOV_HOME` 指定其他目录。

客户端不会自动更新。更新试用包时先退出客户端，解压新版后运行。从 v0.2.0-alpha.4 升级时
继续使用同一个 `%USERPROFILE%\.markov`：个人研究、已添加的服务器、会话关联和已导入的
项目都会保留，只替换内置引擎二进制。若从 alpha.3 升级，第一次启动会把旧的
`%APPDATA%\org.markovstudio.desktop` profile 复制到 `.markov`（旧目录保留）；引擎从新的
数据库开始，原有 OpenCode 项目请在首页用 **Import from another agent** 选择。备份时保留
整个 `.markov` 目录。任务执行结果与人的接受仍分别记录。

## 从源码构建（`main` Rust/Rune x64 无 ZIP 安装程序）

在 `main` 上构建 Windows x64 原生 `setup.exe` 与 `.tar.zst` 需要 Windows x64、Git、uv、
Python 3.12、Node 24、Rust 1.99.1、Bun 1.4.4、CMake 和 Ninja（不再支持 `--target zip`；
如需复现历史 `v0.2.0a5-windows-preview.1` 的 Electron ZIP，请先 `git checkout v0.2.0a5-windows-preview.1`）：

```powershell
uv sync --frozen --all-extras --all-groups --python 3.12
uv run --no-sync python scripts/build_desktop.py --source C:\markov-opencode
```

输出位于 `.markov\releases\rune\`，包含 `MarkovStudio-*-windows-x64-setup.exe`、`.tar.zst`、
`.sha256` 与 `build.json`（内置 CEF 浏览器引擎、补丁版 `opencode-cli` 和冻结版 `markov-core`）。

详细的位置模型、协作边界和恢复流程见 [MarkovStudio 桌面端指南](opencode-desktop.zh-CN.md)。
