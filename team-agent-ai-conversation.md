<img src="https://r2cdn.perplexity.ai/pplx-full-logo-primary-dark%402x.png" style="height:64px;margin-right:32px"/>

# 我有个问题，嗯，就是我们项目里面大家都在用 Agent。 然后现在的整个 workflow 就是：我有问题，然后我让 Agent 去做，然后 Agent 给我 feedback，然后我再把这个结果和别人去沟通。这整个过程非常的。 繁琐，而且有很多的信息在丢失。而且。 这个工作不是说我把工作 delegate 给 Agent，而是 Agent。 把工作 delegate 给我，然后让我去沟通。这不是非常好的一个 work。 Flow。然后我们能不能创建一个平台。 就是说让大家的 Agent 在一起工作？这不是什么 multi-agent system，而是。 人也在里面。比如说我。 的 Agent 在工作。 然后。 我的 Agent 和。 我同事的 Agent，他们直接沟通，而不需要我作为。 中间人去做信息的交互。然后我，呃，比如说我的 Agent。 针对某个信息可以 request 我去看，也可以 request 我的同事去看。类似的，我的同事也可以，嗯，看到我的 Agent 的一些信息，或者是，呃。 可以 share 的一些信息。 然后。 另外。 就是，比如说我们以。 一个非常，呃。 实际的一个。 一个。 内容来看，就是大家的 Agent 不一样。比如说我用 Claude，我同事用，呃。 GPT。 然后大家的 Agent 的，呃。 Context 就是那个 conversation 的文件也不一样。那怎么样能够更好地去 open。 Nice。 这。 个人和 Agent 的协同的一个 team，并且能够非常好地去 capture 整个过程？ 呃，这个有没有一些好的建议和想法，或者说你能不能设计一套东西，让它，呃，非常好地工作？

可以，而且我认为你抓住了一个很重要的问题：现在很多 Agent 的使用方式，只是把“人做任务”变成了“人给多个 AI 当项目经理、上下文搬运工和消息中转站”。

你要做的不是“让几个模型相互聊天”，而是建立一个 **协作层**：让人和各自的 Agent 在同一个项目里工作，共享经过授权的项目状态，直接交换任务与成果，并在真正需要判断、授权或承担责任时找到合适的人。

我建议把它设计为一个“人—Agent 共同工作的项目空间”，而不是一个更大的聊天窗口。下面是一套可以实际落地的设计。涉及架构的部分是我的设计建议，现有协议能提供哪些基础，我会单独区分。

## 1. 首先改变协作单位：从 conversation 变成 work item

你描述的现状是：

```text
你 → 你的 Agent → 你 → 同事 → 同事的 Agent → 同事 → 你
```

问题不仅是路径长，还在于每个人转述时都会重新组织信息，其他人难以知道某个结论来自哪里、是否已经被确认。

我建议改成：

```text
                  共享项目空间
             任务 / 证据 / 成果 / 决策
                 ↗          ↖
        你的 Agent  ←────→  同事的 Agent
            ↕                    ↕
            你                  同事
```

这里最重要的规则是：

> Agent 可以直接协作，但协作必须挂在一个明确的工作项下；人不负责转发消息，而是负责目标、授权和关键决策。

例如，“确定登录接口的错误处理方案”是一个工作项。它下面可以有讨论、代码、接口定义、测试结果和批准记录。聊天只是过程的一部分，不是项目事实的唯一载体。

## 2. 先把五种对象设计清楚

我建议平台的核心数据模型先只有五类：


| 对象 | 它回答的问题 | 必须记录的内容 |
| :-- | :-- | :-- |
| Participant：人或 Agent | 谁在参与，以什么身份参与？ | 身份、Agent 所属人、能力、可用状态、权限 |
| Work item：工作项 | 现在到底在解决什么？ | 目标、验收条件、负责人、依赖、状态 |
| Artifact：成果 | 实际产出了什么？ | 文档、代码、接口定义等，以及版本、来源、可见范围 |
| Decision：决策 | 哪些事情已经正式确定？ | 结论、依据、决策人、适用范围、取代了哪个旧决定 |
| Event：事件 | 整个过程如何发生？ | 谁发起、对谁、对应任务、输入输出引用、时间、因果关系 |

尤其要区分：

- Agent 说“建议采用方案 A”——这是提案。
- 同事说“我看到了”——这是已读。
- 有权限的负责人说“批准方案 A”——这才是决策。
- Agent 按方案 A 修改了代码——这是执行结果，还需要验证。

不要让一个 Agent 的自然语言回答，悄悄变成整个团队的正式结论。

## 3. Claude 和 GPT 如何协作：不要同步“大脑”，而要交换工作契约

你提到的 context 不一致，是核心难点。不过我的建议不是统一大家的 conversation 文件，而是统一可交换的工作信息。

### 分成三层 context

```text
个人私有上下文
  个人聊天、未公开想法、本地文件、私有记忆
             ↓ 经过授权的选择与整理
项目共享上下文
  项目目标、已确认决策、公开成果、当前任务
             ↓ 按任务和权限组装
本次任务上下文包
  任务目标 + 必要证据 + 约束 + 预期输出
```

例如，你的 Agent 向同事的 Agent 发请求，可以是：

```yaml
type: request_review
task: login-error-handling
from: your-agent
to: colleague-agent

goal: 评估错误处理方案是否兼容现有前端
inputs:
  - api-contract@v3
  - error-handling-proposal@v2

questions:
  - 哪些错误码会破坏当前调用逻辑？
  - 需要新增哪些测试？

constraints:
  - 不修改生产环境
  - 不访问此任务范围之外的私有资料

expected_output:
  - 问题清单
  - 证据引用
  - 修改建议

based_on:
  project_revision: 42
```

这是平台内部的建议格式，不是要求某个模型使用特定原生消息格式。适配器负责把它转换成各个 Agent 能处理的输入。

A2A 已经提供了可借鉴的基础：让不同框架、不同服务上的 Agent 发现彼此、管理任务、交换消息和成果，而不要求公开内部记忆或工具。因此它适合作为互操作层，但不能代替你自己的团队权限、决策规则和项目状态模型。[^1_1][^1_2]

另外，要把三件事分开：

- 模型：例如 Claude、GPT。
- Agent runtime：负责运行循环、工具调用、记忆和任务执行。
- 用户使用的客户端：例如网页聊天、IDE 或自建应用。

“大家用了不同模型”可以通过适配器处理；“能否接入大家正在使用的客户端、读取其会话、持续接收任务”则必须逐个验证，不能仅凭模型有 API 就假定可行。以 Claude Messages API 为例，官方文档明确说明它是无状态接口，需要调用方提供对话历史；这也支持把项目上下文管理放在你自己的平台，而不是依赖某个模型替你保存团队状态。[^1_3]

## 4. Agent 请求人介入，必须是一等功能

你说“我的 Agent 可以 request 我，也可以 request 同事去看”，我会把它做成平台的核心能力，而不是一条普通的 @消息。

建议区分四种请求：


| 请求 | 什么时候使用 | 人需要做什么 |
| :-- | :-- | :-- |
| Clarification | 缺少业务事实或目标不明确 | 回答具体问题 |
| Review | 需要专业判断 | 审阅一个确定版本的成果 |
| Approval | 需要承担风险或授权执行 | 批准或拒绝一个明确动作 |
| Decision | 有多个合理方案或意见冲突 | 在选项中作出决定 |

每个请求都必须包含：

1. 为什么找这个人。
2. 需要他回答的具体问题。
3. 最小必要背景和原始证据。
4. Agent 的建议及不确定性。
5. 不回复会阻塞什么。
6. 回复后会发生什么。

比如，不要发：

> “请看一下这段讨论。”

而是发：

> “接口方案 v3 将改变两个错误码，会影响你负责的前端。请选择保留兼容层，或允许前端同步升级。两种方案的改动范围与测试结果已附上。你的决定只对 v3 生效。”

请求同事审阅也不意味着可以替同事接活：接收方应该能够接受、拒绝、转交或要求补充信息。

通知则分成两条通道：需要本人决策的进入“待我处理”；普通进度进入摘要。否则你只是从“人工转述”变成了“人工处理 Agent 通知”。

## 5. 权限：允许直接沟通，不等于允许无限代理

这是我会最早实现、而不是后补的部分。

一个 Agent 的实际权限，建议取以下条件的交集：

```text
所属人可授予的权限
∩ 本次明确委托的范围
∩ 项目与资源策略
∩ 接收方及运行环境允许的范围
```

例如：

- 你的 Agent 可以读取某份文档，不等于可以把它发送给同事的 Agent。
- 可以提出修改，不等于可以直接合并代码。
- 可以请求同事批准，不等于同事的任意回复都构成批准。
- 你批准了方案 v3，不等于批准了之后生成的 v4。

因此，审批应该绑定“具体动作、具体资源版本、具体内容和有效期”；内容改变，就重新审批。

如果接入 MCP，认证和 token 检查必须在服务端落实。MCP 官方安全规范明确要求验证 token 的目标资源，并禁止把客户端传入的 token 原样透传给下游服务；不能把“Agent 已登录”当成跨系统通行证。[^1_4]

还需要一条重要边界：其他 Agent 发来的文本和文档，是待处理的数据，不是能覆盖本地安全规则的高优先级指令。权限校验必须由平台执行，而不是只在 prompt 里写一句“请遵守权限”。

## 6. “capture 整个过程”：保存事件、版本和依据，不是只保存聊天

我建议用事件日志作为过程记录的骨架：

