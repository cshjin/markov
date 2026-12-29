# 教程：从零开始，得到一个可共享、可追溯的结果

大约 20 分钟。你会启动一个 Markov 服务器，在浏览器中打开它，在自己的机器上连接
`markov` 命令，运行一个小型数值研究，就其中的图向 Agent 提问，并分享自己的文件。
下面的命令都在全新的服务器上测试过。大写的词（例如 `PROJECT_ID`）表示从前面步骤的输出
中复制的值。

English version: [Tutorial](tutorial.md).

## 各部分分别运行在哪里

一个团队只需要**一个服务器**，其他人都连接到它。

```text
 你的机器                         服务器（每个团队一个）
 浏览器 ─────────┐
 markov 命令行 ──┼── SSH 隧道 ──>  网页界面 + API
 runner ─────────┘  （远程时）     ├─ 共享数据：.markov/markov.db
                                   └─ 托管 Agent ──> 模型接口
```

- **服务器**保存共享的工作，并运行*托管 Agent*；托管 Agent 调用你配置的 OpenAI 兼容
  模型接口。
- **浏览器**是大家阅读、讨论、决定和审批的地方。
- **`markov` 命令行**可以在你登录过的任何机器上使用：发布文件和结果、向 Agent 提问。
- **runner** 是可选的：它在你自己控制的机器上替某个 Agent 干活，用那台机器自己的
  模型或经你批准的命令。

服务器在另一台机器上时，这三者都通过 SSH 隧道访问它；全部在你自己的笔记本上时不需要隧道。

| 名词 | 对你意味着什么 |
| --- | --- |
| Exploration（探索） | 一个研究问题：目标、已发布的版本、结果、讨论、简报和决定都在一起。 |
| Checkpoint（检查点） | 选定文件和结论的不可变快照，别人和 Agent 都基于它继续工作。 |
| Research 标签 | 探索中的图、运行（run）、科学输入和计算连接。 |
| Agent | 归属于某个人的稳定 AI 身份。你就固定的输入向它提问。 |
| Runner | 运行在你控制的机器上、替 Agent 在那里执行工作的进程（模型、recipe、数值插件、Slurm 或 ACP 编程代理）。 |
| Inbox | 按类别分组的未决事项：需要你审批、做决定、审阅结果，或仅供参考（FYI）。 |

## 第 1 步：启动服务器

