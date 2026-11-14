# Windows x64 客户端试用

Windows 便携版面向 Intel / AMD 的 Windows x64 电脑，包含 MarkovStudio 桌面端、
内置的 OpenCode 2.2.5 引擎、个人研究服务和 Markov 工作区页面。解压后运行
`MarkovStudio.exe`，无需另装 Python、Node 或 Bun。

## 下载并打开

当前试用版：
[直接下载 Windows x64 ZIP](https://github.com/cshjin/markov/releases/download/v0.2.0a3-windows-preview.1/MarkovStudio-0.2.0-alpha.3-win-x64.zip)
（约 349 MiB）。[发行页](https://github.com/cshjin/markov/releases/tag/v0.2.0a3-windows-preview.1)
提供校验文件、构建来源和截图，改动说明见 [v0.2.0-alpha.3 发行说明](releases/v0.2.0a3.md)。

Windows 构建和原生窗口检查由
[Windows desktop preview 工作流](https://github.com/cshjin/markov/actions/workflows/desktop-windows.yml)
执行，试用反馈和交付记录见 [#48](https://github.com/cshjin/markov/issues/48)。
[Windows 验证运行 43568833150](https://github.com/cshjin/markov/actions/runs/43568833150)
从最终 ZIP 解压到带空格的目录，跑通了完整的 MarkovStudio 窗口流程；该运行的
**MarkovStudio-Windows-x64** artifact 保留了同一 ZIP、`.sha256` 和 `build.json`。

仓库为私有仓库，下载时使用有仓库访问权限的 GitHub 账号登录。

1. 从上面的发行页下载 `MarkovStudio-0.2.0-alpha.3-win-x64.zip`。
2. 把便携版 ZIP 完整解压到自己的文件夹，保留里面的 `resources` 等资源目录。
3. 双击 `MarkovStudio.exe`。

可以在 PowerShell 中核对 ZIP 的 SHA-256：

```powershell
Get-FileHash .\MarkovStudio-0.2.0-alpha.3-win-x64.zip -Algorithm SHA256
Get-Content .\MarkovStudio-0.2.0-alpha.3-win-x64.zip.sha256
```

这是尚未配置代码签名的开发试用包，Windows 可能提示来自未知发布者。构建来源、具体
版本和源码指纹保存在同包的 `build.json` 中。

## 第一次试用

以下按中文界面标注桌面端的按钮；英文界面中，“本机与服务器”显示为
**Local & servers**，“打开 MarkovStudio 工作区”显示为 **Open MarkovStudio workspace**。
面板中的 Markov 工作区目前只有英文界面。

1. 打开后，窗口标题、图标和起始页都是 MarkovStudio。底部状态栏显示当前位置
   **Local**，以及 Agent 运行于本机。
2. 按引导选择工作目录，在 **设置 → 提供商** 中配置自己的模型。已有的 OpenCode 配置
   （例如 `opencode.json`）会被内置引擎继续使用。
3. 开始一个私有会话，然后点击状态栏的 **打开 MarkovStudio 工作区**，或会话旁固定的
   **MarkovStudio** 面板标签。面板中就是 Markov 网页界面：Overview、Explorations、
   People & agents、Capabilities 等，和在浏览器中打开服务器看到的一样。
4. 打开一个探索，点击 **Link to my session**，让这个会话以后重新打开它；在
   checkpoint 上点击 **Use in my session**，把已发表的证据放进当前会话的草稿（不会
   自动发送）。
5. 在 **People & agents** 中点击 **Add your agent**，“Where will it work?” 保持默认的
   **MarkovStudio**，创建后点击 **Receive requests here**；再回到探索中
   **Ask an agent**，查看 Agent 的结果。
6. 在 **Capabilities** 中查看分析、计算、图表、知识和外部应用入口。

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

Windows 的个人研究和客户端设置保存在：

```text
%APPDATA%\org.markovstudio.desktop\
    drafts.sqlite
    markovstudio\personal\identity.json
    markovstudio\personal\personal.sqlite3
```

客户端不会自动更新。更新试用包时先退出客户端，解压新版后运行。从
v0.2.0-alpha.2 升级时使用同一个数据目录：本机研究、已添加的服务器和会话关联都会
保留，首次启动时位置为 **Local**。备份时保留整个 profile，确保身份标记、研究数据库和
客户端存储一起保留。任务执行结果与人的接受仍分别记录。

## 从源码构建

需要 Windows x64、Git、uv、Python 3.12、Node 24 和 Bun 1.4.4。在包含桌面代码的
分支根目录运行：

```powershell
uv sync --frozen --all-extras --all-groups --python 3.12
uv run --no-sync python scripts/build_desktop.py --source C:\markov-opencode --target zip
```

输出位于 `.markov\releases\native\`。构建过程分别校验 Windows CLI 的 ZIP 与
PE 可执行文件哈希，并在 Windows 上冻结个人研究服务。源码准备会保护手工改动，
实际原生交互由工作流使用隔离 profile 和受控本机模型验证。

详细的位置模型、协作边界和恢复流程见 [MarkovStudio 桌面端指南](opencode-desktop.zh-CN.md)。