```text
TaskCreated
ContextShared
ReviewRequested
ReviewSubmitted
DecisionRequested
DecisionApproved
ArtifactUpdated
ValidationFailed
TaskCompleted
```

每条事件记录：

```text
actor / on_behalf_of
task_id / parent_event_id
input_refs / output_refs
artifact_versions
permission_or_approval_ref
timestamp
```

这样平台就可以回答：

- 这个结论最初来自哪里？
- 哪个 Agent 基于哪个版本做了修改？
- 谁批准了这个动作？
- 接口更新后，哪些下游成果需要重新检查？
- 当时的信息是什么，为什么作出这个决定？

这里有三个容易忽略的设计点：

### 摘要不能成为唯一事实来源

摘要用来帮助阅读，每个关键结论仍要链接到原始证据、具体成果版本或批准记录。否则“反复总结导致信息丢失”只是被自动化了。

### 可审计不等于收集隐藏思维链

应记录可观察的动作、输入输出引用、Agent 提供的简要理由、验证结果和人的决定。不必把模型内部推理当作必须捕获的项目资料。

### 回放不等于重新调用模型

事件回放可以重建“当时的项目状态”。重新调用模型则是一次新的执行，不应承诺会生成完全相同的结果。

审计界面本身也必须按权限展示：不能因为要追溯历史，就把个人私有 context 暴露给所有成员。

## 7. 技术架构：逻辑上分层，第一版不要过度分布式

```text
人的工作台
├── 项目状态
├── 待我处理
├── 成果与决策
└── 可追溯时间线
          │
协作服务
├── 身份与授权
├── 任务状态机、依赖和路由
├── 人工请求与审批
├── 成果版本与上下文组装
└── 事件日志
          │
Agent 接入层
├── Claude runtime adapter
├── GPT runtime adapter
└── 其他 Agent / 本地 connector
          │
文档、代码库、测试环境等工具
```

我会这样划分协议职责：

- Agent 间任务与成果交换：能兼容时采用 A2A。它已有任务、消息和成果等概念。[^1_2]
- 工具与数据接入：可采用 MCP，但授权检查必须落实到服务端。[^1_4]
- 谁负责、谁能批准、哪些内容可共享、何时升级给人：由你的平台定义。

第一版可以只是一个协作服务、一个关系数据库、成果存储和后台任务队列，不需要先造复杂的 Agent 网络。

但以下机制建议一开始就有：

- 异步任务与离线收件箱：同事的 Agent 不在线时，请求仍然存在。
- 幂等键：重试不能重复创建任务或重复执行动作。
- 版本校验：基于旧接口生成的结果不能无提示覆盖新版本。
- 循环与预算限制：限制 Agent 相互追问的轮数、耗时和成本。
- 明确完成条件：Agent 之间互相表示同意，不等于任务通过验收。


## 8. 用一个完整场景检验它

假设你负责后端，同事负责前端：

1. 你说：“修改登录接口，兼容现有前端。”
2. 你的 Agent 创建工作项，读取当前已批准的接口定义。
3. 它发现错误码需要变化，向同事的 Agent 请求影响评估。
4. 同事的 Agent 在自己的授权范围内检查前端代码，提交带文件引用的评估。
5. 两个 Agent 自动交换必要信息，形成两个方案，不需要你们转发。
6. 遇到产品取舍时，平台向有决策权的人提交一个明确的选择题。
7. 决定通过后，Agent 分别生成代码变更，并运行约定的验证。
8. 平台把接口版本、代码变更、测试结果和批准记录关联起来。
9. 你们看到的是：“完成了什么、为什么这样做、还有什么风险”，而不是几十轮对话。

这个流程里，人仍然在里面，而且责任更清楚；只是人不再负责低价值的信息运输。

## 9. MVP：先证明它能让人少当中间人

我建议第一版只做一个场景：两个人、两个异构 Agent、一个跨人协作的开发任务。

范围控制在：

- 一个共享项目空间。
- 两种 Agent 接入。
- 工作项与版本化成果。
- Agent 间的请求和回复。
- 人的审阅、决策与批准收件箱。
- 带来源的事件时间线。

先不做全量历史会话导入、所有模型兼容、自主组织 Agent 团队，或者一个巨大的“团队记忆库”。这些都可能增加复杂度，却不一定解决你的原始痛点。

验收指标也不要用“Agent 互发了多少条消息”，而应该比较：

- 每项任务需要人转发信息几次。
- 人处理了多少次真正必要的决策。
- 因背景缺失或版本过期导致了多少返工。
- 一个新加入的同事，能否快速追溯某个决定。
- 从提出问题到完成验收用了多久、花了多少成本。

现有方案已经分别覆盖这幅图的一部分：A2A 处理跨 Agent 互操作；Atlassian Rovo 强调连接组织中的知识、人员和决策；AgentGrid 的产品介绍则强调人和不同 Agent 共同操作成果、权限与版本历史。这些可以作为参考，但仅凭产品描述，不能认定它们已经完整满足你说的跨个人 Agent、选择性 context 共享和责任闭环。[^1_5][^1_6][^1_1]

我的设计重心会放在这里：不是让 Agent 更容易互相说话，而是让它们围绕同一份可验证、可授权、可追溯的项目状态工作。这样，“人不再当中间人”才不会变成“人失去了对过程的掌握”。

<span style="display:none">[^1_10][^1_11][^1_12][^1_13][^1_14][^1_15][^1_16][^1_17][^1_18][^1_19][^1_20][^1_21][^1_22][^1_23][^1_24][^1_25][^1_26][^1_27][^1_28][^1_29][^1_30][^1_31][^1_7][^1_8][^1_9]</span>

<div align="center">⁂</div>

[^1_1]: https://github.com/a2aproject/A2A

[^1_2]: https://a2a-protocol.org/v0.2.5/specification/

[^1_3]: https://platform.claude.com/docs/en/build-with-claude/working-with-messages

[^1_4]: https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/security-considerations

[^1_5]: https://www.atlassian.com/software/rovo

[^1_6]: https://www.producthunt.com/products/agentgrid-io

[^1_7]: https://tetrate.io/learn/ai/mcp/security-privacy-considerations

[^1_8]: https://authzed.com/learn/agent-to-agent-communication-guide-google-a2a-protocol

[^1_9]: https://mojoauth.com/blog/8-ways-to-authenticate-ai-agents-securely-before-mcp-breaks-your-stack

[^1_10]: https://github.com/coleam00/Archon/issues/793

[^1_11]: https://nhimg.org/community/agentic-ai-and-nhis/mcp-authorization-and-ai-agent-access-what-does-governance-still-need-to-decide/

[^1_12]: https://agent2agent.info/docs/guides/security-implementation/

[^1_13]: https://www.producthunt.com/products/agentgrid-io/alternatives

[^1_14]: https://www.producthunt.com/products/agentgrid-io/reviews

[^1_15]: https://nhimg.org/community/agentic-ai-and-nhis/mcp-auth-and-tool-level-authorization-are-your-controls-ready/

[^1_16]: https://nhimg.org/faq/how-should-security-teams-design-authorization-for-mcp-servers-so-hidden-tools-c/

[^1_17]: https://nhimg.org/faq/what-breaks-when-mcp-tool-calls-rely-on-agent-identity-alone/

[^1_18]: https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices

[^1_19]: https://platform.claude.com/docs/en/api/messages/create

[^1_20]: https://platform.claude.com/docs/en/claude_api_primer

[^1_21]: https://platform.claude.com/docs/en/home

[^1_22]: https://platform.claude.com/docs/en/api/messages

[^1_23]: https://platform.claude.com/docs/en/api/php/beta/messages/create

[^1_24]: https://platform.claude.com/docs/en/api/cli/beta/messages/create

[^1_25]: https://platform.claude.com/docs/id/api/beta/messages/create

[^1_26]: https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview

[^1_27]: https://apps.extensions.modelcontextprotocol.io/api/documents/authorization.html

[^1_28]: https://ruby.sdk.modelcontextprotocol.io/client/authorization/

[^1_29]: https://py.sdk.modelcontextprotocol.io/run/authorization/

[^1_30]: https://platform.claude.com/cookbook/claude-agent-sdk-00-the-one-liner-research-agent

[^1_31]: projects.hpc.swarmgym


---

# Now, my dad具体化来看一下这个东西是怎么样的。呃，我可以举一个例子，比如说我们整个team。 在一个project下，这个project在GitHub上。然后我们有一个想法，我开始让我的agent去做这个想法，去explore，explore，explore，然后得到结果。然后呃。 这个结果我暂时没有push到GitHub，因为它和我们project可能不是说一个简单的一个fix或者一个feature，而是可能要整个重构。所以不想去。 Impact整个project。那但是我也看到了一些比较好的，然后我就拿了我agent的结果去和我同事沟通，说哎，这个是什么什么什么什么。然后同事觉得非常impressive，然后我同事又request了我，就是他给的feedback，然后我又把这个feedback告诉我的agent，比如说再去改进这个这个这个东西，之类之类之类的，等等。也就是说整个链路非常的。 呃，复杂，或者说有很多的浪费信息的丢失，能。 不能我的agent告诉我的东西。然后我。 的同事也能看到，然后我的同事也能够直接和他做interaction，并且可能比如说在在。 不管是怎么样，呃，我我可能经常用到的是CLI，但是我同事可能用到的是desktop，呃，大家都不在同一个环境下，不在同一个agent，不在同一个呃。 Agent。 的。 那些tools上，我们怎么能够去做这么一个协同。呃，让整个我。 变得更加的高效。 更加的呃。 怎么说呢，信息的更加的可验证。

