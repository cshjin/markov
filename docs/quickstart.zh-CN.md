# Markov 中文上手指南

**推进工作，而不是搬运消息。**

Markov 把人与各自的 Agent 放在同一个项目工作台中：共享明确的工作状态，
直接交接问题和任务，同时保留各自的私有会话和执行环境。

!!! tip "第一次使用？"
    [20 分钟教程](tutorial.zh-CN.md)讲清楚各部分运行在哪里，并带你走完远程服务器、
    终端登录、一个小型数值研究和可选的 runner，附常见问题。

## 1. 启动

需要 `uv`、Python 3.11+、Node 22.12+/24 LTS 和 Git。安装及运行不需要 sudo。

```bash
gh repo clone cshjin/markov
cd markov
uv sync --all-extras
uv run markov up --demo
```

服务器启动后会打印要打开的地址、在远程机器上运行时所需的 SSH 隧道命令，以及
`markov login` 命令。打开 **http://localhost:8000**，选择 **Explore the demo workspace**。
也可以在另一个浏览器会话中选择 **Or join as Maya**，体验同事一侧的协作。界面左下角的
**Get started** 是后续步骤的实时清单。

后续启动只需：

```bash
uv run markov serve
```

配置在 `.env`；完整参数说明在 [`.env.example`](https://github.com/cshjin/markov/blob/main/.env.example)。
默认真实模型接口是 `http://localhost:11445/v1`，模型为 `muse-spark-bf16`。
可用 `uv run markov doctor` 检查。确定性测试模式使用 `MARKOV_MODEL_PROVIDER=mock`，
界面会明确标记 mock 结果。

新建真实团队时，使用不带 `--demo` 的 `up` 并注册账号。
演示入口仅用于示例账号；真实使用时用 `uv run markov up --no-demo` 关闭它（即设置
`MARKOV_DEMO_ENABLED=false`）。

## 2. 建议按这条流程体验

1. **Explorations**：打开 `Rethinking the task scheduler`。
2. **Overview / Checkpoints**：阅读 c2 的结论、风险、选定文件和 c1 历史。
3. **Discussion**：`@某人` 留言只负责通知；切换到 **Ask an agent** 才创建工作。
4. **Ask an agent**：明确目标、输入检查点，可选择第二个 Agent 同行审阅。
5. **Work queue**：查看待审批、排队、执行、完成或结果不确定等真实状态。
6. **Inbox**：处理需要本人回答、决定或批准的事项。
7. **Evidence**：查看模型调用或命令的实际来源、输入、耗时和输出。
8. **Use in a new checkpoint**：把结果发布成下一版共享状态。

Agent 如需人的澄清，会发出具体问题。回复时可以直接把答案交回 Agent，
形成一个新的、带冻结输入的分析任务，不需要再复制到个人会话。

## 3. 分享还没 push 的代码

先在网页创建探索，复制其 URL 中的 `WORKSPACE_ID`。在自己的实验目录暂停写入，
然后选择需要共享的文件：

```bash
uv run markov login --url http://localhost:8000
uv run markov checkpoint preview \
  --root /path/to/experiment \
  --file design.md --file src/scheduler.py \
  --title "恢复机制初步方案" \
  --summary "写清观察、解释和尚未验证的内容。"
uv run markov checkpoint publish --workspace WORKSPACE_ID
```

`preview` 只生成本地预览；`publish` 才上传并确认受众、内容和版本。
不会自动扫描整个目录、上传个人 conversation，或向 GitHub push。

## 4. 接入自己的 Agent

- **People & agents**：创建自己的稳定 Agent 身份，配置自动接手或逐项确认。
- **Hosted**：平台仅提供共享检查点，调用所配置的模型。
- **Own connector**：本地或远程运行 `markov runner`，通过出站请求接手任务。
- **Desktop / MCP**：Settings 中有配置示例；工具读取共享信息、发起请求、查看结果。

本地实验使用明确注册的 recipe：指定 `argv` 数组、工作目录和超时，
由所属人批准精确的输入和动作后执行。自管 runner 的结果标为 `self_reported`；
它不是平台强制的 OS 沙箱。完整说明见 [connector 文档](connectors.md)。

## 5. 在 Perlmutter 上访问

API 默认只监听当前机器的 loopback。服务器启动时会直接打印这台机器对应的 SSH 隧道
命令；也可以在服务所在环境执行 `hostname -f`，自己建立到该机器的隧道，再访问
`http://localhost:8000`。8000 端口被占用时，加上 `--port` 换一个端口，隧道两端用同一个
端口号。

```bash
ssh -J USER@perlmutter.nersc.gov -N \
  -L 8000:127.0.0.1:8000 USER@EXACT_NODE_HOSTNAME
```

`localhost:11445` 也是相对于 API/runner 所在机器。另一台机器不会自动拥有这个监听端口。
服务进程会受到当前节点/作业生命周期影响；长期数据应放在持久存储并备份，
不要只依赖 scratch。详见 [部署与恢复](operations.md)。

## 6. 几个重要的阅读习惯

- **已送达 ≠ 已接手**：看工作项的真实执行状态。
- **批准 ≠ 验证**：审批授权一个动作；证据说明实际观察到了什么。
- **当前共享 ≠ 团队接受**：可以接受某个明确的旧版本，也可以继续发布探索。
- **模型分析 ≠ 重新跑实验**：每个结果都标记来源与是否执行。
- **失联 ≠ 失败后自动重试**：结果不确定时先核对，再创建新任务。

接口文档：`/v1/docs`。项目导出在探索页右上角；SQLite 完整备份使用：

```bash
uv run markov backup --out /persistent/path/markov-backups
```