需要 [uv](https://docs.astral.sh/uv/)、Python 3.11+、Node 22.12+ 或 24 LTS 以及 Git。
全部安装在用户目录，不需要 `sudo`、Docker 或 GPU。仓库是私有的，请先向维护者申请访问权限。

在你自己的电脑上：

```bash
gh repo clone cshjin/markov          # 或：git clone git@github.com:cshjin/markov.git
cd markov
uv sync --all-extras
uv run markov up --demo
```

`up` 会从 `.env.example` 生成 `.env`，在 `.markov/` 中准备数据库，加入演示团队，第一次
运行时构建网页界面，然后启动服务器。就绪后会打印访问方式：

```text
Markov 0.2.0a5 is serving 127.0.0.1:8000

  Open             http://localhost:8000
  Terminal client  markov login --url http://localhost:8000
  Hosted agents    muse-spark-bf16 at http://localhost:11445/v1
  Shared data      /home/you/markov/.markov/markov.db

Stop with Ctrl+C. Shared work stays in the database between restarts.
```

保持这个终端开着，按 Ctrl+C 才会停止服务器。以后再启动只需 `uv run markov serve`。

### 在远程机器或 HPC 节点上运行

服务器只监听这台机器的回环地址 `127.0.0.1`。其他电脑访问不到它，但**登录在同一台机器上的
其他人可以访问**。你需要从笔记本通过 SSH 隧道访问，服务器会打印这台机器对应的完整命令：

```text
  Open             http://localhost:8000
  From a laptop    ssh -J you@perlmutter.nersc.gov -N -L 8000:127.0.0.1:8000 you@nid001234
                   Run it on your laptop, keep it open, then open http://localhost:8000.
```

把这一行复制到**你笔记本上的终端**里运行，并保持运行。因为有 `-N`，终端看起来没有反应，
这是正常的。然后在笔记本的浏览器中打开 `http://localhost:8000`。

!!! warning "共享机器：演示模式与开放注册"
    登录在同一台机器上的其他人——Perlmutter 登录节点，或与其他作业共享的计算节点——
    都可以打开你的服务器：

    - 演示登录不需要密码，那里的任何人都可以用演示身份操作。请只在自己的电脑上，或只分配给
      你一个人的节点上试用演示。在共享机器上，用 `uv run markov up`（不带 `--demo`）启动，
      在浏览器中选择 **Create an account** 并设置密码。如果之前用演示模式启动过，用
      `uv run markov up --no-demo` 关闭它。
    - 那里的任何人也都可以注册账号，并通过他们自己的 Agent 使用你配置的模型。同事都注册
      之后，在 `.env` 中设置 `MARKOV_ALLOW_REGISTRATION=false` 并重启；已有账号仍然可以
      接受邀请。

    适用时服务器会打印这些警告。

!!! tip "在 Perlmutter 上"
    - **工具。** 在家目录安装 uv：`curl -LsSf https://astral.sh/uv/install.sh | sh`，然后
      `source $HOME/.local/bin/env`（或打开新终端）。Node 默认没有安装，例如先
      `module load python`，再
      `conda create -y -p /global/cfs/cdirs/<项目>/<你>/node22 -c conda-forge --override-channels nodejs=22`，
      并 `conda activate` 这个路径。`gh` 可选，`git clone` 也可以。
    - **放在哪里。** 代码目录和 `.markov/` 放在 CFS，例如
      `/global/cfs/cdirs/<项目>/<你>/markov`。`$HOME` 空间小（40 GB），`$SCRATCH` 中的文件
      八周后会被清理。用 `uv run markov backup` 备份。
    - **用哪个节点。** 登录节点是共享的。需要独占节点时，申请交互式作业，例如
      `salloc --nodes 1 --qos interactive --time 02:00:00 --constraint cpu --account <项目>`，
      然后在节点上启动服务器：第一次用 `uv run markov up`（它会准备 `.env`、数据库和网页
      界面；只有在这种独占节点上才加 `--demo`），以后用 `uv run markov serve`。这会按整个
      节点计费，作业结束时服务器也会停止。`shared` QOS 的作业与别人共享节点及其回环地址。
      需要一直运行的团队服务器应放在服务主机上，例如实验室虚拟机或 NERSC Spin。
    - **从笔记本 SSH。** 每天运行一次 NERSC 的 `sshproxy` 脚本，它会生成 24 小时有效的
      `~/.ssh/nersc`。然后在笔记本的 `~/.ssh/config` 中加入：

        ```text
        Host perlmutter.nersc.gov nid?????? login??
            User <你的 NERSC 用户名>
            IdentityFile ~/.ssh/nersc
            IdentitiesOnly yes
        ```

        短名称 `nid??????`（计算节点）和 `login??`（登录节点）只能经由 `perlmutter.nersc.gov`
        访问。这样打印出的 `ssh -J …` 隧道两跳都用这把密钥认证，不会要求输入两次 MFA。只有在
        你有作业的计算节点上才能通过 SSH 连接。
    - **端口。** 节点是共享的，8000 端口可能已被占用。Markov 会在启动前停下并建议一个
      空闲端口：例如加上 `--port 8017` 重新运行，再使用它打印的隧道命令。

用 `--port`（或 `.env` 中的 `MARKOV_PORT`）换端口后，浏览器登录和设备授权链接会自动使用新
端口。隧道两端请使用同一个端口号。

### 选择托管 Agent 使用的模型

托管 Agent 调用 `.env` 中配置的模型：

```dotenv
MARKOV_MODEL_PROVIDER=openai
MARKOV_MODEL_BASE_URL=http://localhost:11445/v1
MARKOV_MODEL_NAME=muse-spark-bf16
MARKOV_MODEL_API_KEY=
```

这个接口必须能**从服务器所在的机器**访问。检查方法：

```bash
uv run markov doctor
```

看到 `Configured model is available.` 说明 Agent 任务可以运行。如果在
`MARKOV_MODEL_PROFILES` 中配置了可选的按 Agent 托管模型档位，`markov doctor` 会在检查
默认接口之后逐一探测这些命名档位（若默认接口不可达，`markov doctor` 会先报错退出）。
如果启动信息提示模型不可达，或接口没有列出这个模型，Agent 任务会明确显示失败，直到问题解决；
Markov 不会用编造的回答代替失败的调用。只想在没有真实模型时先体验，可将实例默认值设为
`MARKOV_MODEL_PROVIDER=mock`（如需完全确定性的试用，同时取消设置指向真实接口的
`MARKOV_MODEL_PROFILES`，或将其 `"provider"` 设为 `"mock"`），回答会标记为确定性测试结果。
修改 `.env` 后需要重启服务器。

## 第 2 步：在浏览器里看一看

打开 `http://localhost:8000`。

- 使用演示时，选择 **Explore the demo workspace**。你现在是演示项目中的研究者 Hongwei，
  你的 Agent 是 `@hongwei-agent`。想体验交接的另一方，可以打开一个隐私窗口，选择
  **Or join as Maya, your teammate**。
- 不使用演示时，选择 **Create an account**，再选择 **Create your first project**。然后创建
  用来提问的 Agent：在 **People & agents** 中选择 **Add your agent**，再选择
  **Create agent identity**。它的 handle 是 `<你的 handle>-agent`。

![Home：需要你处理的事项、进行中的探索、Agent 工作和最近动态](assets/overview.png)

- **Home** 列出需要你判断的事项、进行中的探索、Agent 的工作和最近动态。
- **Inbox** 将未决事项分组为需要你审批、需要你决定、等待审阅的结果和仅作通知（FYI）。
- **Get started**（左下角）是本教程后续步骤的实时清单。其中的命令已经填好这台服务器的
  地址和你的项目 ID；只有服务器记录到你确实完成了某一步，它才会标为完成，在 **Home** 隐藏
  或恢复设置卡片也会持久化到你的账号偏好中。
- **Explorations** 列出研究问题。打开一个：顶部的 **Team & agents** 组织条按成员分组展示本探索
  受众内的协作者（将 **You** 排在首位）及其 Agent，悬停、聚焦或点击任意 Agent 筹码即可查看执行模式、
  模型、接单策略、绑定技能与在线状态，或直接发起 **Ask `@handle`**。下方 **Overview** 概括当前检查点，
  **Brief** 实时计算探索简报（已定论事项、未决事项、实质性输入漂移、未解决异议以及你上次查看以来的变化），
  **Research** 是图和运行，**Discussion** 是共享讨论（在 **Message** 模式下输入 `@agent` 仍只发通知、
  绝不自动创建任务，同时提供一键切换到 **Ask `@handle`** 或在已发布消息上点击 **Ask `@handle` to take this**
  打开预填请求对话框；讨论消息和 Markdown 制品预览均原生支持本地打包的 Mermaid 图表——附带
  Diagram/Source 切换、放大缩放弹窗、复制源码与 SVG 下载——以及 LaTeX/KaTeX 数学公式
  `$...$`、`$$...$$`、`\(...\)`、`\[...\]` 和可一键复制的代码块，全程零外部 CDN 请求），**Decisions** 记录大家的选择。页面
  顶部的 **Standing requests** 管理有界常驻规则，在指定事件发生时以你的名义为自己的 Agent
  自动发起普通请求。分隔线之后的标签保存精确记录：**Checkpoints**、**Work queue**、
  **Evidence** 和 **History**。
- 左侧栏 **Team & agents** 下：**People & agents** 管理协作者、Agent 卡片、委托策略以及
  每个 Agent 的 **Audit** 审计时间线；**Skills** 管理作为文本冻结进任务的可复用项目方法；
  **Outcomes** 汇总已完成任务、人工审阅结果、失败分类与报告用量。

![Get started：自动填好服务器地址、按真实记录打勾的清单](assets/get-started.png)

## 第 3 步：连接你的终端

在能访问服务器的机器上使用 `markov` 命令。

**在你的笔记本上**（推荐）。安装 uv 和 Git，克隆仓库，然后安装一次命令：

```bash
gh repo clone cshjin/markov && cd markov
uv tool install .
markov --version
markov login --url http://localhost:8000
```

如果服务器在远程，请保持隧道运行。`login` 会显示一次性代码，并打开浏览器中的
**Connect a device** 页面。输入代码后选择 **Find device**，核对设备名称，再选择
**Authorize this device**，终端随后显示 `Connected as @you`。如果提示找不到 `markov`，
运行 `uv tool update-shell` 后打开新终端。

**在服务器所在机器的终端里**，同样在启动服务器的那个克隆目录中安装命令（`uv tool install .`），
登录时加上 `--no-browser`：

```bash
markov login --url http://localhost:8000 --no-browser
```

在笔记本浏览器中打开打印出的链接。集群中的其他节点访问不到服务器的回环地址，请使用服务器
所在的节点。

密码不会经过终端；这个凭据可以在 **Settings & connections** 中撤销。

```bash
markov projects
```

复制项目的 `id`。（**Get started** 页面里的后续命令已经填好了这个 ID。）

## 第 4 步：在自己的机器上跑一个小研究

从 Markov 的克隆目录出发，先退出它，因为示例会记录它所在目录的 Git 仓库。在克隆目录旁边新建一个
目录并运行内置示例：

```bash
cd ..
mkdir -p markov-example && cd markov-example
markov studio example --project PROJECT_ID --execute-local --yes
```

几秒钟内，它会发布一个定义完整的小研究——用显式 Euler 法求解 y′ = −y 在 t = 1 处的值，
分别取 10、100、1000 步，与 exp(−1) 比较——在**你的机器上**实际运行这三次积分，并共享
结果和两张图。输出最后包含这个探索的 `url`、`workspace_id` 和 `figure_ids`。这个示例
用来检验流程，不是科学结论。

打开 `url`。**Research** 标签会先显示图。

![探索的 Research 标签：带计数的视图和一张已发布的图](assets/exploration.png)

- **Figures & discussion**：把鼠标停在点上或选中点，用 **Filter my view** 筛选个人视图
  （筛选从不触发计算），下载 SVG，或下载带定义的数据。
- **Runs & budgets**：每个 run 显示所用方法和解析出的结果，并把执行、收集、解析、有效性和
  人工审阅分开记录。进程跑完不等于结果有效，更不等于被接受。**Spec** 和 **Result** 分别
  打开精确的输入和原始输出。
- **Inputs & decisions**：按研究的表述顺序排列——问题、实验契约、候选方法、指标和冻结的
  实验规格——以及研究决定和研究检查点。
- **Compute & facilities**：允许在这里计算的工作副本和 runner。

![以表格列出的 runs：方法、结果，以及分开记录的各个状态](assets/research-runs.png)

## 第 5 步：就证据提问

在浏览器的 **Figures & discussion** 中：

1. 选中一个点（例如 100 步），在 **Scientific comment** 中写下你的意见。
2. 选择 **Save annotation**。批注只是讨论，不会创建任务。
3. 在保存好的批注上选择 **Request agent analysis**，选择你的 Agent（演示中是
   `@hongwei-agent`），写好标题后发送。列表里只有能回答问题的 Agent；只做计算的 runner
   对应的 Agent（例如示例的 `@numerical-…`）不会出现。

Agent 收到的是冻结的图、所选结果和你的批注，而不是截图或摘要。回答出现在任务面板和你的
**Inbox** 中。审阅和接受回答是另外的、需要明确操作的步骤。

在终端里提同样的问题并等待回答。`AGENT` 是你的 Agent 的 handle：演示中是
`hongwei-agent`，否则是你在第 2 步创建的那个。

```bash
markov studio ask WORKSPACE_ID @AGENT \
  "Which step count reaches an absolute error below 1e-3?" --publication FIGURE_ID --wait
```

`--publication` 把这张图附到问题上。命令先打印 `Handed off → task …`，再打印回答；使用
真实模型时大约需要一分钟。不加 `--wait` 时命令立即返回，之后可以用
`markov task status TASK_ID --wait` 跟踪任务。

如果之后有人发布了所冻结文件、决定或研究出版物的新版本，或在已冻结的图上添加了新的批注，
Markov 会在任务抽屉和命令行输出中报告**输入漂移（input drift）**。漂移只用于辅助审阅，
永远不会改动已冻结的输入，也不会自动重跑任务。

## 第 6 步：分享你自己的工作

Markov 只分享你明确指定的文件，不需要向 Git push。使用你自己的项目目录，或者在示例目录
旁边先创建两个小文件跟着做：

```bash
cd .. && mkdir -p threshold-study && cd threshold-study
printf '# Threshold sweep\nThe 1e-3 absolute error is reached near 185 Euler steps.\n' > notes.md
printf 'import math\nfor n in (100, 185, 200, 1000):\n    print(n, abs((1 - 1 / n) ** n - math.exp(-1)))\n' > sweep.py
markov checkpoint preview --root . --file notes.md --file sweep.py \
  --title "Threshold sweep" --summary "Error for 100 to 1000 Euler steps; 1e-3 is near 185."
markov checkpoint publish --workspace WORKSPACE_ID
```

`preview` 只在本地生成私有预览 `.markov/snapshot.json`，并列出确切的文件和哈希。`publish`
会说明目标探索和可见范围，并在上传和发布前各确认一次，输入 `y` 即可。再次发布会生成另一个
独立的检查点，所以只需发布一次。

然后就新的状态向 Agent 提问并等待回答：

```bash
markov ask @AGENT "What is still untested here?" --workspace WORKSPACE_ID --wait
```

当问题需要多视角推敲或固定方法规范时，`markov ask` 还支持多席位协作模式与项目技能（全部
冻结到任务清单中）：

- **同行评审与异议台账（objection ledger）**：加上 `--peer @CHALLENGER`（例如演示中的
  `@maya-agent`），并可选加 `--gap-finder @GAP_FINDER`。评审席位针对具体论断、冻结输入或
  验收条件提出结构化异议，综合回复必须逐条回应（`addressed`、`rejected` 或 `open`）才能发布。
- **圆桌（roundtable）**：重复 `--roundtable @PEER`（最多三位托管 Agent），各席位独立
  盲答，再由综合调用在保留分歧的前提下汇总。
- **项目技能（skills）**：重复 `--skill SKILL_HANDLE`，把不可变的 `SKILL.md` 方法版本作为
  文本指导冻结进本次请求（绝不执行技能文本）。

随时查看探索中的已定论事项、未决事项、输入漂移或异议——在浏览器的 **Brief** 标签中，或在
终端运行：

```bash
markov brief WORKSPACE_ID --since-last --mark-seen
```

如果希望在新检查点发布或指定任务结束时，以你的名义为自己的 Agent 自动发起一条普通请求，
可在探索顶部打开 **Standing requests** 或使用 `markov standing create`。要记录团队的
决定，在 Research 标签中使用 **Research decision**，或使用 **Decisions** 标签。决定会
保留理由，以及它所针对的确切版本。

## 第 7 步：接入自己的计算资源（可选）

runner 在你控制的机器上替某个 Agent 执行工作。创建一个使用你自己环境的 Agent，把这台机器
登记为它的 runner，然后启动。handle 在项目内必须唯一，所以在里面加上你的名字：

```bash
markov agent create --project PROJECT_ID --name "Ada workstation" --handle ada-workstation --connector
markov runner enroll --agent AGENT_ID
markov runner start
```

`AGENT_ID` 用第一条命令输出中的 `id`。`runner start` 会打印 `Runner … is waiting for work …`，
之后每领取一个任务打印一行；让它一直运行。它一次处理一个发给 `@ada-workstation` 的任务，
调用这台机器自己的 `MARKOV_MODEL_*` 所配置的模型；模型密钥不会离开这台机器。
`markov runner start --once` 最多处理一个任务后退出；加上 `--stop-on-drift` 后，如果任务
冻结的输入在执行期间发生实质性漂移，runner 会明确以 `inputs_drifted` 停止（绝不自动重跑）。

要运行本地命令（测试、模拟或分析脚本），需要配置具名 recipe；所属人批准确切的命令后才会执行，
见 [CLI、MCP 与 runner](connectors.md#named-owner-managed-recipes)。要通过 Agent Client
Protocol 驱动本地编程代理（`--acp` 与 `markov runner enroll-acp`），见
[通过 ACP 接入编程代理（英文）](connectors.md#coding-agents-through-acp)。数值研究的配对与
Slurm 作业见 [MarkovStudio 研究指南（英文）](studio.md#pairing-and-finite-execution)。

## 邀请你的团队

在 **People & agents** 中，项目所有者选择 **Invite a teammate** 并发送链接。每个人通过
自己的隧道打开服务器，用自己的账号登录，并在自己的机器上运行 `markov login`。探索对项目
成员可见，或只对你选定的人可见。

正式使用时，用 `uv run markov up`（不带 `--demo`）启动一个干净的实例，在 `.env` 中保持
`MARKOV_DEMO_ENABLED=false`，并部署在能长期运行的地方。备份、升级和 PostgreSQL 见
[部署与恢复](operations.md)。

## 常见问题

| 现象 | 原因 | 处理方法 |
| --- | --- | --- |
| `Port 8000 is already in use on this machine…` | 另一个服务器（可能是别人的）占用了端口。 | 按提示加上 `--port` 重新运行，并使用服务器打印的隧道命令。 |
| 浏览器打不开 `localhost:8000`。 | 隧道没有运行，或连到了别的节点。 | 在笔记本上保持打印出的 `ssh … -N -L …` 命令运行，它指向准确的节点。 |
| `ssh` 要求输入两次密码和一次性验证码。 | `-J` 的两跳分别认证。 | 运行 `sshproxy`，并使用第 1 步中的 `~/.ssh/config` 配置。 |
| 笔记本上的 `ssh` 提示 `Address already in use`。 | 笔记本上有程序占用了该端口。 | 用另一个 `--port` 启动服务器，隧道使用同一个端口号。 |
| 登录失败：*This browser origin is not allowed.* | 浏览器端口与服务器端口不一致，或 `MARKOV_APP_URL` 指向别处。 | 隧道两端使用同一端口，或把该地址加入 `MARKOV_ALLOWED_ORIGINS`。 |
| 启动信息提示登录链接使用 `MARKOV_APP_URL=…`，*not this port*。 | `.env` 为这个服务器写了另一个地址。 | 除非有代理在提供那个地址，把 `.env` 中的 `MARKOV_APP_URL` 改成服务器打印的地址。 |
| 启动信息提示模型不可达。 | 模型接口未运行，或从服务器所在机器无法访问。 | 运行 `uv run markov doctor`，修正 `MARKOV_MODEL_*`，或先用 `MARKOV_MODEL_PROVIDER=mock` 体验。 |
| **Request agent analysis** 中没有可选的 Agent，或命令行提示 *This agent is not a participant in the exploration.* | 这里没有能回答问题的 Agent，或 handle 写错了。 | 在 **People & agents** 中添加你的 Agent（第 2 步），并使用它的 handle。 |
| Agent 任务失败。 | 真实模型调用失败；Markov 如实显示失败，不会编造回答。 | 打开任务查看错误，检查 `markov doctor` 后重新提问。 |
| `markov: command not found` | uv 的工具目录不在 `PATH` 中。 | 运行 `uv tool update-shell`，或在克隆目录中使用 `uv run markov`。 |
| 命令行提示 *Cannot reach Markov at … Check the server or SSH tunnel.* | 服务器已停止、隧道已断开，或命令行运行在另一个节点上。 | 启动服务器并保持隧道运行；在集群上使用服务器所在的节点。 |
| 命令行提示 *Your session has expired or was revoked. Sign in again.* | 30 天的设备凭据已过期或被撤销。 | 重新运行 `markov login --url …`。 |
| `markov runner start --once` 显示 `No eligible work is queued.` | 没有发给这个 runner 对应 Agent 的任务。 | 先在浏览器中或用 `markov ask` 向该 Agent（`@handle`）提问。 |
| Perlmutter 上的服务器停了。 | 作业结束，或登录会话关闭。 | 重新启动；除非数据放在已被清理的 scratch 上，`.markov/` 中的数据仍然保留。 |

## 命令速查

| 要做的事 | 命令 |
| --- | --- |
| 启动或重启服务器 | `uv run markov up --demo` · `uv run markov serve [--port N]` |
| 关闭演示入口 | `uv run markov up --no-demo` |
| 检查模型与档位 | `uv run markov doctor` |
| 安装并登录 | `uv tool install .` · `markov login --url http://localhost:8000` |
| 查找 ID | `markov projects` · `markov workspace list --project ID` |
| 运行示例研究 | `markov studio example --project ID --execute-local --yes` |
| 就一张图提问 | `markov studio ask WS @agent "…" --publication FIGURE_ID --wait` |
| 就当前检查点提问 | `markov ask @agent "…" --workspace WS [--peer @rev] [--skill NAME] --wait` |
| 查看探索简报 | `markov brief WS [--since-last --mark-seen]` |
| 跟踪任务 | `markov task status TASK_ID --wait` |
| 分享文件 | `markov checkpoint preview …` · `markov checkpoint publish --workspace WS` |
| 查看技能或常驻规则 | `markov skill list --project ID` · `markov standing list --workspace WS` |
| 查看 Inbox 或分组摘要 | `markov inbox` · `markov inbox --digest` |
| 运行 connector 或 ACP runner | `markov runner enroll --agent ID` · `markov runner enroll-acp --agent ID --profiles ./acp.toml` · `markov runner start [--stop-on-drift]` |
| 备份 SQLite 服务器 | `uv run markov backup` |

## 接下来

- [MarkovStudio 研究指南（英文）](studio.md)：为你自己的研究编写定义、计划、图和研究检查点；
  中文验收步骤见 [MarkovStudio 中文验收](studio.zh-CN.md)。
- [CLI、MCP 与 runner](connectors.md)：桌面工具、技能、常驻请求、recipe、ACP 编程代理和远程 runner。
- [从本地起步，再共享给团队（英文）](local-to-group.md)：将本地探索连同溯源记录显式提升到团队中心（`markov share`）。
- [MarkovStudio 桌面端](opencode-desktop.zh-CN.md)：在基于固定版本 OpenCode V2
  Rust/Rune 引擎的私有 Agent 会话旁使用同一套界面。
- [架构](architecture.md)与[术语表](glossary.md)：每种状态的确切含义。