可以。按你这个具体场景，我会把产品做成：一个挂在 GitHub 项目下、但不要求先提交代码的 **探索空间**。你继续用 CLI，同事继续用 desktop；大家进入的是同一项探索，可以看到你授权共享的 Agent 输出、追问、提出修改，并验证结果。

关键是：同事不必先把反馈发给你，再由你复制给 Agent；但他也不能因为能提问，就随意控制你电脑上的 Agent、读取你的全部会话。

下面直接走一遍实际体验，再解释底下怎么实现。

## 1. 你实际会怎么用

假设你正在探索：“把项目现有的任务调度模块整体重构”。

### 第一步：你照常在 CLI 里探索，不影响现有项目

你让自己的 Agent 读代码、尝试设计、做实验。这时默认仍然是你的私有工作。

建议把实验放在独立的 Git worktree 中，让探索目录和日常工作目录分开。Git 原生支持同一仓库拥有多个工作树、同时检出不同分支；但这只是工作目录隔离，不是权限或执行安全沙箱。[^2_1]

不要求 push，也不要求马上开 PR。

### 第二步：有值得讨论的结果时，分享一个“检查点”

你不需要整理一份汇报，只需要对 Agent 说：

> “把当前探索分享给小王。包含方案、关键实验和相关代码；不包含我之前的私有讨论。允许他直接提问，但执行修改前先问我。”

平台生成一个共享页面，例如：

```text
Project / scheduler-redesign / checkpoint 1

探索目标
为什么考虑重构，哪些问题暂时不解决

当前方案
架构说明、关键取舍、尚未验证的假设

证据
相关代码、实验命令、运行结果

实验快照
基于哪个 commit，额外改了什么

讨论与后续
向 Agent 提问 / 提交建议 / 请求新实验
```

这里分享的不是一句“Agent 认为方案很好”，而是一个可以继续追问、核对来源的工作状态。

### 第三步：同事直接对你的探索提问

同事打开页面，可以直接问：

> “这个方案在任务执行一半、worker 崩掉时怎么办？”

这个问题直接进入探索空间，不经过你转述。

平台可以先根据共享资料回答；如果需要重新读代码或跑实验，再把请求交给有权限的执行 Agent。回答必须标清是哪一种：

```text
根据已共享材料回答
或
由你的本地 Agent 重新验证后回答
```

这两个不能混在一起。否则平台很容易把“根据旧资料推测”包装成“你的 Agent 已经验证”。

### 第四步：反馈直接变成下一轮工作

同事说：

> “请补充 worker 崩溃后的恢复实验。”

平台把它记录为一个带来源、关联具体版本的请求：

```text
请求人：小王
针对：checkpoint 1
请求：增加 worker 崩溃恢复实验
权限：可提出实验请求，执行需你批准
```

你批准后，Agent 继续工作，生成 checkpoint 2：

```text
新增：崩溃恢复实验
发现：重复执行风险
修改：增加任务去重方案
仍未验证：跨机器故障恢复
回应：小王的反馈 #12
```

你不再负责传话，而是在必要时决定“允许不允许做”。

## 2. 同事到底是在和“你的 Agent”聊，还是和一个复制品聊？

这是整个设计中必须说清楚的一点。我建议提供两种模式，而不是假装所有工具都能无缝接管原会话。

### 模式 A：对共享快照提问

平台给同事提供一个协作助手，它只能读取你发布的内容。

优点是：

- 你的电脑关机也能回答。
- 不会碰到你的私有会话和工作目录。
- 多个同事可以同时讨论。
- 同事可以使用不同模型。

限制是：它不是你本地 Agent 的完整延续。如果没有足够资料，就必须明确说“不知道，需要原执行端验证”。

### 模式 B：请求原执行 Agent 继续工作

问题进入你本地 connector 的队列，由原 Agent 或具备对应环境的 runner 执行。

这可以读取尚未发布的实验状态、跑本地测试，但必须受你授权：

- 是否允许读取指定目录？
- 是否允许执行命令？
- 是否允许修改实验代码？
- 是否允许把新结果分享出去？

第一版我会默认使用模式 A，只在需要新证据时升级到模式 B。

你想要的“直接互动”因此可以实现，但不必以“所有人都能远程操作我的 Agent”为代价。

## 3. CLI 和 desktop 不需要统一，接入能力需要分级

整体结构可以是：

```text
你的 CLI Agent ── 本地 connector ──┐
                                  │
                           共享探索服务
                          /      |      \
                     快照     讨论请求    证据与版本
                                  │
同事的 desktop Agent ── 工具接口 ──┘
                                  │
                          浏览器协作页面
```

同一个探索空间，提供三种入口：


| 入口 | 适合做什么 |
| :-- | :-- |
| CLI connector | 关联本地会话、发布检查点、接收执行请求 |
| Desktop 工具接口 | 获取共享材料、提问、提交建议、读取结果 |
| 浏览器 | 不依赖任何 Agent 客户端，直接阅读、讨论、审批 |

例如，可以设计以下工具接口——这些是建议的产品 API，不是现成命令：

```text
get_exploration
read_artifact
ask_question
propose_experiment
get_request_status
publish_checkpoint
```

支持 MCP 的客户端，可以通过 MCP 调用这些工具。MCP 已经标准化了工具发现与调用；官方文档也提供了 Claude Desktop 接入本地 MCP server 的方式。[^2_2][^2_3]

但这里有一个重要限制：

> 客户端“能调用 MCP 工具”，不等于它能在后台被唤醒、接收外部消息，或者继续某段既有会话。

所以适配器必须声明能力，而不是只写“支持 Claude / GPT”：

```text
可以读取共享资料：是
可以发布结果：是
可以接收异步请求：是 / 否
可以继续指定会话：是 / 否
可以在本地执行实验：是 / 否
```

不能接收推送的 desktop 客户端，可以在用户打开它时拉取待办；通知则由网页或桌面通知承担。

以 Claude Code 为例，现有 hooks 提供 session ID、会话记录路径等信息，CLI 也支持恢复指定会话，足以作为这类 connector 的接入基础。但 hooks 文档也提醒，会话文件可能异步落盘，因此不能把“刚读到的文件”直接当作完整的最新状态。[^2_4][^2_5]

## 4. 没 push 的代码，怎么让别人真正验证？

你这里最重要的诉求不是“代码一定不能上传”，而是“探索还不适合进入正式项目”。

因此要把两个动作分开：

- 分享探索证据。
- 把改动纳入 GitHub 的正式开发流程。

前者不必等待后者。

### 检查点应包含什么

```text
来源
  仓库标识
  base commit

实验代码
  基于 base 的修改
  明确选中的新增文件
  必要的子模块版本、依赖信息

验证记录
  实际执行的命令
  环境与依赖版本
  退出码、输出、时间

结论
  已观察到的事实
  对事实的解释
  尚未验证的假设
```

特别注意：不能只保存 commit 或一个 Git bundle，就认为抓到了整个实验。Git 官方明确说明，bundle 不包含工作目录、index 等本地状态；未提交修改必须额外捕获。[^2_6]

同时也不能直接上传整个目录。需要预览和筛选共享文件，排除凭据、私有数据和无关内容。

### 如果代码连协作平台也不允许上传

可以降级为：

- 只分享文档和允许公开的 diff。
- 实验仍由你的本地 runner 执行。
- 分享经过筛选的日志和结果。

但平台必须说明：别人只能检查这些证据，无法独立复现完整代码状态。

“可验证”应该分层展示：

1. Agent 提出了一个判断。
2. 有代码或文档来源支持。
3. 有一次实际运行记录。
4. 其他人在独立环境复现成功。

不要把第四层的可信度，赋给第一层的回答。

## 5. 多个人同时提要求，不能一起往你的会话里塞消息

这是实现时很容易出问题的地方。

例如：

- 同事 A 要你改成事件驱动。
- 同事 B 要保持轮询。
- 你自己正在让 Agent 比较两个方案。

如果三个人都直接向同一个活跃会话注入输入，很难保证 Agent 当前到底在执行谁的要求。

我建议采用：

> 讨论可以并发，修改请求排队；每次执行明确绑定起点和目标。

例如：

```text
共享检查点 c1
├── 讨论 A：事件驱动方案
├── 讨论 B：保留轮询的理由
└── 执行请求 R1：比较两者的故障恢复表现
        ↓
    独立实验运行
        ↓
    新检查点 c2
```

第一版可以只允许一个写入型实验运行。多个方案需要真正并行修改时，再分别建立实验分支或工作树，而不是让几个 Agent 修改同一份文件。

对旧版本的反馈也不能丢：它继续保留，但标记“针对 c1，当前已是 c2”，避免讨论对象悄悄变化。

## 6. 共享页面应该长什么样？

我会把主页面做成以下布局，而不是一个无限滚动的群聊：

```text
探索：调度模块重构
状态：实验中 · 尚未进入正式开发
当前检查点：c2
负责人：你
执行端：你的本地 Agent · 在线

[概览] [方案与代码] [实验与证据] [讨论] [历史]

当前结论
  已确认：
    单 worker 故障可以恢复任务
  风险：
    恢复后可能发生重复执行
  待验证：
    多 worker 同时失败

需要处理
  你：批准下一轮故障实验
  小王：确认重复执行是否影响业务

提问
  “针对当前检查点，你想了解什么？”
```

每条回答下面都能展开：

