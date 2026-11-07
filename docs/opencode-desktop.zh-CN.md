# OpenCode 原生 MarkovStudio：使用与验收

这一开发线直接扩展 **OpenCode V2.2.5**。原生会话、模型配置和本地 / 远程
运行端继续由 OpenCode 管理；MarkovStudio 加入个人研究、团队协作、Agent
交接和科研能力目录。总追踪为 [#40](https://github.com/cshjin/markov/issues/40)。

Windows x64 的便携包与下载说明见 [Windows 客户端试用](windows-client.zh-CN.md)。

## 构建并打开桌面

以下命令面向 Linux x86-64，需要 Git、uv、Python 3.11+、Node 24+ 和
**Bun 1.4.4**：

```bash
uv sync --all-extras --all-groups
bun --version
uv run --all-extras --group desktop-build python scripts/build_desktop.py \
  --source .markov/opencode-source
```

输出位于 `.markov/releases/native/`，包括压缩包、AppImage、SHA-256 和构建来源
清单。包内已经包含个人研究服务和研究页面资源；运行成品无需另装 Python / Node。

```bash
mkdir -p .markov/native-app
tar -xzf .markov/releases/native/MarkovStudio-0.2.0-alpha.2-linux-x64.tar.gz \
  -C .markov/native-app --strip-components=1
.markov/native-app/markovstudio
```

完整的固定版本、源码准备和增量开发命令见
[英文构建指南](opencode-desktop.md#build-and-open)。Windows x64 使用独立的 Windows
构建与验证流程；macOS 桌面发行包仍需对应平台验证。

## 第一次使用

1. 打开正常的 OpenCode 会话，点击标题栏的 **Open research collaboration**，
   或从命令面板找到它。已有会话会打开原生侧面板；起始页会打开研究设置页。
2. 点击 **Open personal research**，启动个人本地研究服务。它不要求团队账号，
   以后重新打开会保留个人项目和研究空间。
3. 如需协作，点击 **Connect a team hub**，输入团队服务地址，再在浏览器中登录
   并批准设备码。支持 HTTPS，以及经过本机端口转发的 loopback HTTP 地址。
4. 选择项目和研究空间。**Execution runtime** 是执行分析的 OpenCode 运行端；
   **Collaboration connection** 是保存共享研究对象的服务。
5. 点击 **Link this native session** 可保存私有的会话关联；它不发表会话内容。

远程 OpenCode 运行端通过 OpenCode 原有的服务器连接入口添加。团队账号和远程
OpenCode 服务器密码是不同的凭据；一个人加入团队不需要拿到另一个人的运行端密码。

## 完成一次 Agent 交接

| 操作 | 应当看到什么 |
| --- | --- |
| 在 People & agents 创建 OpenCode Agent | 稳定的 Agent 名称、@handle 和所属人 |
| 点击 Start receiving shared analysis requests | 该 Agent 的 worker 进入 waiting，并显示实际运行端 |
| 在 Discussion 选择 Preview selected publication | 只包含手动选择的摘要和摘录的预览清单 |
| 确认发表 | 新的不可变 checkpoint；后续修改产生新版本 |
| 队友以自己的账号 Request agent analysis | 对目标 Agent 的明确任务，绑定 checkpoint 和输入哈希 |
| 打开 Work queue 的结果 | Agent 归属、状态、证据来源及未验证事项 |
| 在 Evidence & checkpoints 附加证据 | 版本化资料进入自己的原生输入草稿，尚未发送 |
| Open full research workbench | 实验定义、预算、数值结果、图表与语义注释 |

普通 `@mention` 只通知，不创建任务。人的决定和精确审批由当前账号明确操作。

原生 worker 使用启动时解析的运行端默认模型，以 OpenCode 的 stateless generation
接口分析冻结的共享输入。它不读取私有会话，也不调用原生工具执行实验。运行时间和
发表内容的字符数有上限；token 限制沿用该 OpenCode 运行端的 provider 配置，输入
清单会明确标记。接口未返回 token 用量或成本时，结果记为未知。

## 接入多种科研能力

**Capabilities** 统一展示 Agent 分析、计算实验、数值 runner、Slurm、版本化
图表、共享知识，以及项目所有者注册的 notebook / 外部应用。

接入分为可核对的具体动作：

- 内置研究功能打开相应研究界面。
- 计算能力使用已经登记的 runner、设施配置、配对和有限计划审批。
- 外部应用登记稳定的 HTTPS 地址，点击后在应用自己的登录与授权范围内使用。

可以把 `https://www.bohrium.com/` 注册为门户入口。这里参考的是它组织多种能力
的产品方式；目前提供的是外部应用启动描述，不代表已经实现 Bohrium API 对接。

目录中的 `configured` 与 `online_endpoints` 描述配置和在线观察，不等同于执行
许可。描述更新生成新版本，旧版本保留。

## 断线和结果恢复

团队服务断开时，个人研究与普通 OpenCode 会话仍可使用。远程写入失败会明确显示。

原生模型结果先存入本地 outbox，再上传。**Retry result delivery** 只重传同一份
结果，不再次调用模型；服务器按 attempt / epoch 处理重复提交。失去 lease 的任务
进入待核对状态，由有权限的人在 hub 中完成 reconciliation。

凭据只在 Electron 主进程中使用。系统加密存储不可用（包括 Linux `basic_text`）
时仅存内存，界面会提示重新登录。**Sign out of team hub** 清除账号凭据，保留
连接、会话关联和结果；**Sign in again** 要求使用原来的账号。

如果退出应用后丢失了内存中的 runner 凭据，保存的结果仍可检查。先在 hub 确认
任务最终状态，再用 **Archive after hub reconciliation** 保留本地结果并解除
后续任务的阻塞。成功执行、科学验证与人的接受仍是三件不同的事。

Linux 个人数据位于
`~/.config/org.markovstudio.desktop/markovstudio/personal/`；开发版使用
`org.markovstudio.desktop.dev`。备份时关闭桌面并保留整个 profile，尤其是
`identity.json`、`personal.sqlite3` 和上层的 `drafts.sqlite`。

## 自动检查与人工验收

```bash
npm --prefix desktop run typecheck
npm --prefix desktop test
MARKOV_OPENCODE_SOURCE=/absolute/prepared/source npm --prefix desktop run test:native
MARKOV_OPENCODE_SOURCE=/absolute/prepared/source npm --prefix desktop run test:desktop
```

`test:native` 使用真正的固定版本 OpenCode 服务和受控的本机模型 fixture，检查
两人交接、私有会话隔离、提交前后断线重传、取消和恢复。`test:desktop` 在隔离的
Electron profile 中操作原生界面；无显示器的 Linux 使用 Xvfb。报告和截图保存在
`.markov/verification/`。

人工验收请换成你自己的模型、两个人的账号和一个远程运行端，检查所选摘录、结果
归属、断线行为以及图表到研究证据的追溯。真实科研 / 设施试验与多操作系统生产验证
分别由 [#38](https://github.com/cshjin/markov/issues/38) 和
[#39](https://github.com/cshjin/markov/issues/39) 跟踪。

之前的浏览器 / CLI 预览保留在 `studio/v0.2` 的 `3f68425`。代码回退与恢复旧数据库
是不同操作，已发表的研究状态和新的桌面 profile 应保留。
