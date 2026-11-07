# Windows x64 客户端试用

Windows 便携版面向 Intel / AMD 的 Windows x64 电脑，包含 OpenCode V2.2.5、
MarkovStudio 原生界面、个人研究服务和研究页面资源。试用包解压后运行
`MarkovStudio.exe`，运行时无需另装 Python、Node 或 Bun。

## 下载并打开

已验证的试用版：
[直接下载 Windows x64 ZIP](https://github.com/cshjin/markov/releases/download/v0.2.0a2-windows-preview.1/MarkovStudio-0.2.0-alpha.2-win-x64.zip)
（约 352 MiB）。[发行页](https://github.com/cshjin/markov/releases/tag/v0.2.0a2-windows-preview.1)
提供校验文件和构建来源。

Windows 构建和原生窗口检查由
[Windows desktop preview 工作流](https://github.com/cshjin/markov/actions/workflows/desktop-windows.yml)
执行。构建记录和试用交付见 [#48](https://github.com/cshjin/markov/issues/48)。

仓库为私有仓库，下载时使用有仓库访问权限的 GitHub 账号登录。

1. 从上面的发行页下载 `MarkovStudio-0.2.0-alpha.2-win-x64.zip`。
2. 把便携版 ZIP 完整解压到自己的文件夹，保留里面的 `resources` 等资源目录。
3. 双击 `MarkovStudio.exe`。

[Windows 验证运行 42396777779](https://github.com/cshjin/markov/actions/runs/42396777779)
已经从最终 ZIP 解压到带空格的目录并跑通原生窗口流程。该运行的
**MarkovStudio-Windows-x64** artifact 也保留了同一 ZIP、`.sha256` 和 `build.json`。

也可以在 PowerShell 中核对便携版 ZIP 的 SHA-256：

```powershell
Get-FileHash .\MarkovStudio-0.2.0-alpha.2-win-x64.zip -Algorithm SHA256
Get-Content .\MarkovStudio-0.2.0-alpha.2-win-x64.zip.sha256
```

这是尚未配置代码签名的开发试用包。构建来源、具体版本和源码指纹保存在
同包的 `build.json` 中。

## 第一次试用

1. 按 OpenCode 的引导选择工作目录，配置自己的模型或原生远程运行端。
2. 点击标题栏的 **Open research collaboration**，或进入设置中的
   **Research connections & capabilities**。
3. 点击 **Open personal research**，创建并打开个人本地研究空间。
4. 在 **People & agents** 创建一个 OpenCode Agent，选择执行运行端并启动接收请求。
5. 在 **Discussion** 预览并发表一段选定证据，再明确请求 Agent 分析。
6. 在 **Capabilities** 查看计算、图表、知识与外部应用入口；
   **Open full research workbench** 打开实验、结果和图表界面。

个人研究不需要团队账号。若要连接团队，使用 **Connect a team hub**，然后在
团队服务的浏览器登录中批准设备码。执行用的原生 OpenCode 运行端和保存共享研究的
团队 hub 是两个独立的连接。

当前远程演示 hub 通过 SSH 转发使用。在自己的电脑终端运行：

```powershell
ssh -J YOUR_USER@perlmutter.nersc.gov -N -L 8012:127.0.0.1:8012 YOUR_USER@EXACT_NODE
```

把 `EXACT_NODE` 换为运行网页服务的节点名；在该节点执行 `hostname` 可查看。
保持转发连接，再在客户端填写 `http://127.0.0.1:8012`。

## 数据和更新

Windows 的个人研究和客户端设置保存在：

```text
%APPDATA%\org.markovstudio.desktop\
    drafts.sqlite
    markovstudio\personal\identity.json
    markovstudio\personal\personal.sqlite3
```

更新试用包时退出客户端，解压新版后运行。备份时保留整个 profile，确保身份标记、
研究数据库和客户端存储一起保留。任务执行结果与人的接受仍分别记录。

## 从源码构建

需要 Windows x64、Git、uv、Python 3.12、Node 24 和 Bun 1.4.4。在包含桌面代码的
分支根目录运行：

```powershell
uv sync --frozen --all-extras --all-groups --python 3.12
uv run --no-sync python scripts/build_desktop.py --source C:\markov-opencode --target zip
```

输出位于 `.markov\releases\native\`。构建过程分别校验 Windows CLI 的 ZIP 与
PE 可执行文件哈希，并在 Windows 上冻结个人研究服务。源码准备仍会保护手工改动，
实际原生交互由工作流使用隔离 profile 和受控本机模型验证。

详细协作边界和恢复流程见[原生客户端指南](opencode-desktop.zh-CN.md)。