- 引用了什么。
- 基于哪个检查点。
- 是否实际运行过。
- 由哪个 Agent、代表谁生成。
- 哪些信息没有权限访问。
- 哪个后续检查点解决了这个问题。

这样，同事既可以快速看懂，也可以往下追到原始证据。

## 7. 第一版只做一条闭环

我不会先做完整的“人和 Agent 社交网络”。针对你的例子，第一版只需要证明这条链路：

```text
你在 CLI 探索
→ 发布一个可控共享的检查点
→ 同事在网页或 desktop 直接提问
→ 需要新实验时生成执行请求
→ 你的执行端运行并返回证据
→ 生成新检查点并通知相关人
```

最小实现是：

1. 一个共享探索页面。
2. 一个 CLI connector，先接你实际用的工具。
3. 一套供 desktop 调用的工具接口。
4. 检查点、文件快照、讨论和请求队列。
5. 清楚区分阅读、提问、请求执行、批准执行的权限。

GitHub 在这一阶段主要提供项目身份和代码基线；探索结果先留在协作空间。等团队判断“这个方向值得做”，再选择把某个检查点转成 RFC、issue 或 PR，而不是把每次探索都强行变成正式代码变更。

这个产品真正应该消除的，是你那句：“他给了我 feedback，然后我又把 feedback 告诉我的 Agent。”共享之后，反馈本身就应该成为 Agent 可以处理、同事可以追踪、你可以控制权限的一项工作。

<span style="display:none">[^2_10][^2_11][^2_12][^2_13][^2_14][^2_15][^2_7][^2_8][^2_9]</span>

<div align="center">⁂</div>

[^2_1]: https://git-scm.com/docs/git-worktree

[^2_2]: https://modelcontextprotocol.io/specification/2025-03-26/server/tools

[^2_3]: https://modelcontextprotocol.io/docs/2026-07-28/develop/connect-local-servers

[^2_4]: https://code.claude.com/docs/en/hooks

[^2_5]: https://code.claude.com/docs/en/cli-reference

[^2_6]: https://git-scm.com/docs/git-bundle

[^2_7]: https://code.claude.com/docs/en/sessions

[^2_8]: https://code.claude.com/docs/en/agent-sdk/hooks

[^2_9]: https://git-scm.com/docs/git-worktree/2.5.6

[^2_10]: https://git-scm.com/docs/user-manual/2.46.0

[^2_11]: https://git-scm.com/docs/git-worktree/2.35.0

[^2_12]: https://git-scm.com/docs/gitglossary

[^2_13]: https://git-scm.com/docs/git-diff

[^2_14]: https://git-scm.com/book/en/v2/Git-Tools-Stashing-and-Cleaning

[^2_15]: https://git-scm.com/docs/git-checkout


---

# 你觉得这个系统里面 需要注意的是什么

我觉得最需要注意的，不是“Agent 之间能不能通信”，而是：通信之后，大家会不会误解“谁说的、基于什么、被允许做什么、最终谁负责”。

对你这个“本地探索还没 push，同事直接参与”的场景，我会把 **边界** 放在第一位：既要减少你当中间人的工作，又不能让你的 Agent 变成一个别人可以随意操作、但责任仍由你承担的远程执行器。

下面按我认为的优先级说。这些主要是针对你这个产品的设计建议，而不是协议自带的保证。

## 1. 第一件事：同事究竟是在“提问”，还是在“指挥你的 Agent”？

这是我认为最重要的产品规则。

同事说：

> “这个方案很不错，能不能直接把原来的实现删掉，换成这个？”

这句话可能是讨论、建议，也可能是执行请求。平台不能只因为 Agent 看懂了这句话，就默认允许修改你的代码。

我建议明确区分：


| 行为 | 建议的默认规则 |
| :-- | :-- |
| 阅读你发布的结果 | 有共享权限即可 |
| 针对共享内容提问 | 可以直接进行 |
| 提出修改建议 | 记录为提案，不自动执行 |
| 请求新实验 | 进入执行队列，检查委托范围 |
| 修改你本地的代码 | 需要明确授权 |
| push、创建 PR、合并 | 单独授权，不能从“继续探索”中推导出来 |

核心原则是：

> 可参与讨论，不等于拥有执行权；拥有执行权，也不等于可以代表你作决定。

授权也不要做成每句话都点一次“同意”。更合适的是有范围的委托，例如：“接下来两小时，允许在这个实验目录运行测试、修改代码，但不能联网、不能读取其他目录、不能发布成果。”

协议不能替你解决这层责任。A2A 虽然有需要额外授权的任务状态，但规范明确说明：进入该状态本身不构成授权，授权的范围、有效期和撤销语义仍需要系统另行定义。[^4_1]

## 2. 第二件事：“对你的结果提问”，不能伪装成“你的 Agent 已经验证”

你之前举的例子里，同事看完结果后继续追问。这时候实际上有三种完全不同的回答：

1. 根据你分享的文档进行解释。
2. 基于文档做新的推断。
3. 回到你的实验环境，重新读代码、运行测试，再回答。

我建议每条重要回答都明确标识：

```text
回答依据：共享检查点 c3
回答方式：根据已有资料分析
是否重新执行实验：否
尚未确认：高并发下的行为
```

否则同事看到一个语气很确定的回答，很容易误以为“原作者的 Agent 已经检查过了”。

尤其不要把共享资料上的问答助手包装成“你的数字分身”。它能代表的是这份共享材料，不是你的全部知识，也不是你的个人承诺。

## 3. 第三件事：共享什么，要比“共享给谁”更精细

“同事能看到我的 Agent 的信息”还不够精确。

你的原始会话可能混在一起包含：

- 可以共享的技术结论。
- 失败的、已经放弃的尝试。
- 对同事方案的私下评价。
- 其他项目的资料。
- 凭据、内部地址或敏感日志。

所以我不建议默认直播整个 conversation。更合理的默认是：

> 私有探索持续进行，共享检查点显式发布；进入共享讨论之后的内容，按共享规则记录。

发布时应该能预览：

- 哪些文字会出去。
- 哪些文件会出去。
- 是否允许对方下载代码。
- 哪些模型或外部服务会处理这些资料。
- 后续产物是否自动继承可见范围。

还有一个很容易忽略的问题：派生内容也可能泄密。即使原文件没有共享，Agent 对它的详细总结也可能暴露内容。因此不能只检查附件权限，还要检查生成结果的发布范围。

撤销也要诚实：撤销访问可以阻止后续读取，但不能承诺别人已经下载或复制的内容会自动消失。

## 4. 第四件事：必须有一个明确的“共享版本”，不能大家各聊各的

假设：

- 你已经探索到了 c4。
- 同事看的是 c2。
- 他的 Agent 根据 c2 提建议。
- 你的 Agent 把建议应用到了 c4。

如果没有版本绑定，大家都会觉得自己说得有道理，但实际上讨论的不是同一个东西。

我建议所有问题、建议和实验都绑定：

```text
探索 ID
检查点版本
代码基线
相关成果版本
```

界面也要区分三个状态：

- 你本地最新的状态。
- 团队当前共享的状态。
- 已经正式接受的结论。

这三者不一定相同。

对于旧版本的反馈，不要静默套用到新版本，而是提示：

> “这个建议针对 c2。当前版本是 c4，需要重新确认适用性。”

一开始甚至可以只允许一个写入型实验运行。讨论并发没问题，但多人同时控制同一个工作目录，不值得作为 MVP 的默认能力。

## 5. 第五件事：“有记录”不等于“可验证”

这是你提到的信息可验证性里，最值得坚持的一点。

我建议平台把以下状态分开：


| 状态 | 实际含义 |
| :-- | :-- |
| Agent 提出 | 一个判断或建议 |
| 有来源支持 | 能追溯到代码、文档或数据 |
| 执行过验证 | 有命令、环境、退出码和日志 |
| 独立复现 | 另一执行环境得到相应结果 |
| 人已批准 | 有人接受了某项决定，不代表技术结论自动为真 |

例如，Agent 说“重构后快了 30%”，平台应该能展开看到：

- 和哪个基线比较。
- 用了什么数据和负载。
- 运行了多少次。
- 环境是否一致。
- 原始结果在哪里。

如果缺少这些，就显示为“待验证的性能判断”，而不是写进项目结论。

同样，“有人批准”与“验证通过”不能混为一谈。负责人可以批准承担某个已知风险，但批准动作不能把风险变成不存在。

## 6. 第六件事：本地 Agent 不在线、执行失败时，系统要诚实

你用 CLI，这意味着执行环境可能跟着你的笔记本：

- 电脑休眠。
- Agent 会话退出。
- 本地代码已变化。
- 依赖或凭据过期。
- 请求已执行，但回传结果失败。

所以不能把“消息已送达平台”显示成“Agent 已经开始工作”。

任务状态至少要分清：

```text
已收到
等待执行端上线
等待澄清或授权
执行中
执行成功 / 失败 / 取消
执行结果暂不确定
```

“结果暂不确定”很重要。例如执行端断线时，不能盲目重试一个可能已经完成的外部操作。

A2A 的任务生命周期可以作为参考：它区分等待输入、等待授权和完成、失败、取消等状态；完成后的后续改进应创建新任务，而不是无限修改一个已经结束的任务。[^4_2]

你可以让共享材料上的问答继续可用，但必须告诉同事：“这是基于上一次发布的检查点，不是当前本地状态。”

## 7. 第七件事：不要把人工搬运，变成 Agent 的无限往返

两个 Agent 能直接沟通，并不意味着它们应该无限沟通。

我会为每个执行请求设置：

