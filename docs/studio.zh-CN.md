# MarkovStudio v0.2 验收指南

本次交付是可以运行的**协作 / 本地计算研究预览版**。它把实验定义、有限计算、
图表、讨论、Agent 请求、人的决定和研究检查点连接起来。总追踪为
[#25](https://github.com/cshjin/markov/issues/25)，实现拆分及提交见
[版本说明](releases/v0.2.0a1.md)。

基于 OpenCode V2 引擎的桌面客户端见
[MarkovStudio 桌面端使用与验收](opencode-desktop.zh-CN.md)。本页保留浏览器 / CLI 研究预览流程。

## 一键打开独立预览

在验收 worktree `.worktree/studio-v0.2` 中运行：

```bash
uv sync --all-extras
npm --prefix web ci
npm --prefix web run build
uv run python scripts/studio_preview.py
```

浏览器打开 **http://localhost:8012**，选择 Jin 的演示入口，在 **Explorations** 中打开
**Numerical convergence · MarkovStudio example**，再切到 **Research** 标签。默认数据保存在
当前 worktree 的 `.markov/studio-preview/`，下次启动会保留。使用不同 `--data-dir`
可以创建另一套独立验收数据。启动时终端会打印浏览器地址和远程访问需要的 SSH 隧道命令。

如果运行在远程服务器，把端口转发到运行该进程的实际主机：

```bash
ssh -N -L 8012:127.0.0.1:8012 USER@EXACT_SERVER
```

跳板机和 Perlmutter 内部节点的转发方式见[部署文档](operations.md#perlmutter-remote-access)。

预览包含三次**实际执行的本地数值积分**和两张图。Agent 对话默认使用带标签的
deterministic fixture；加上 `--model configured` 则使用环境变量或 `./.env` 中
`MARKOV_MODEL_*` 指定的真实模型服务（默认 `http://localhost:11445/v1` 上的 `muse-spark-bf16`）。示例是无量纲 `y'=-y` 的显式 Euler 积分，用解析解
`exp(-1)` 核对误差；它不是你的真实 Hamiltonian / encoding 方法。

## 建议按这个顺序验收

| 操作 | 应该看到什么 |
| --- | --- |
| 打开 Inputs & decisions 中的 spec | 固定的问题、候选、代码检查点、环境和指标版本 |
| 查看 Runs & budgets | execution、collection、parsing、validity、human review 分开显示 |
| 查看 campaign | 明确的计划哈希、审批人、CPU 秒预算、实际用量、待确认用量 |
| 打开 Figures & discussion | 散点 / 曲线图、单位、数据来源、排除摘要 |
| 改变 Personal filter | 只改变自己的视图，不增加 run，不提交计算 |
| 点击图中的点，再点 Result / Config | 能追到原始输出、配置与具体版本 |
| 保存点或区域注释 | 绑定 result ID 或数据坐标，不是屏幕像素 |
| 另开浏览器 profile，以 Maya 登录 | 看到同一张已发表图及讨论 |
| Maya 点击 Request agent analysis | 问题直接到目标 Agent，包含冻结的图与结果引用 |
| 记录 Research decision | 选择、理由和证据保留为不可变版本 |
| 发布 Research checkpoint | 可以预览当前研究状态、待办、预算和精确引用 |
| 断网后尝试发表 | 立即显示失败；联网后需自己明确重试 |

请求分析时可选择现有的 hosted 分析身份，例如 `@hongwei-agent`。数值示例新建的
runner 身份用于计算；它没有因此自动变成一个可回答任意问题的模型。

## 接入你自己的研究

先登录现有实例，然后按实验契约包装旧代码，而不必先重构整个仓库：

```bash
markov login --url http://localhost:8000
markov runner enroll --agent AGENT_ID --adapter science --profile .markov/science-runner.json
markov studio register-copy --root /path/to/research --label "My study" \
  --profile .markov/science-runner.json
markov studio pair SPACE_ID WORKING_COPY_ID \
  --action local_compute --action publish_result
```

`science` 当前执行可信安装的数值示例插件。其他科研程序可先导入结果，或通过经过
本地审查的 Slurm argv profile 接入。完整流程和格式见[英文研究指南](studio.md)
与[设施兼容矩阵](facilities/compatibility-matrix.md)。

本地路径只在私有 runner 配置里，平台保存不透明 working-copy ID。配对明确记录
动作、执行端、期限；换目录使用新的绑定。暂停 / 撤销会阻止之后的平台代理动作，
失联主机上的进程是否停止则另外记录确认。

## 验证和回退

自动化检查：

```bash
uv run pytest
uv run --with pgserver python scripts/verify_postgres.py
npm --prefix web run test:e2e
uv run --group docs mkdocs build --strict
```

可独立复跑实际数值闭环并生成 JSON 报告：

```bash
uv run python scripts/studio_preview.py --verify-only \
  --report .markov/verification/studio/scenario.json
```

每项实现都有提交边界。查看顺序：

```bash
git log --reverse --oneline e4f8860..studio/v0.2
```

回退按依赖倒序进行。代码回退、删表和恢复旧数据库是不同操作：已发表的研究数据
需要保留；升级前使用一致性备份，完整回退时恢复到**新的数据库路径**。具体步骤见
[恢复操作手册](runbooks/studio-recovery.md)。

## 真实试点仍需要的输入

[#38](https://github.com/cshjin/markov/issues/38) 需要你提供真实科研入口、领域确认人、
指标 / 参考 / 可比性规则，以及允许使用的设施身份、allocation 和站点配置。
之后才能形成真实 job、取消、失联核对和两位真实研究者的验收证据。

[#39](https://github.com/cshjin/markov/issues/39) 跟踪生产认证、实际隔离环境、独立安全
审查、Windows/macOS 实测和生产级恢复演练。通过软件测试不会自动关闭这些验收门槛，
也不会自动把运行成功标成人的接受或独立复现。