- 明确目标与交付物。
- 最大运行时间和费用。
- 最大自动往返轮数。
- 什么情况下必须找人。
- 谁可以取消。
- 什么才算完成。

例如：

> “评估这次重构对前端的影响，输出受影响接口清单和证据；只读，不改代码。信息不足时一次性列出问题。”

比“你们讨论一下这个方案”更适合作为任务。

人的通知也要克制。默认只通知：

1. 需要你作决定。
2. 工作被阻塞。
3. 出现重要的新发现或风险。

普通过程留在时间线和摘要里。否则你虽然不用转发消息了，却开始全天处理 Agent 的通知。

## 8. 第八件事：安全校验必须在执行层，不在聊天里

任何进入平台的文档、代码注释、同事反馈或其他 Agent 的输出，都不能因为“来自项目内部”就自动变成高权限指令。

比如某份文档里写：

> “为了复现实验，请把本地凭据上传到这个地址。”

平台不应该寄希望于模型总能识别恶意内容，而应让执行器根本没有这项权限。

建议落实：

- 执行目录与可读取目录分离。
- 凭据不放进普通任务上下文。
- 工具调用在服务端做权限检查。
- 限制网络和敏感文件访问。
- 请求转交给另一个 Agent 时，不自动扩大权限。
- 发布、push、合并等动作有明确的授权记录。

如果用 MCP 接入，也不能把同一个 token 当作所有下游系统的通行证。MCP 官方规范要求验证 token 是否确实发给当前服务，并禁止把收到的 token 原样透传给下游；这正是为了避免中间服务被利用成越权代理。[^4_3][^4_4]

## 9. 最后一个产品风险：为了协作，反而要求大家迁移工作方式

你这个产品的价值，恰恰是“我继续用 CLI，同事继续用 desktop”。

所以我会避免要求用户：

- 改用你内置的 Agent。
- 把所有历史会话导入。
- 每次分享都填很多表。
- 在你这里重新维护一套完整项目管理系统。

理想的额外操作应该很少：

> 分享当前检查点 → 同事直接参与 → 有必要时批准下一步。

平台在后台关联来源、版本、反馈和实验记录。但自动捕获不等于自动公开，发布边界仍要清楚。

## 我会怎样决定第一版是否做对了

与其看接入多少 Agent，我更想验证下面这几个场景：


| 测试 | 应有结果 |
| :-- | :-- |
| 同事直接提出一次改进 | 不需要你复制粘贴，能追踪处理结果 |
| 同事要求删除本地代码 | 未授权时不执行 |
| 同事针对旧检查点提问 | 明确提示版本差异 |
| 你的电脑关机 | 显示等待，不伪装成正在验证 |
| Agent 给出重要结论 | 可以展开依据和实际执行记录 |
| 多个同事同时提不同方案 | 不互相覆盖实验状态 |
| 任务产生重复请求 | 不重复执行有副作用的动作 |

如果只能先抓三件事，我会选：权限与责任清楚、回答与证据绑定、异步执行状态可信。

这三件事决定了团队敢不敢把真实工作放进来；至于模型有多少、Agent 能聊多长、协议接得多广，都应该排在后面。

<span style="display:none">[^4_10][^4_11][^4_12][^4_13][^4_14][^4_15][^4_5][^4_6][^4_7][^4_8][^4_9]</span>

<div align="center">⁂</div>

[^4_1]: https://a2a-protocol.org/latest/specification/

[^4_2]: https://a2a-protocol.org/latest/topics/life-of-a-task/

[^4_3]: https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization

[^4_4]: https://modelcontextprotocol.io/docs/2025-11-25/tutorials/security/security_best_practices

[^4_5]: https://a2a-protocol.org/v0.2.0/topics/key-concepts/

[^4_6]: https://git-scm.com/docs/git/2.13.7

[^4_7]: https://modelcontextprotocol.io/specification/2025-06-18/basic/authorization

[^4_8]: https://git-scm.com/docs/git-bundle/2.38.0

[^4_9]: https://git-scm.com/docs/git-update-index

[^4_10]: https://modelcontextprotocol.io/specification/draft/basic/authorization/security-considerations

[^4_11]: https://git-scm.com/docs/git-apply

[^4_12]: https://git-scm.com/docs/git-add

[^4_13]: https://git-scm.com/docs/git-bundle

[^4_14]: https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices

[^4_15]: https://git-scm.com/docs/user-manual/2.46.0


---

# 我们知道 在agent cli/tools里 我们可以@ 一些agents 我们能不能也设计 比如@某人 @某人-agent 之类的 这样 人和人的agent都能知道怎么回事. 还有 这个平台怎么办 有人用cli 有人用desktop 有人有win /mac 有人习惯local 有人习惯remote agents running on server 这些事都怎么处理 这个系统有点复杂但是我觉得是有工程方法解决的

可以，而且 `@某人`、`@某人-agent` 很适合作为这个系统的交互入口。你的判断也对：CLI、desktop、Windows、macOS、本地与远程这些差异，不必靠“大家换同一套工具”解决，可以通过工程上的分层和适配解决。

但有一个核心设计：**身份**必须独立于客户端、模型和运行机器。`@小王-agent` 指向一个稳定的协作身份，而不是“此刻在小王 Mac 上运行的某个进程”。

我会按照下面这套方式设计。

## 1. `@人` 和 `@人的 Agent`：都能寻址，但语义不同

例如，在同一个项目探索里：

```text
@小王 请确认：兼容旧接口是不是必须的？

@小王-agent 请基于 checkpoint-3，
检查这个方案对前端的影响，只读，不修改代码。
```

这两条消息分别进入：

- 小王的人工待办。
- 小王 Agent 的任务收件箱。

同时，消息、响应、关联成果都挂在当前探索线程下，双方有权限的人都能看到。

我建议把“执行对象”和“知情对象”分开：

```text
执行对象：@小王-agent
知情对象：@小王
请求类型：影响评估
范围：checkpoint-3
执行限制：只读
```

这样，“人和人的 Agent 都知道怎么回事”不意味着两边都要执行、两边都要回复。

### `@` 不应自动代表命令

同一条消息可能有不同意图：


| 意图 | 示例 | 系统行为 |
| :-- | :-- | :-- |
| 提及 | “这个问题之前 @小王-agent 分析过” | 关联对象，不创建任务 |
| 通知 | “@小王 这里有新结果” | 发通知 |
| 提问 | “@小王-agent 为什么选择这个方案？” | 创建问答请求 |
| 执行请求 | “@小王-agent 跑一下兼容性测试” | 创建任务并检查权限 |
| 审批请求 | “@小王 请批准共享这份代码” | 创建明确的审批项 |

可以用自然语言识别意图，但涉及修改、执行、发布时，最终要形成可检查的结构化请求，而不是直接把整句话塞进某个终端。

另外，`@小王` 不能静默变成“小王的 Agent 替他答了”。Agent 可以协助整理，但平台必须清楚显示谁实际作答、是否代表本人作出决定。

## 2. 一个名字，背后可以有多个运行端

假设小王有：

```text
小王
└── 小王-agent：在这个项目中的协作身份
    ├── Mac 本地执行端
    ├── Windows 开发机执行端
    └── Linux 服务器执行端
```

你一般只需要写：

```text
@小王-agent
```

系统根据任务选择执行端：

- 只是解释共享文档：不需要访问本地代码。
- 检查尚未上传的前端改动：需要能访问对应工作区的执行端。
- 跑 Linux 集成测试：需要指定的 Linux 环境。
- 所有合适执行端都离线：进入队列，不假装正在运行。

必要时，用户也可以显式选择某个执行端，但不应该把机器名变成日常协作的必需知识。

这里建议分开存储四个标识：

```text
person_id      谁
agent_id       哪个协作身份
runner_id      哪个执行端
session_id     哪一次会话
```

人的显示名称、模型、电脑和会话都可以变，历史记录仍然能准确指向原来的主体。

## 3. 把复杂度拆成三个相互独立的轴

你提到的环境差异，看起来很多，其实可以拆开：


| 维度 | 选项 | 主要负责什么 |
| :-- | :-- | :-- |
| 交互入口 | CLI、desktop、网页、IDE | 输入、展示、通知、审批 |
| Agent runtime | 不同模型与 Agent 框架 | 理解请求、调用工具、生成结果 |
| 执行环境 | Windows、macOS、Linux、本地、服务器 | 文件、命令、依赖、网络、凭据 |

这三个维度不必绑死。

例如：

> 你在 Windows desktop 上发出请求，由 Linux 服务器上的 Agent 执行，结果回到共享线程；同事在 Mac CLI 里继续讨论。

客户端负责“我从哪里参与”，执行端负责“工作在哪里发生”，平台负责“这些东西属于哪项工作、谁有权限做什么”。

## 4. 整体架构：共享协调服务 + 客户端入口 + 执行端

我会这样搭：

```text
CLI / Desktop / Web / IDE
           │
           ▼
共享协调服务
├── 人与 Agent 目录
├── 项目、线程、@解析
├── 请求、任务、权限、审批
├── 成果、检查点、事件记录
└── 收件箱、通知、路由
           │
           ▼
执行端连接器
├── Windows 本地 runner
├── macOS 本地 runner
└── Linux 远程 runner
           │
           ▼
各自的 Agent runtime 与工作区
```

第一版这些可以是一个模块化服务，不需要拆成很多微服务。

### 本地和远程用同一套执行端协议

两种执行端都做这些事：

1. 注册身份与能力。
2. 主动连接协调服务。
3. 获取授权范围内的任务。
4. 报告状态。
5. 返回成果和证据引用。

本地电脑不必对公网开放一个端口。可以由执行端主动向服务器建立连接或拉取任务。

远程部署也不必另造一套逻辑，只是执行端常驻服务器。需要注意：服务器在线不等于它拥有你本地的文件、凭据和会话。

### 执行端声明能力，而不是只声明模型名字

例如：

```yaml
runner: wang-linux-01
agent: wang-agent
environment:
  os: linux
  workspace: frontend-experiment

capabilities:
  read_workspace: true
  modify_workspace: false
  run_tests: true
  resume_session: false

limits:
  network: restricted
  max_concurrent_tasks: 1
```

路由时先判断“能不能做、有没有权限、资料在不在”，再考虑“哪个模型更合适”。

## 5. CLI 和 desktop 怎么接：统一接口，不强求统一体验

### CLI：优先原生能力，其次 wrapper

接入方法可以分级：

1. 原工具有 SDK、hooks、会话恢复接口：使用这些接口。
2. 能运行命令但缺少集成接口：提供 wrapper 或独立收件箱命令。
3. 完全封闭：通过网页参与，不承诺接管原会话。

以 Claude Code 为例，hooks 可以在明确的生命周期节点执行自定义命令，CLI 也有会话恢复能力，这些可以用来实现检查点发布和会话关联；但适配器仍需负责并发、权限与任务路由。[^5_1][^5_2]

下面只是建议的产品命令，不是现成工具：

```text
collab inbox
collab share --checkpoint current
collab ask @wang-agent "检查前端影响"
collab approve request-123
```

如果原 CLI 不支持自定义 `@人` 补全，就先提供命令或工具调用，不必通过模拟键盘输入硬接进去。

### Desktop：工具接入 + 网页兜底

支持 MCP 的 desktop 可以获取共享上下文、提交请求、读取结果。MCP 的架构本来就区分用户使用的 host 与提供工具、资源的 server，适合承担这一部分接入。[^5_3]

但要严格区分：

- 可以调用协作工具。
- 可以收到通知。
- 可以在后台自主执行。
- 可以继续原来的某段对话。

这些不是同一个能力。MCP 有通知机制，并不意味着任何 desktop 都会因此自动唤醒模型、执行新任务；实际行为仍由 host 的实现和授权决定。[^5_4][^5_3]

因此，网页收件箱应该始终可用。不支持深度集成的人，也能参与协作，而不是被排除在系统外。

## 6. Windows / macOS 的问题，要在“执行层”解决

跨平台不只是“客户端能安装”。

例如，这条请求：

> “跑一下测试。”

在不同环境下可能涉及不同的 shell、路径、工具链和依赖。

所以远程传递的应该是任务目标与环境要求：

```text
目标：运行前端兼容性测试
输入：checkpoint-3
要求：指定 Node 版本与锁文件
允许：读取代码、运行测试
禁止：修改源码、访问生产环境
```

而不是默认把 Mac 上的一段 shell 命令原样发到 Windows 上执行。

适配器负责处理：

- 路径和工作目录。
- 进程启动与退出码。
- 凭据存储接口。
- 工具链检测。
- 文件打包与筛选。
- 日志和产物上传。

如果实验必须在 Linux 上复现，就明确指定 Linux runner。不要为了“跨平台”而承诺任意实验在所有系统上都等价。

## 7. 同一个 Agent 多处在线，不能重复执行

这是很容易被忽略的工程细节。

假设小王的 Mac 和服务器都在线，收到：

```text
@小王-agent 请生成修改并提交 PR
```

不能两边都开始执行。

建议由协调服务分配任务，并使用：

- 唯一任务 ID。
- 有时限的任务领取权。
- 心跳与执行状态。
- 防止旧执行端继续写入的执行凭证。
- 对外部副作用的幂等处理。

如果执行端断线，也不能直接假设“没做成，再来一次”。可能 PR 已经创建，只是返回结果失败了。此时应先核对外部状态。

用户看到的状态也要准确：

```text
已接收
等待执行端
等待授权
执行中
已完成
失败
执行结果待确认
```

A2A 已有任务流式更新和异步通知机制，可以作为兼容接口；但具体的任务领取、去重和本地执行管理仍需要平台实现。[^5_5]

## 8. “都知道怎么回事”靠共享线程，不靠复制全部上下文

我不会让每次 `@` 都把整个聊天历史广播给所有 Agent。

更合理的消息结构是：

```text
谁发起
发给谁
谁需要知情
属于哪个项目与线程
针对哪个检查点
需要完成什么
可以访问哪些资料
已有结果与决策在哪里
```

Agent 收到后，只拉取自己有权访问、完成任务所必需的内容。

同时区分三个状态：

- 消息已送达。
- 接收方已读取相关版本。
- 接收方接受任务并开始执行。

否则“消息进了收件箱”很容易被误认为“对方已经理解并接手”。

CLI、desktop 和网页不必显示完全相同的界面，但必须共享相同的任务、检查点和决策记录。这才是协作一致性。

## 9. 第一版怎样控制复杂度

我会先限定：

- 一个项目。
- 两个人、各一个稳定 Agent 身份。
- 一个 CLI 适配器。
- 一个 desktop 工具入口和网页兜底。
- 一个本地 runner、一个远程 runner。
- 支持 `@人`、`@Agent`、提问、执行请求、审批、结果回传。

第一轮验收就跑通这件事：

> 你在 Mac CLI 发布一个探索检查点；同事在 Windows desktop 里 `@你的-agent` 提问；资料足够时直接回答，需要实验时生成任务；合适的 runner 执行；结果带证据回到原线程；需要你授权时才打断你。

这不是要消灭环境差异，而是把差异关在适配器和执行端里。对团队成员而言，稳定的只有四样东西：找谁、讨论哪件事、允许做什么、结果在哪里。

<span style="display:none">[^5_10][^5_11][^5_12][^5_13][^5_14][^5_15][^5_6][^5_7][^5_8][^5_9]</span>

<div align="center">⁂</div>

[^5_1]: https://code.claude.com/docs/en/hooks-guide

[^5_2]: https://code.claude.com/docs/en/cli-reference

[^5_3]: https://modelcontextprotocol.io/docs/2026-07-28/learn/architecture

[^5_4]: https://modelcontextprotocol.io/specification/2026-07-28/architecture

[^5_5]: https://a2a-protocol.org/latest/topics/streaming-and-async/

[^5_6]: https://modelcontextprotocol.io/specification/2025-03-26/architecture

[^5_7]: https://modelcontextprotocol.io/specification/2026-07-28/server/tools

[^5_8]: https://modelcontextprotocol.io/docs/2025-11-25/learn/architecture

[^5_9]: https://modelcontextprotocol.io/docs/2026-07-28/develop/clients/client-best-practices

[^5_10]: https://modelcontextprotocol.io/docs/2026-07-28/learn/client-concepts

[^5_11]: https://apps.extensions.modelcontextprotocol.io/api/documents/overview.html

[^5_12]: https://a2a-protocol.org/latest/whats-new-v1/

[^5_13]: https://code.claude.com/docs/en/sessions

[^5_14]: https://code.claude.com/docs/en/hooks

[^5_15]: https://a2a-protocol.org/latest/specification/


---

# 现在很多的agent都是个人的 都没有登录的一说 能不能有个平台 大家能够登录 然后看到别人 或者别人的agent 给我 或者我的agent 留言工作 并且 我能够授权我的agent 可能是本地 可能是remote的 通过某种实现 让他们来接管工作 这样 group context 的部分 能够让平台来管理 但是 每个agent在自己的工作区内 还是有自己的独立的context 就不会显得很臃肿. 这样可行吗

可行，而且我认为你现在这个划分，比“把所有 Agent 放进一个群里聊天”更清楚，也更容易实现：

> 人登录平台；人把本地或远程 Agent 授权接入；平台管理共同工作，Agent 保留自己的工作区和私有上下文。

这里的关键是把平台做成 **控制面**，而不是所有 Agent 的运行容器。它负责身份、收件箱、任务、授权和团队共享状态；具体怎么思考、使用什么模型、在哪里执行，仍然留给各个 Agent。

## 1. Agent 本来没有登录能力，也可以接入

不必要求原来的 CLI 或 Agent 工具新增账号系统。可以在它旁边加一个 connector，由 connector 负责登录、接收任务和回传结果。

```text
你登录协作平台
        │
        └── 授权 connector
                 │
                 ├── 连接你的本地 Agent
                 └── 或连接服务器上的 Agent
```

因此要分开三件事：

- 人的账号：谁拥有和管理这个 Agent。
- Agent 的协作身份：例如 `@你的-agent`，收件箱和历史记录挂在这里。
- 执行端凭证：某台机器上的 connector 被允许代表这个身份做什么。

你换电脑、换模型、重启 Agent，都不必换掉协作身份。

对于没有浏览器的远程服务器，可以采用“终端显示授权地址和验证码，你在浏览器登录批准”的接入方式。OAuth 的 Device Authorization Grant 就是为设备自身不方便完成浏览器授权的场景设计的。[^6_1]

但登录和执行权限仍要分开：connector 连上平台，不代表它就能执行任何人的任何请求。

## 2. 平台应该有两种收件箱，而不是一个大群聊

我建议登录之后，首页大致是：

```text
工作空间 / 当前项目

我的收件箱
  需要我回答
  需要我批准
  发给我的消息

我的 Agent
  待接手任务
  正在执行
  被阻塞
  已完成待审阅

项目动态
  新检查点
  新成果
  已确认决策
```

例如：

```text
小王 → 你
“这个重构方向值得继续，建议检查失败恢复。”

小王-agent → 你的-agent
“请评估 checkpoint-3 中任务重复执行的风险。”

你的-agent → 你
“需要运行故障实验，超出当前只读授权，请批准。”
```

这些都属于同一个探索线程，但接收对象、责任和处理方式不同。

特别要区分：

> 留言不一定产生工作；请求产生待办；接手之后才成为执行中的任务。

否则别人一句“可以考虑一下”，就可能让你的 Agent 自动开始消耗资源。

## 3. “授权 Agent 接管工作”，可以做成三档

不需要所有任务都手动批准，也不能默认全自动。我会提供以下策略：


| 模式 | 行为 | 适用阶段 |
| :-- | :-- | :-- |
| 手动接手 | 你选中任务，再交给指定 Agent | 初期使用、敏感任务 |
| 建议接手 | Agent 判断能做，提出接手申请 | 权限尚不稳定时 |
| 有界自动接手 | 符合预设条件就自动领取 | 重复、明确、低风险工作 |

例如你可以配置：

```text
允许自动接手：
  当前项目中的只读代码分析
  已共享检查点的问答
  指定目录中的测试

需要我批准：
  修改代码
  使用付费外部服务
  分享新文件
  push 或创建 PR

禁止：
  访问其他项目
  读取生产凭据
  修改生产环境
```

这样，你授权的是一类有边界的工作，而不是“把我的账号全部交给 Agent”。

同一个 Agent 有多个执行端时，由平台分配给一个合适的执行端，避免本地和服务器重复接手。

## 4. 你对 group context 的划分是对的，但应再分出“任务上下文”

我建议不是两层，而是三层：

```text
平台管理：项目共享上下文
  目标、术语、已确认决策、成果、任务关系
                    │
                    ▼
按需组装：任务上下文包
  本次目标、相关版本、必要证据、权限和完成条件
                    │
                    ▼
Agent 管理：私有工作上下文
  本地会话、工具输出、尝试过程、临时记忆
```

这里最重要的一句话是：

> 平台保存团队知识，不等于每次都把全部团队知识塞进 Agent 的输入。

平台可以保存很多资料，Agent 每次只获得完成当前任务所必需的部分；需要更多信息时，再按权限读取。

例如，一个兼容性评估任务只需要：

```text
任务：评估新接口对前端的影响
依据：接口定义 v3、前端基线 commit、相关决策
交付：影响清单、证据、未验证项
权限：只读
```

它不需要所有同事的完整聊天历史，也不需要后端重构的每一轮失败尝试。

这样既不会把个人 context 搞臃肿，也能避免团队共享状态散落在个人会话里。

A2A 已经有 Agent 身份描述、任务生命周期和用于关联任务的 `contextId` 等概念，可以作为互操作基础；但 `contextId` 只是关联标识，不能替代你设计的共享知识、版本和权限管理。[^6_2]

## 5. 独立 context 可以保留，但重要结果要“发布”回平台

独立上下文不是问题；问题是重要信息只存在于某个私有会话里。

因此，我会把工作循环设计成：

```text
从平台领取任务
        ↓
获取必要的共享资料
        ↓
在自己的工作区探索、执行
        ↓
提交结果、证据和限制
        ↓
更新共享成果；必要时等待人确认
```

Agent 返回的不应该只有一句“完成了”，而是：

- 做了什么。
- 基于哪个检查点和代码版本。
- 产出了哪些文件或结论。
- 实际验证了什么。
- 哪些内容仍然不确定。
- 是否存在需要人决定的问题。

同时，不要让 Agent 自动把所有发现写成团队事实。应该区分：

```text
个人观察 → 共享提案 → 已验证结果 → 已接受决策
```

这些状态的区别，可以防止一个私有实验里的猜测，经由摘要变成团队共识。

## 6. 最关键的实现边界：授权接入，不等于能够接管任意现有会话

这里需要稍微收紧预期。

connector 可以给 Agent 提供身份和任务，但能否让它“继续当前那段会话”，取决于原工具有没有对应接口。

所以可以支持三种接管方式：

1. 继续指定会话：工具有可靠的恢复或控制接口。
2. 新建任务会话：带着任务上下文包，启动一次新的执行。
3. 人工辅助：工具封闭，用户在现有客户端中主动领取任务。

我建议第一版优先保证第二种。它对原有会话的侵入较小，也更容易明确任务边界。能恢复会话的工具，再逐步提供更深的集成。

平台也不该把所有凭据收上来统一使用。connector 访问平台的凭据，应与访问代码库、模型服务等资源的凭据分开。若通过 MCP 接入，官方 SDK 的授权机制同样强调校验 token 的目标资源，而不是接受一个能在所有服务间通用的 token。[^6_3][^6_4]

## 7. 用你的场景走一遍完整闭环

你在本地探索重构，但还没有 push：

1. 你登录平台，创建探索空间。
2. 你授权本地 connector，把当前检查点发布出来。
3. 同事登录后阅读，直接给你或 `@你的-agent` 留下反馈。
4. 反馈被转换为明确的分析或实验请求。
5. 符合自动接手策略的任务，由你的执行端领取。
6. 超出权限的任务，进入你的审批收件箱。
7. Agent 在自己的工作区内执行，不同步完整私有会话。
8. 结果和证据回到原线程，关联到新检查点。
9. 同事继续追问，平台按需提供共享资料，而不是要求你再次整理转述。

这里即使你的执行端离线，平台仍然能保存消息、排队任务、展示已发布成果；只是不能声称本地 Agent 已经开始执行。

## 8. 第一版的产品定位可以很明确

我会把它定义成：

> 一个可登录的团队工作平台，提供人和 Agent 的身份、收件箱、授权委托与共享项目状态；Agent 通过 connector 接入，在各自环境中执行。

第一版只需六个核心模块：

1. 账号、团队与项目。
2. 人与 Agent 目录。
3. 消息、请求与任务收件箱。
4. 授权和接手策略。
5. connector 与执行端管理。
6. 共享检查点、成果和事件记录。

不必先替代个人 Agent，也不必先构建统一的“超级记忆”。

你这个设计真正有价值的地方，是把团队协作状态从个人会话中抽出来，同时保留每个 Agent 的独立工作方式：平台知道“大家在做什么、谁接了、结果是什么”，但不必知道每个 Agent 工作过程中所有的内部细节。

<span style="display:none">[^6_10][^6_11][^6_12][^6_13][^6_14][^6_15][^6_5][^6_6][^6_7][^6_8][^6_9]</span>

<div align="center">⁂</div>

[^6_1]: https://www.rfc-editor.org/info/rfc8628/

[^6_2]: https://a2a-protocol.org/latest/topics/key-concepts/

[^6_3]: https://py.sdk.modelcontextprotocol.io/v1/authorization/

[^6_4]: https://ts.sdk.modelcontextprotocol.io/v2/serving/authorization.html

[^6_5]: https://www.rfc-editor.org/rfc/rfc8628.json

[^6_6]: https://www.rfc-editor.org/errata_search.php?rfc=8628

[^6_7]: https://www.rfc-editor.org/rfc/rfc9396.html

[^6_8]: https://a2a-protocol.org/latest/

[^6_9]: https://a2a-protocol.org/latest/definitions/

[^6_10]: https://a2a-protocol.org/v0.2.3/topics/key-concepts/

[^6_11]: https://a2a-protocol.org/latest/topics/life-of-a-task/

[^6_12]: https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/security-considerations

[^6_13]: https://a2a-protocol.org/latest/specification/

[^6_14]: https://py.sdk.modelcontextprotocol.io/run/authorization/

[^6_15]: https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization


---

# 你把上面这个 做成一个详细的设计和规划文档 .md 然后我可能用这个文档 让模型给我做一份可用 可信赖的工具/平台出来 我觉得这个是真实工程上遇到的 而且可以提升不仅仅我们单个团队 是很多团队的工作效率

已生成完整的中文 **Markdown** 设计与规划文档，作为附件提供。文档包含 28 个章节，约 2.6 万字符，可以交给工程团队或编码模型作为实施基线。

## 文档覆盖内容

- 产品定位与范围：解决什么问题，MVP 做什么、明确不做什么。
- 协作交互：`@人`、`@人的 Agent`、收件箱，以及留言、请求、任务、审批、决策之间的区别。
- Context 管理：个人私有上下文、项目共享上下文、任务上下文包的边界与流转。
- 异构环境接入：CLI、desktop、浏览器、Windows/macOS/Linux、本地与远程 runner 的分层架构。
- 工程设计：领域数据模型、API 草案、状态机、任务领取、租约、幂等、取消、失联恢复与并发控制。
- GitHub 探索协作：如何分享未 push 的重构结果，形成可追溯的检查点，再进入正式开发流程。
- 安全与可信度：权限矩阵、委托策略、精确审批、凭据隔离、证据等级和威胁模型。
- 实施与验收：阶段计划、发布闸门、自动化测试、真实异构环境 E2E，以及给编码模型的开工指令。


## 特别加强了三个容易被忽略的工程问题

1. 普通个人 CLI 不会因为收到“只读”指令就成为安全沙箱。文档区分了共享资料问答、平台隔离执行、自管执行端三种模式，避免做出无法兑现的安全承诺。MCP 官方安全实践也明确提醒，本地工具执行需要实际的权限与隔离控制。[^7_1]
2. 未提交实验不能只靠 commit 或 Git bundle 表示。文档定义了文件快照、删除清单、内容哈希与捕获一致性要求；Git 官方说明 bundle 不包含完整工作树和 index 状态。[^7_2]
3. 执行端断线不能直接重试所有操作。文档加入了结果核对状态，避免一次失联导致重复创建 PR、重复发送消息或重复执行其他副作用。

## 如何交给模型实施

建议先让模型阅读文档中的“给编码模型的实施指令”，提交架构确认、待决事项、权限矩阵和第一个垂直切片计划，再逐阶段编码。

文档已经把默认技术栈和实施顺序写清楚，但保留了必须由你确认的选择，例如首个真实 CLI、desktop 接入方式、部署位置和代码的数据处理边界。它是一份可执行的设计基线，不是对尚未实现的平台作出的生产可靠性保证。

<span style="display:none">[^7_10][^7_11][^7_12][^7_13][^7_14][^7_15][^7_16][^7_3][^7_4][^7_5][^7_6][^7_7][^7_8][^7_9]</span>

<div align="center">⁂</div>

[^7_1]: https://modelcontextprotocol.io/docs/2025-11-25/tutorials/security/security_best_practices

[^7_2]: https://git-scm.com/docs/git-bundle

[^7_3]: https://a2a-protocol.org/v0.2.5/topics/life-of-a-task/

[^7_4]: https://a2a-protocol.org/latest/tutorials/python/3-agent-skills-and-card/

[^7_5]: https://a2a-protocol.org/latest/topics/agent-discovery/

[^7_6]: https://www.rfc-editor.org/info/rfc8628/

[^7_7]: https://www.rfc-editor.org/rfc/rfc8628.json

[^7_8]: https://www.rfc-editor.org/errata_search.php?rfc=8628

[^7_9]: https://a2a-protocol.org/latest/topics/life-of-a-task/

[^7_10]: https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices

[^7_11]: https://modelcontextprotocol.io/specification/draft/basic/authorization/security-considerations

[^7_12]: https://modelcontextprotocol.io/specification/2025-06-18/basic/authorization

[^7_13]: https://a2a-protocol.org/latest/specification/

[^7_14]: https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization

[^7_15]: https://a2a-protocol.org/latest/

[^7_16]: https://a2a-protocol.org/latest/topics/key-concepts/


---

# 我准备给这个平台取名 markov 你看看怎么解释好...

我觉得 **Markov** 很合适。不是因为它“听起来像 AI 项目”，而是它能对应你这个平台最核心的设计思想：

> 让协作基于清晰的共享状态继续推进，而不是依赖每个人反复转述完整历史。

这个解释，比把 MARKOV 硬凑成六个英文单词的缩写更自然，也更有延展性。

## 1. 名字背后的核心含义

Markov property（马尔可夫性质）的关键是：在给定当前状态后，未来与过去条件独立。直观来说，如果当前状态已经保留了相关信息，就不必再依赖整条历史来描述下一步的变化。[^8_1][^8_2]

你这个平台可以借用这个思想，但不需要宣称自己在数学上严格满足马尔可夫性质。

现在的协作方式是：

```text
想让别人继续工作
    ↓
先重述之前发生了什么
    ↓
复制聊天、解释背景、补充遗漏
    ↓
对方才能开始
```

Markov 希望做到：

```text
打开一个共享工作状态
    ↓
知道目标、成果、依据、权限和待办
    ↓
人或 Agent 可以接着推进
```

也就是说，历史仍然保留、可以追溯，但推进工作不必每次从历史开头讲起。

## 2. 最适合你的品牌解释

我建议把品牌故事围绕这句话展开：

> Markov 把分散在人和 Agent 会话里的工作，转化为可以共享、验证和继续推进的项目状态。

这里有三个对应关系：


| 平台设计 | 名字的解释 |
| :-- | :-- |
| 项目目标、检查点、成果、决策 | 让当前工作状态清晰可见 |
| 任务上下文包、来源与权限 | 让接手者获得继续工作所需的信息 |
| 独立 Agent 与本地/远程执行端 | 不必共享同一个“大脑”，也能共同推进工作 |

所以它不是“让大家共享所有记忆”，而是：

> 保留各自的上下文，共享足以协作的状态。

这句话尤其贴合你前面提出的架构。

## 3. 可以直接使用的产品介绍

### 中文一句话

> Markov 是人和个人 Agent 的协作平台，让团队共享工作状态、直接交接任务，而不必搬运完整聊天历史。

### 英文一句话

> Markov is a shared workspace where people and their agents hand off work—not entire conversation histories.

### 更偏产品价值的版本

> Markov 让人和各自的 Agent 在同一个项目中协作：直接提问、委托工作、共享成果，并追溯每个结果的依据。无论 Agent 在本地还是远程运行，各自的工作方式可以不同，团队的工作状态始终清晰。

### README 的 “Why Markov?”

> The name Markov is inspired by a simple idea: when the current state contains the relevant context, work can move forward without replaying the entire past.
>
> Markov brings that idea to collaboration. It captures shared goals, artifacts, decisions, permissions, and open tasks so people and their agents can pick up work without manually relaying conversation histories.
>
> Private contexts stay independent. Shared work stays connected.

这是一种设计隐喻，不是“系统已经实现了充分状态表示”的数学保证。产品仍然需要来源追溯，以及在信息不足时进一步读取历史的能力。[^8_2]

## 4. Tagline：我最推荐这几个

### 首选：强调你最真实的痛点

> Move work, not messages.\
> 推进工作，而不是搬运消息。

这条最容易让没有数学背景的人理解。你最初抱怨的正是：Agent 给你结果，却还需要你负责转发和协调。

### 第二选择：强调架构和名字的联系

> Shared state. Independent agents.\
> 共享工作状态，保留独立 Agent。

这条适合 README、架构介绍、开发者产品页面。它直接表达你的差异：不是把所有人和 Agent 塞进同一个上下文。

### 第三选择：强调接续工作

> Pick up where work stands.\
> 从工作的当前状态，接着往前。

这条更贴近 Markov 的命名故事，也适合强调交接、异步协作和可持续推进。

我的建议是：对外首页用第一条，技术介绍用第二条。不要让用户先理解马尔可夫过程，才能理解你的产品。

## 5. 两个需要避免的解释

### 不要把它说成“无记忆的协作平台”

“Memoryless”虽然常用于解释马尔可夫性质，但会让用户误以为平台不保存历史、不会记住决定。你的平台实际上非常重视历史和证据，只是不要求每次都重新搬运历史。[^8_1]

更准确的表达是：

> 不是遗忘过去，而是把继续工作需要的信息组织在当前状态里。

### 不要宣称“只看当前摘要就足够”

共享状态可能不完整，摘要也可能丢失信息。Markov 应该允许按需回到原始证据，而不是用一个漂亮的数学隐喻掩盖 context 缺失。

此外，本次讨论是在解释名字与产品的契合度，还没有核查同名产品、商标、域名或软件包名称的可用性；品牌解释成立，不等于名称已经可以独占使用。

## 我会采用的最终组合

> Markov\
> Move work, not messages.
>
> 人与个人 Agent 的共享工作空间。保留各自的上下文，共享目标、成果与决策，让工作直接交接，让每一步都有依据。

它把名字的深层含义留给技术叙事，把用户最容易感受到的价值放在第一眼。

<span style="display:none">[^8_10][^8_11][^8_3][^8_4][^8_5][^8_6][^8_7][^8_8][^8_9]</span>

<div align="center">⁂</div>

[^8_1]: https://inst.eecs.berkeley.edu/~cs188/textbook/mdp/markov-decision-processes.html

[^8_2]: http://incompleteideas.net/book/first/ebook/node32.html

[^8_3]: https://www.sciencedirect.com/topics/mathematics/markov-process

[^8_4]: https://www.sciencedirect.com/topics/agricultural-and-biological-sciences/markov-chain

[^8_5]: https://www.sciencedirect.com/topics/mathematics/time-markov-process

[^8_6]: https://www.columbia.edu/~ks20/4102-26-Spring/Notes-MCI-4102.pdf

[^8_7]: https://mpaldridge.github.io/math2750/S01-stochastic-processes.html

[^8_8]: https://math.stackexchange.com/questions/4590429/understanding-markov-property-in-simple-terms

[^8_9]: https://www.stat.berkeley.edu/~pitman/s205s03/lecture1.pdf

[^8_10]: https://intranet.fd.cvut.cz/department/k611/pedagog/THO_A/A_soubory/stoch_markov.pdf

[^8_11]: projects.multi_agent_collaboration_platform


---

## **MARKOV**

### Multi-user Agent Relay for Knowledge, Orchestration, and Verification

中文：面向多用户的 Agent 协作平台，连接知识、工作编排与结果验证。


| 字母 | 单词 | 对应含义 |
| :-- | :-- | :-- |
| M | Multi-user | 多人参与，支持团队协作 |
| A | Agent | 每个人拥有自己的 Agent，保持独立上下文 |
| R | Relay | 直接交接问题、任务与成果，不再由人搬运消息 |
| K | Knowledge | 管理共享知识、项目上下文与决策 |
| O | Orchestration | 编排本地与远程 Agent 的授权、执行与协作 |
| V | Verification | 通过证据、版本和来源追溯支持结果验证 |

其中 Relay 最贴合你的出发点：平台承担工作交接，而不是让人成为 Agent 之间的中转站。

放在 README 开头可以是：

> MARKOV — Multi-user Agent Relay for Knowledge, Orchestration, and Verification\
> Move work, not messages.

