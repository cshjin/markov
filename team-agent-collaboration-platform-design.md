# 人与个人 Agent 的团队协作平台：产品设计、工程架构与实施规划

文档版本：v0.1 设计基线  
编写日期：2026-10-30  
文档语言：中文，代码、字段与协议名保留英文  
状态：待实现与验证，不代表已有产品或已经完成安全认证  
适用读者：产品负责人、工程师、安全审查者，以及承担实现工作的编码模型

> 定义：一个可登录的团队协作与委托控制面。平台管理共同工作、身份、权限和证据；各人的 Agent 保留独立运行环境、私有会话和工作上下文，通过 connector 接入平台。
>
> 交付目标不是让 Agent 交流更多，而是让人少做信息中转，同时让工作更可追溯、可控制、可验证。

---

Project title:

"Markov — Multi-user Agent Relay for Knowledge, Orchestration, and Verification"
-- Move work, not messages.


## 0. 如何使用本文档

本文档同时覆盖产品需求、技术设计、实施顺序与验收标准。实现者应遵循以下约定：

- MUST：不可省略的要求；不满足时不得宣称相应能力已经可用。
- SHOULD：默认实施；偏离时必须记录原因、风险与补偿措施。
- MAY：扩展能力，不属于第一版默认范围。
- 文中 API、命令、数据表与界面为本产品的建议设计，不是现成工具或协议已经提供的功能。
- 外部标准仅作为接入、安全和互操作依据，不代表标准替平台解决了权限、责任、共享 context 或执行隔离问题。
- 技术栈、性能指标与排期均为建议或初始目标，不是已经验证的结论。
- 编码模型应按里程碑逐步提交可运行实现、测试与说明，不应一次生成庞大但无法验证的代码仓库。

本设计刻意区分三个层次：

1. 产品承诺：用户能看到、能做、可以依赖什么。
2. 平台保证：服务端可以通过确定性机制落实什么。
3. 外部运行时能力：取决于具体 CLI、desktop、模型服务和操作系统，必须通过适配器验证。

---

## 1. 执行摘要

### 1.1 要解决的问题

团队目前常见的协作链路是：

```text
我 → 我的 Agent → 我 → 同事 → 同事的 Agent → 同事 → 我
```

用户承担了任务转发、背景补全、摘要搬运与状态跟踪。信息在反复转述中丢失；Agent 的结果可能停留在本地会话或未提交的代码里，其他成员难以直接追问或验证。

平台希望将链路改为：

```text
                   共享项目空间
             任务 / 检查点 / 成果 / 证据 / 决策
                ↗                    ↖
          我的 Agent   ←────────→   同事的 Agent
              ↕                         ↕
              我                       同事
```

人的角色从消息中转者，转向目标设定、专业判断、授权和承担责任。

### 1.2 核心方案

- 人登录平台，加入组织、团队与项目。
- 人创建稳定的 Agent 协作身份，例如 `@alice-agent`。
- 用户把本地或远程 connector 授权绑定到该身份。
- 人和 Agent 都有收件箱；消息、工作请求和审批明确区分。
- 平台管理项目共享 context，按任务组装最小上下文包。
- 每个 Agent 在自己的工作区保留独立 context，不上传全部个人会话。
- 执行端领取有范围的任务，按授权执行，回传成果和证据。
- 重要结果绑定具体代码、检查点、输入输出版本与批准记录。

### 1.3 MVP 成功条件

至少两个人使用不同入口完成同一条协作闭环：

1. A 在 CLI 中探索一个尚未 push 的重构。
2. A 发布经筛选的检查点。
3. B 在浏览器或支持工具接入的 desktop 中阅读并直接提问。
4. 需要新实验时，平台生成任务，不需要 A 转述。
5. A 的本地或远程执行端经授权后执行。
6. 新结果、证据和状态回到原线程。
7. A 只在必要时审批或判断。

---

## 2. 用户、场景与范围

### 2.1 核心用户

| 用户 | 核心需要 |
|---|---|
| CLI 优先的开发者 | 不离开现有工作流，分享本地探索，接收协作请求 |
| Desktop/IDE 优先的开发者 | 不安装同款 CLI，也能理解成果、直接追问与参与工作 |
| 技术负责人 | 知道谁在做什么、依据是什么、哪些已确认、哪些有风险 |
| 远程 Agent 运维者 | 注册服务器执行端、控制权限、预算、并发和离线恢复 |
| 企业管理员 | 管理成员、敏感数据、模型处理策略、审计、撤销与保留期 |

### 2.2 第一优先场景：探索阶段的重构协作

项目已经在 GitHub，但某次探索不适合直接变成 fix/feature 或 PR。用户在本地尝试较大改动，希望让同事看到结果、直接和 Agent 互动，并保留验证链路。

平台 MUST 支持“共享探索”与“纳入正式代码流程”分开。未 push 不等于不可协作；共享实验也不等于允许修改主仓库。

### 2.3 MVP 不做

- 不替代现有 Agent 客户端。
- 不默认采集所有历史 conversation。
- 不构建统一的超级 Agent 或全员共享的大脑。
- 不保证接管任意封闭 desktop 或任意既有会话。
- 不让一个 @mention 自动变成终端命令。
- 不自动 push、创建 PR、合并或修改生产环境。
- 不声称任意模型、操作系统和环境下都能复现同一结果。
- 不优先建设 marketplace、复杂自主组织或全功能项目管理系统。
- 不把“Agent 彼此同意”当作正确性验证。

---

## 3. 设计原则与系统不变量

### 3.1 身份与运行环境分离

系统 MUST 分开：

```text
user_id        人的账号
agent_id       稳定的 Agent 协作身份
runner_id      一台机器或一个隔离执行服务上的接入端
session_id     某个 Agent runtime 的一次会话，可为空
workspace_id   一项探索或协作工作空间
request_id     需要处理的工作请求
task_id        已规范化的执行任务
attempt_id     某次执行尝试
```

换电脑、模型或 runtime 不应改变协作身份。会话 ID 和任务 ID 都不能充当认证凭据。

### 3.2 讨论、任务、授权、决策独立

“提到某人”不等于“交给某人执行”；“收到”不等于“接受”；“批准”不等于“技术验证通过”。

### 3.3 私有默认、显式发布

个人 context 默认不共享。共享检查点是可预览、可选择受众的动作，而不是自动直播全部个人对话。

### 3.4 版本优先于模糊的最新

每项任务、审批和重要回答必须绑定具体版本。平台可以展示“当前最新”，但执行不能依赖一个会不断变化、没有固定版本的输入集合。

### 3.5 权限必须在模型之外落实

模型理解自然语言，但不能自行授予工具、扩大权限、改变批准对象。权限检查由服务端和受控执行层执行。

### 3.6 保留证据，不要求隐藏推理

记录可观察的输入输出、工具调用、命令、环境、结果、简要理由与人的决定。不把模型内部思维链作为必须采集的数据。

### 3.7 离线和不确定必须诚实

进入平台队列不等于已经开始；执行端断线不等于没有执行；撤销访问不等于收回已经被下载的副本。

### 3.8 可靠性先于接入数量

先跑通一个真实、可测试的垂直闭环，再增加更多模型、客户端与部署方式。

---

## 4. 核心交互：@人、@Agent 与收件箱

### 4.1 寻址模型

显示形式可以是：

```text
@alice          人
@alice-agent    人拥有的 Agent 协作身份
```

存储 MUST 使用不可变 ID，不用用户名字符串作为权限依据。名字只能在指定组织/项目范围内解析；同名时必须选择具体对象。

Agent 的运行端可有多个：

```text
Alice
└── alice-agent
    ├── Mac 本地 runner
    ├── Windows 开发机 runner
    └── Linux 远程 runner
```

日常请求发给 `agent_id`，路由层根据环境、资料位置和权限选择执行端。用户 MAY 指定某个 runner，但仍需检查权限。

### 4.2 发送意图

| 类型 | 含义 | 是否自动执行 |
|---|---|---|
| mention | 引用某人或 Agent | 否 |
| notify | 让某人知情 | 否 |
| question | 对共享材料提问 | 仅在已授予问答能力时 |
| work_request | 请求产出具体结果 | 需规范化、检查策略、领取 |
| approval_request | 请求批准明确动作 | 只能由有权限的人批准 |
| decision_request | 请求选择方案 | 记录人的决定 |

自然语言可辅助识别意图，但涉及执行、写入或发布时，MUST 在 UI/CLI 展示结构化预览，不得因一句“可以试试”直接执行。

### 4.3 执行对象与知情对象

消息支持：

```text
to: @bob-agent
cc: @bob
workspace: scheduler-refactor
checkpoint: c3
intent: work_request
goal: 评估前端兼容性
requested_scope: shared_read_only
```

`cc` 只代表通知，不代表任务分配、批准或访问权限。收件人不因被 @ 自动获得原本无权访问的内容。发送前检查受众；不允许向无权限对象泄露消息摘要、文件名或任务存在性。

### 4.4 人与 Agent 的发言归属

界面必须区分：

- Bob 本人作答。
- Bob-agent 自动生成。
- Bob 审阅后发布的 Agent 草稿。
- 平台共享资料助手回答。

不能把共享资料问答伪装成原执行 Agent 重新验证，不能让 Agent 默默代替本人作出承诺。

### 4.5 收件箱

人的收件箱：待回答、待审阅、待批准、待决定、知情摘要。

Agent 收件箱：待规范化请求、待领取、执行中、待输入、待授权、已完成、异常。

默认只对审批、阻塞、重大风险进行即时通知；普通进度进入摘要。通知显示“已送达”“已读取”“已接受”三个不同状态，不推断接收者已经理解。

---

## 5. 端到端用户旅程

### 5.1 发布探索检查点

1. Alice 在 CLI 中进行重构探索，个人会话仍私有。
2. 选择“分享当前检查点”。
3. connector 读取允许范围内的 Git 状态与用户选定内容。
4. 展示共享预览：文档、diff、新增文件、日志、受众、模型处理策略。
5. 扫描敏感内容并提示；扫描不能被宣称为绝对无泄露保证。
6. 用户确认后上传不可变内容与 manifest。
7. 平台生成 `c1`，关联项目、基线和作者。

### 5.2 同事直接参与

1. Bob 登录后读到 `c1`。
2. Bob 向 `@alice-agent` 提问。
3. 若仅需已共享材料，按授权进行资料问答并标注未重跑。
4. 若需新实验，转换为包含目标、输入、权限和完成条件的工作请求。
5. Alice 的策略允许则自动进入队列，否则请求人工确认。
6. runner 领取任务，返回新证据。
7. 结果进入原线程；新的共享成果形成 `c2`。

### 5.3 探索晋升为正式开发

当人判断方向成立时，显式选择把某个检查点转换为 RFC、issue 或 PR。此动作与前面的探索权限分离。后续改动必须经过仓库正常 review 和合并策略。

---

## 6. Context 体系

### 6.1 三层 context

| 层级 | 管理方 | 示例 | 默认共享 |
|---|---|---|---|
| Private context | 个人/runtime | 原始会话、本地思考、未公开文件、临时工具输出 | 否 |
| Shared project context | 平台 | 目标、已共享成果、决策、任务关系、检查点 | 按 ACL |
| Task context package | 平台组装，runner 消费 | 本次目标、版本、必要引用、限制、输出契约 | 仅任务授权范围 |

平台保存共享资料，不等于每次全部注入。共享 context 不能简单实现成一份无限增长的 prompt。

### 6.2 任务上下文包

```json
{
  "schema_version": "1.0",
  "task_id": "task_123",
  "workspace_id": "ws_456",
  "checkpoint_id": "cp_3",
  "goal": "评估新接口对前端的影响",
  "inputs": [
    {"artifact_version_id": "av_api3", "sha256": "..."},
    {"artifact_version_id": "av_proposal", "sha256": "..."}
  ],
  "constraints": ["read_shared_only", "no_external_side_effects"],
  "output_contract": ["impact_list", "evidence_refs", "unknowns"],
  "grant_id": "grant_123",
  "limits": {"max_runtime_seconds": 900, "max_agent_rounds": 4}
}
```

这些为产品内部字段，不是 A2A 或 MCP 标准字段。manifest 哈希冻结本次输入；引用本身不授予权限，每次获取仍需服务端检查。

### 6.3 检索和裁剪

MVP 使用明确引用、标题检索和结构化筛选即可，不强制向量数据库。

规则：

- 优先目标、验收条件、当前批准决策与直接相关证据。
- 超过上下文预算时列出被省略资料，而不是静默丢弃关键限制。
- 摘要链接到来源与版本，不成为唯一事实来源。
- 索引、缓存、搜索结果和模型提示全部经过同样的权限检查。
- 模型服务的处理区域、保留政策与可用 provider 由项目策略限制。

### 6.4 发布回流

Agent 的本地发现只有通过明确共享才进入团队状态。状态分开：

```text
私有观察 → 共享提案 → 有证据的结果 → 已接受决策
```

自动发布可作为有范围的委托策略，但不得因为 Agent 能读取某个私有文件，就默认允许分享其摘要。

### 6.5 过期与依赖

成果记录输入依赖。输入版本更新后，可将相关成果标记为“可能过期，待复核”，而不是自动宣布错误或静默覆盖。新任务默认基于显式选择的检查点。

---

## 7. 身份、登录与 connector 授权

### 7.1 Agent 不需要原生登录

原来的个人 Agent 可以保持不变，由 connector 负责平台认证与工作交接。平台凭据不得直接注入模型提示或原始聊天记录。

```text
人登录 → 创建 agent identity → 授权 connector → 注册 runner → 配置委托策略
```

### 7.2 登录策略

- Web：优先使用成熟 OIDC 身份服务或经过验证的认证库。
- 有浏览器的本地 CLI：优先使用适用于原生应用的浏览器授权方式与 PKCE，不自行设计密码协议。
- 无浏览器的远程设备：可使用 Device Authorization Grant。
- 不把 device flow 当作所有客户端的唯一方式。

RFC 8628 定义了无合适浏览器或输入受限设备通过另一设备完成授权的流程，并要求处理验证码、有效期、轮询和授权状态；其自身并不解决任务执行权限。[web:70]

### 7.3 注册内容

用户必须能确认：

- 正在授权哪台设备/哪个 runner。
- 绑定哪个 Agent 身份。
- 允许接入哪些项目。
- 可执行哪些动作。
- 文件与网络边界。
- 自动接手策略、预算、到期时间。

账号所有权、Agent 所有权、runner 运行权可以分开；MVP 先只支持个人拥有身份和执行端，企业共享身份后续另设计。

### 7.4 撤销

撤销 MUST 阻止新领取、后续资源读取和新的副作用授权。已在本地运行的进程只能尽力停止，不能保证断网机器立即停止。页面应明确最后确认时间和未确认停止风险。

退出 Web 登录不自动等于撤销所有 runner；界面提供单独的“撤销此设备”“暂停 Agent”“撤销全部执行端”。

---

## 8. 跨 CLI、desktop、OS、本地与远程的接入

### 8.1 三个正交维度

```text
交互入口：CLI / desktop / IDE / browser
Agent runtime：不同模型、工具循环、session 管理方式
执行环境：Windows / macOS / Linux；local / remote
```

一个入口可以调用另一个环境上的 runner。平台统一工作语义，不统一所有人的工具。

### 8.2 Adapter 能力声明

```json
{
  "adapter_type": "example-cli",
  "adapter_version": "0.1.0",
  "capabilities": {
    "read_shared_context": true,
    "publish_artifact": true,
    "receive_queued_task": true,
    "resume_specific_session": false,
    "execute_workspace_tools": true,
    "background_execution": true
  }
}
```

能力声明表示技术上可做，不表示本次允许做。支持 MCP 不代表支持后台唤醒、恢复任意会话或控制原客户端。

### 8.3 三种任务交接方式

1. 新建任务会话：默认方案，给出最小上下文包，最易测试和控制。
2. 恢复指定会话：仅对已验证支持恢复/并发控制的适配器开放。
3. 人工领取与回传：封闭工具的兜底模式，平台不伪装成自动集成。

不使用模拟键盘输入、抓屏或不稳定 UI 自动化作为第一版关键执行路径。

### 8.4 本地/远程 runner

runner 主动发起出站 TLS 连接或长轮询，不要求个人电脑暴露入站端口。远程 runner 使用相同协议，但其工作区和凭据独立，不自动继承本地资料。

### 8.5 跨平台执行

传递任务和能力需求，不默认把 Unix shell 字符串发给 Windows。

记录 OS、架构、runtime 版本、依赖锁文件、Git 基线、实际命令与工作目录。路径处理考虑大小写、分隔符、符号链接、junction/reparse point 与长路径。

若任务需要 Linux，路由到 Linux runner，而不是宣称所有环境等价。容器/沙箱能力也应按 OS 和部署方式明确报告。

### 8.6 人的浏览器兜底

所有用户至少能通过 Web 阅读、提问、审批和跟踪任务。不能因为 desktop 没有扩展接口，就禁止此人参与。

---

## 9. 总体架构与建议技术栈

### 9.1 逻辑架构

```text
Web / CLI / Desktop tools / IDE
              │
       API + Authentication
              │
┌──────────── 协作控制面 ─────────────┐
│ 身份、组织、项目与成员              │
│ Agent 目录、runner 注册与在线状态   │
│ 消息、@解析、收件箱、通知           │
│ 请求、任务状态机、路由、预算         │
│ 权限、委托策略、审批                │
│ 检查点、成果版本、上下文组装         │
│ 审计、事件、可观测性                │
└────────────────┬─────────────────┘
                 │
       Connector / Runner（出站连接）
                 │
    具体 Agent runtime 与隔离工作区
```

### 9.2 第一版部署形态

采用模块化单体，不先拆微服务：

- 一个 API 服务。
- 一个 Web 前端。
- 一个后台 worker，可与 API 同仓库部署。
- PostgreSQL 作为业务状态、任务、outbox 的权威存储。
- 兼容 S3 的私有对象存储保存成果。
- 独立 runner 进程。

初期可用 PostgreSQL 事务与 outbox/任务表驱动 worker，不必同时引入 Kafka、Redis 和复杂事件平台。需要时再按真实瓶颈扩展。

### 9.3 建议默认技术栈（可调整，但必须提交 ADR）

- TypeScript monorepo，锁定依赖与受支持的 Node LTS。
- Web：React + TypeScript。
- API：Fastify 或同等级成熟 HTTP 框架。
- 类型校验与契约：JSON Schema/OpenAPI + Zod 等运行时校验。
- DB：PostgreSQL + 显式迁移工具。
- Runner：TypeScript/Node 先实现，跨平台进程 API；不得依赖 Bash 才能运行。
- 测试：单元/集成测试 + Playwright Web E2E。
- 本地开发：Docker Compose 启动平台依赖；个人 runner 可在宿主机运行。

这是减少第一版认知负担的建议，不是某个框架天然安全或适合所有规模的事实判断。

### 9.4 模块边界

```text
identity       人、组织、成员、登录
agents         Agent 身份、runner、adapter 能力
workspaces     项目、探索、检查点、成果
messaging      线程、消息、mentions、收件箱
work           请求、任务、attempt、租约、路由
policy         ACL、委托、审批、动作授权
context        任务上下文包、来源、预算
integration    MCP/A2A/GitHub/通知适配
operations     outbox、审计、指标、后台作业
```

---

## 10. 领域数据模型

所有租户内表 MUST 有 `tenant_id`。跨表关系需验证租户一致性。ID 不透明，不作为权限凭据。

| 实体 | 关键字段与约束 |
|---|---|
| User | id、身份提供商 subject、状态、显示名 |
| Tenant / Membership | 成员、角色、状态；成员移除即时影响资源授权 |
| Project | tenant、名称、策略；可关联仓库但不以仓库 URL 充当授权 |
| AgentIdentity | owner、显示名、描述、状态、默认委托策略 |
| Runner | agent、设备信息、adapter、能力、最后心跳、凭据版本、状态 |
| Workspace | project、目标、负责人、参与者、可见范围、状态 |
| Thread / Message | workspace、发送者、接收者、意图、回复关系、引用 |
| Mention | message、已解析 principal ID、类型；不授予访问权 |
| Artifact | 逻辑成果身份、类型、负责人 |
| ArtifactVersion | 不可变版本、对象键、大小、哈希、分类、来源、ACL |
| Checkpoint | workspace 内递增版本、父版本、manifest、基线、发布者 |
| WorkRequest | 发起者、目标 Agent、目标、输入、请求权限、处理状态 |
| Task | 规范化目标、冻结输入、执行策略、输出契约、预算、状态版本 |
| TaskAttempt | task、runner、attempt number、租约 epoch、开始结束、结果 |
| DelegationPolicy | 谁可以请求、允许项目/动作、预算、到期、版本 |
| ActionApproval | 精确动作、资源/内容哈希、批准人、有效期、使用约束 |
| Decision | 结论、选项、依据、责任人、取代关系 |
| Evidence | 证据类型、执行环境、命令、结果、来源信任级别 |
| InboxItem | 接收主体、事件、已读/处理状态；与权威任务状态分离 |
| Event / AuditRecord | actor、on_behalf_of、target、correlation、结果、时间 |
| OutboxEvent | 同事务写入、待投递、重试与去重键 |

### 10.1 数据库约束

- checkpoint `(workspace_id, version)` 唯一。
- artifact version 发布后内容不可修改；更正生成新版本。
- task `(tenant_id, requester_id, idempotency_key)` 唯一。
- task attempt `(task_id, attempt_number)` 唯一。
- 同一任务只允许一个当前有效领取者。
- 审批绑定冻结的 action manifest，不能只绑定 task 的可变标题。
- 乐观锁使用 `version` 或 ETag，拒绝过期写入。
- 软删除不等于授权仍有效；所有读取路径检查当前状态。

### 10.2 共享三种状态

UI 必须区分：个人本地最新、当前已发布、团队已接受。它们可分别指向不同检查点，不能混成一个“最新”。

---

## 11. 权限、授权与执行安全

### 11.1 有效权限

```text
拥有者允许授予的权限
∩ 项目与组织策略
∩ 请求者可发起的工作范围
∩ 本次任务/动作授权
∩ runner 能力与隔离限制
∩ 下游资源权限
```

任何一层拒绝则不得执行。增加受众、网络访问或外部服务处理均属于可能扩大权限的变化。

### 11.2 动作分类

- `context.read_shared`
- `message.create`
- `request.create`
- `workspace.read_local`
- `execution.run_test`
- `workspace.write`
- `artifact.publish`
- `external.github_write`
- `external.send_message`
- `runner.admin`

MVP 默认只读共享材料。读取本地、执行测试、写文件、发布资料与外部副作用分别授权。

### 11.3 自动接手的三档

- 手动：用户挑选请求并指定 Agent。
- 建议：Agent 提议接手，由人确认。
- 有界自动：项目、请求者、动作、预算、到期时间全部满足策略时自动接手。

策略匹配和预算检查由确定性代码完成，不由模型自由判断“应该没问题”。预算按领取事务预留，并区分预估、预留、实际记账。

### 11.4 审批绑定

审批对象至少包含：

```text
actor / on_behalf_of
动作类型与精确目标
输入/输出内容或不可变 manifest 的哈希
资源和检查点版本
允许范围、有效期、是否单次
下游服务与预期副作用
```

批准后内容改变则重新批准。一次批准不自动覆盖之后所有类似操作。

并行审阅不等于多人批准；第一版每类动作定义单一有权批准角色，不实现含糊的“任何回复都算通过”。

### 11.5 凭据分离

平台身份、GitHub、模型服务、工具凭据分开管理。token 不进入 prompt、上下文包和普通日志。不把发给某资源的 token 直接转交其他资源。

MCP 官方安全实践明确警示 confused deputy、token passthrough、会话劫持、SSRF 与本地服务器执行风险；接入 MCP 不能跳过服务端授权，也不能将 session ID 当作身份认证。[web:52]

### 11.6 重要限制：普通个人 CLI 未必能被平台强制约束

如果用户自己的 CLI 可以自由读文件、调用 shell 或联网，connector 里的一句“只读”不能使它变成安全沙箱。

平台必须区分：

1. `shared_only`：只向响应者提供已授权快照，不授予本地工具。
2. `isolated_runner`：在具备实际隔离的执行端运行，按验证过的 OS/沙箱边界限制权限。
3. `owner_managed`：用户自管 Agent，平台记录授权与结果，但不能宣称能强制控制它全部本地行为。

只有第 2 类且经过测试的环境可获得“平台强制隔离”标签。第 3 类只对明确知情、用户主动批准的工作开放，不承诺无泄露或无法越界。

### 11.7 测试本身也会执行不可信代码

“只跑测试”不是天然低风险：测试、构建脚本、依赖安装和生命周期 hook 都可能执行任意项目代码。

自动测试需要隔离工作区、最小环境变量、受限网络、资源限制和明确的依赖策略。不能因为目标叫 `test` 就免审批地在用户宿主机运行。

### 11.8 文件与网络

- allowlist 工作区根目录，规范化后验证路径。
- 防止 traversal、symlink/junction 逃逸与 TOCTOU；高保证依赖 OS 隔离而非只做字符串检查。
- 不挂载 SSH、云凭据或用户整个 home。
- 输出同样筛选敏感信息；原始日志和脱敏日志分开受控。
- 限制网络与 DNS/重定向目标，防止 SSRF 与云元数据访问。
- Agent 生成的 Markdown/HTML 需清洗，禁止不受控脚本执行。

### 11.9 恶意内容与 Agent 间权限传递

文档、代码注释、同事消息、其他 Agent 输出均视为不可信数据。不能让它们覆盖可信策略。任务转交不得放大权限；MVP 不允许 Agent 无限级联自动委托。

---

## 12. 请求、任务与执行状态机

### 12.1 请求状态

```text
submitted → needs_clarification / pending_acceptance / approval_required
          → accepted / rejected / cancelled
```

accepted 的请求可以创建任务；一条讨论消息可不创建请求。

### 12.2 任务与 attempt 分离

任务表示承诺产出，attempt 表示一次执行。第一版简化为同任务串行 attempt。

任务状态：

```text
queued → running
running → input_required / approval_required / reconciling
running → succeeded / failed
input_required / approval_required → queued（恢复时新 attempt）
queued / running → cancellation_requested → cancelled 或 reconciling
reconciling → succeeded / failed / cancelled（经核对）
```

- `succeeded`、`failed`、`cancelled` 为终态。
- 终态任务后续改进创建新任务并关联。
- 进行中的等待需释放或明确续租，不能永久占有 runner。
- `reconciling` 表示结果或副作用不确定，不能盲重试。
- `needs_review`、验证等级与人的验收状态为独立字段，不混作执行状态。

attempt 状态：`leased / acknowledged / running / completed / failed / lost / cancelled`。

### 12.3 接收不是接受

状态事件应明确：平台收到、runner 领取、runner 接受、开始、结果提交、验收。浏览器不因消息送达显示“工作已完成”。

### 12.4 输入冻结与变更

任务开始前冻结 context manifest。中途有新反馈，作为补充请求或新任务；不能把不同人的消息直接塞进同一活跃会话并自动改变目标。

---

## 13. 调度、租约、幂等与恢复

### 13.1 领取流程

1. runner 通过已验证凭据提交能力与可用情况。
2. 服务端按权限、所需资料、OS、能力、预算和并发选择任务。
3. 同一数据库事务中锁定任务并创建 attempt/lease。
4. 返回短期租约、epoch、冻结 context 引用。
5. runner 心跳续租，提交进度与结果。
6. 完成时原子更新状态、写入事件与 outbox。

### 13.2 Fencing 与边界

旧 epoch 的写入、结果提交和平台代理的副作用请求 MUST 被拒绝。fencing 只约束经过平台/受控服务的动作，不能神奇停止已经在失联机器上执行的任意命令。

### 13.3 幂等

- 创建请求/任务需要幂等键。
- 事件和通知允许至少一次投递，消费端去重。
- 对 PR 创建等外部动作，使用独立 operation ID、结果记录与外部状态核对。
- 不承诺任意模型/工具执行“exactly once”。

### 13.4 失联与副作用核对

如果一个操作可能已创建 PR，但结果未回传：先进入 reconciling，通过 operation ID、目标仓库、预期分支等核对；无法确认时需要人处理，不重复创建。

### 13.5 并发默认

- 同一个 workspace 的写任务默认并发 1。
- 只读问答可并发但有预算限制。
- 并行写探索需要独立分支/工作区，成果再比较，不共享一个可变目录。

### 13.6 循环与成本

每个任务设置耗时、轮数、token/费用、工具调用次数和并发上限。超限停止或请求扩容，不能通过创建子任务绕过限制。精确模型费用在 provider 无数据时标记未知，不虚构数字。

---

## 14. GitHub 与未提交代码的检查点设计

### 14.1 不 push 也能分享

检查点至少包含：

- 仓库标识与 base commit。
- 选定文件的当前内容、删除列表、mode/路径信息。
- staged/unstaged diff 作为辅助视图。
- 显式选择的 untracked 文件。
- 必要依赖锁文件、环境说明。
- 实验命令、运行结果、时间、证据。

不要把 staged 和 unstaged patch 简单叠加后就声称必然可重建。推荐冻结“选定路径的最终内容快照 + 删除 manifest”，diff 用于审阅。

Git bundle 传输 Git 对象与 refs，但不包含完整工作树、index 等本地状态，因此不能独立表示一个未提交实验。[web:39]

### 14.2 快照一致性

抓取期间可能有 Agent 修改文件。捕获流程应：暂停写任务或使用隔离副本；计算内容哈希；校验抓取前后版本；发现变化则重试或要求用户确认。不能对一份正在变动的目录做无校验复制后宣称可复现。

### 14.3 部分快照与完整性

manifest 明确覆盖范围。若没上传全部运行依赖，展示“部分代码快照，无法独立复现”。忽略规则只是默认排除，不等于保密策略。

二进制、LFS、子模块、生成文件分别标记；不支持时明确拒绝或记录限制，不静默丢失。

### 14.4 基线可访问性

base commit 只是一串标识。如果接收方/runner 无权获取原仓库，任务可能无法运行。平台可使用授权的仓库访问、经批准的最小基线包或明确的部分复现模式，不通过猜测 URL 解决。

GitHub 项目成员资格不自动等于允许把代码上传到本平台或发送到任意模型服务。企业策略与数据处理许可需要独立确认。

### 14.5 晋升

```text
探索检查点 → 人的方向决策 → RFC/issue/PR → 正常 review → merge
```

第一版 GitHub 可仅存仓库引用，不必持有写权限。晋升功能后续独立实施。

---

## 15. 证据、信任与可验证性

### 15.1 不使用单一 Verified 标签

分开展示：

| 维度 | 示例 |
|---|---|
| 来源 | 原执行 Agent、自管 runner、平台受控 runner、人上传 |
| 证据等级 | 无证据断言、带来源分析、观察到执行、独立执行复现 |
| 新鲜度 | 当前版本、旧版本、输入有变化 |
| 人的状态 | 未审阅、已审阅、已接受、明确接受风险 |

人批准不等于技术结果为真。两个人用同一份伪造日志也不算独立复现。

### 15.2 自报证据与观察证据

自管 runner 上传的日志只能表明“该 runner 声称执行过”；内容哈希证明传输/版本一致，不证明现实中确实运行。受控 runner 可提供更强的执行记录，但仍应公开信任假设。

独立复现要记录不同 attempt、执行环境、输入版本和观察结果，且说明是否复用了原运行缓存/产物。

### 15.3 结果契约

```json
{
  "task_id": "task_123",
  "attempt_id": "attempt_1",
  "input_manifest_sha256": "...",
  "summary": "发现两个受影响调用点",
  "artifacts": ["artifact_version_1"],
  "evidence": [{"type": "test_run", "report_id": "evidence_1"}],
  "unknowns": ["未验证生产数据规模"],
  "proposed_next_steps": ["增加失败恢复实验"]
}
```

成功返回的最低条件是输出契约满足；测试通过、人的验收与可复现性分别检查。

---

## 16. API 与 connector 协议草案

### 16.1 公共约定

- `/v1` 版本前缀，HTTPS，JSON Schema/OpenAPI。
- 身份从认证凭据推导，不相信客户端任意填写的 actor/tenant。
- 所有输入做运行时校验，限制大小与枚举。
- 创建类支持 `Idempotency-Key`，并发变更支持 `If-Match`。
- 错误至少包含 code、message、request_id；不得暴露跨租户资源存在性。

### 16.2 基础接口

```text
GET    /v1/me
GET    /v1/inbox
GET    /v1/projects/{projectId}/principals
POST   /v1/projects/{projectId}/workspaces
GET    /v1/workspaces/{workspaceId}
POST   /v1/workspaces/{workspaceId}/messages
POST   /v1/workspaces/{workspaceId}/requests
POST   /v1/workspaces/{workspaceId}/checkpoint-drafts
POST   /v1/checkpoint-drafts/{draftId}/publish
GET    /v1/checkpoints/{checkpointId}
POST   /v1/agents
POST   /v1/runner-enrollments
POST   /v1/runners/{runnerId}/heartbeat
POST   /v1/runners/{runnerId}/claim
POST   /v1/tasks/{taskId}/attempts/{attemptId}/ack
POST   /v1/tasks/{taskId}/attempts/{attemptId}/progress
POST   /v1/tasks/{taskId}/attempts/{attemptId}/result
POST   /v1/tasks/{taskId}/cancel
POST   /v1/action-approvals
POST   /v1/runners/{runnerId}/revoke
```

领取改变服务端状态，因此使用 POST，不用有副作用的 GET。runner 只能对自身身份与有效 lease 调用执行接口。

### 16.3 领取响应示例

```json
{
  "task_id": "task_123",
  "attempt_id": "attempt_1",
  "lease": {"epoch": 4, "expires_at": "2026-10-30T23:00:00Z"},
  "context_manifest_id": "ctx_123",
  "grant_id": "grant_123",
  "allowed_operations": ["context.read_shared"],
  "result_schema": "impact-assessment.v1"
}
```

### 16.4 成果上传

创建上传会话 → 校验权限、配额与类型 → 分段/单次上传 → 服务端验证哈希与大小 → 扫描 → publish checkpoint。

未完成上传不可见；对象存储默认私有。短期下载链接不能绕过长期 ACL 撤销要求：高敏场景通过授权网关读取，或明确说明已签发链接剩余有效期。

### 16.5 错误码

建议：`UNAUTHORIZED`、`FORBIDDEN`、`STALE_VERSION`、`APPROVAL_REQUIRED`、`RUNNER_OFFLINE`、`CAPABILITY_UNAVAILABLE`、`LEASE_EXPIRED`、`BUDGET_EXCEEDED`、`OUTCOME_UNCERTAIN`、`ARTIFACT_NOT_AVAILABLE`。

`APPROVAL_REQUIRED` 是阻塞状态，不应被 adapter 当成可自动重试到成功的普通错误。

---

## 17. 外部协议的职责

### 17.1 A2A

用于可选的 Agent 发现、能力描述、消息/任务交换和异步结果适配。Agent Card 描述能力并不证明所有权，也不授予对项目的访问。

A2A 文档描述了任务可等待输入/授权以及终态任务不重新启动等生命周期概念，可作为本平台异步任务的参考；本平台内部状态不必与某个版本逐字一致。[web:80][web:82]

### 17.2 MCP

用于向兼容 host 暴露 `read_context`、`ask_question`、`submit_request`、`get_task_status` 等工具。工具目录也必须按权限过滤，调用时再次校验。

Desktop 主动调用工具与平台远程唤醒 desktop 是不同能力。不能因“有通知”就宣称模型会自动运行。

### 17.3 第一版策略

平台原生任务协议是最小可靠契约；MCP/A2A 都作为 adapter，而不是先把全部内部设计绑到一个外部协议版本。锁定实际测试过的协议与 SDK 版本，升级需要兼容性测试。

---

## 18. 前端与 CLI 体验

### 18.1 工作空间布局

```text
探索：调度模块重构
状态：实验中，尚未进入正式开发
共享检查点：c3
负责人：Alice
执行端：本地离线 / 远程可用

[概览] [方案与代码] [证据] [讨论] [任务] [决策] [历史]
```

主界面优先当前目标、已确认事项、风险、待处理请求。聊天不是唯一主页。

### 18.2 重要回答的展开信息

- 谁实际回答，代表谁。
- 基于哪个检查点与来源。
- 是否重新执行、在哪执行。
- 已知限制、缺失权限与未验证项。
- 关联后续任务与成果。

### 18.3 审批界面

明确显示目标、动作、资源版本、内容、凭据用途、预计副作用与到期时间。不得只显示“允许 Agent 继续”。拒绝后不能由 Agent 换一种措辞反复请求直到用户疲劳批准。

### 18.4 建议 CLI 命令（待实现）

```text
collab login
collab agent create
collab runner enroll
collab inbox
collab checkpoint preview
collab checkpoint publish
collab ask @bob-agent --checkpoint c3 "评估前端影响"
collab request accept request_123
collab task status task_123
collab runner pause
collab runner revoke
```

命令调用同一套 API，不另维护 CLI 私有的任务状态。

---

## 19. 非功能需求与可观测性

### 19.1 可靠性目标

以下为待负载验证的初始设计目标：

- API 已确认写入的消息与任务存入持久化数据库，重启不丢失。
- 心跳周期建议 15 秒，45–60 秒无响应标记离线；均可配置。
- 任务领取、租约期限与最长执行时间分开配置。
- 通知至少一次投递、消费去重；任务领取事务一致。
- 单个 runner 默认并发 1。
- 初期限制附件大小、每项目配额和每任务轮数，具体值写入配置与 UI。

不要在缺少测量时宣称高可用等级或任意规模吞吐能力。

### 19.2 观测数据

日志包含 request_id、task_id、attempt_id、runner_id、workspace_id、事件类型；默认不包含原始敏感内容。指标包括队列延迟、任务时长、失败类型、预算、离线率、审批等待、重复投递与 reconcile 数量。

### 19.3 数据生命周期

- 项目策略配置成果、日志、消息、审计保留期。
- 删除源资料要处理搜索索引、缓存、摘要与派生结果的访问。
- 追加式审计保留最小必要元数据；受监管删除通过内容移除/加密密钥销毁和受控 tombstone 协调，不承诺所有数据永不删除。
- 数据库与对象存储备份一致性、恢复演练属于发布条件。

### 19.4 运维操作

暂停队列、撤销 runner、终止任务、人工 reconcile、重放 outbox、恢复对象、导出审计均有管理员权限与操作记录。

事件重放只重建平台状态，不能重跑任意工具或再次触发外部副作用。

---

## 20. 威胁模型与重点防护

| 威胁 | 必要防护 |
|---|---|
| 猜测对象 ID 跨租户读取 | 每次查询、下载、索引、通知检查 tenant/ACL |
| runner token 泄露 | 短期、限域、撤销、轮换、异常告警 |
| 同事一句话触发宿主机命令 | 意图规范化、授权、受控任务执行 |
| 代码注释/文档中的 prompt injection | 视为数据、工具层校验、最小能力 |
| 旧会话或 lease 继续写入 | epoch/fencing、写入网关、隔离边界说明 |
| 快照泄露凭据 | 预览、选择、扫描、脱敏、共享策略 |
| 有权读但无权发布的摘要泄露 | 派生输出同样做受众检查 |
| 不可信测试窃取宿主机资料 | 隔离、无宿主凭据、网络限制 |
| Markdown/附件导致 XSS 或恶意下载 | 清洗、内容类型限制、安全渲染 |
| server fetch 被用于 SSRF | URL/解析/重定向/出口策略 |
| 重试重复创建 PR 或发消息 | operation ID、幂等、状态核对 |
| Agent 伪造验证结果 | 来源等级、自报与观察区分、独立复现 |
| Agent 无限循环与成本失控 | 轮数、预算、时限、禁止无限自动级联 |

---

## 21. 分阶段实施与发布闸门

每阶段以验收通过为准，不以“生成了多少代码”作为完成标准。以下工期仅适用于已有成熟工程经验的小团队，需按选定 adapter 和安全要求重估；不承诺固定日历交付。

### 阶段 A：架构与威胁模型确认

产出：用户故事、实体关系、OpenAPI 草案、权限矩阵、ADR、界面原型、首个 runtime 选择、数据处理边界。

闸门：可以明确回答“哪些内容离开本机、谁能要求执行、哪些动作需要批准”。

### 阶段 B：可用的共享探索平台

实现：登录、成员、项目、工作空间、手动检查点上传、版本化成果、线程、浏览器收件箱、最小审计。

不执行远程命令。这个阶段也必须真正可用，而不是只有静态 UI。

闸门：未 push 的选定实验可被同事阅读、追问、追溯来源；跨租户测试通过。

### 阶段 C：Agent 身份与请求闭环

实现：Agent 目录、@解析、请求意图、任务、审批、状态机、上下文包、共享资料问答。

至少接一个真实模型调用路径，密钥与 provider 策略明确；测试保留 deterministic mock。

闸门：同事提问能直接进入 Agent 工作队列，不靠人工转述；普通 mention 不执行。

### 阶段 D：本地 connector 与受控执行

实现：enrollment、runner、领取/租约、一个真实 CLI/runtime adapter、新建任务会话、隔离环境中的测试、证据回传、离线处理。

闸门：一条真实端到端任务完成；重复投递、断线、撤销、路径越界与审批测试通过。owner-managed 路径明确警告，不能标成平台强制沙箱。

### 阶段 E：远程 runner 与第二入口

实现：Linux remote runner、desktop 工具接入或第二 CLI、能力路由、OS 限制、预算、运维视图。

闸门：同一模型/协议之外的第二种入口参与闭环；无法支持的能力明确降级。

### 阶段 F：试点与加固

实现：真实团队试用、独立安全审查、恢复演练、文档、安装升级、GitHub 晋升流程（可后置）。

闸门：没有高风险未处理安全问题，能够解释失败与恢复路径，用户确认人工中转确实减少。

---

## 22. MVP 功能优先级

| 优先级 | 功能 |
|---|---|
| P0 | 登录、团队/项目、工作空间、检查点、私有成果存储 |
| P0 | @人/@Agent、请求/任务、收件箱、明确归属 |
| P0 | 服务端 ACL、委托、审批、事件、版本绑定 |
| P0 | 一个真实模型路径 + mock；一个真实 runner adapter |
| P0 | 离线、幂等、失联核对、拒绝过期写入 |
| P0 | 输出证据、来源等级、限制声明 |
| P1 | 第二客户端、remote runner、多 OS 适配强化 |
| P1 | MCP/A2A 接入、依赖过期提示、团队摘要 |
| P1 | 管理端、模型 provider 策略与配额细化 |
| P2 | GitHub issue/PR 晋升、企业 SSO 高级策略 |
| P2 | 多 agent workflow、更多工具、搜索与知识图谱 |

注意：P0 范围中同样有实施先后；阶段 B 不必一次做完所有 P0，但不能把阶段 B 叫作具备自动执行能力的最终 MVP。

---

## 23. 验收测试：必须能自动化的案例

### 23.1 核心路径

1. A 创建项目探索并发布未提交文件快照，GitHub 无写入。
2. B 无法读取 A 的原始私有 session。
3. B 向 A-agent 发问题，A 无需复制消息。
4. 回答显示实际 responder、来源版本、是否重跑。
5. 需要实验时创建冻结输入的任务。
6. 符合策略则接手，超范围则待批准。
7. 结果返回原线程并生成新检查点。

### 23.2 权限与隐私

- @无权限成员不能自动授予查看权。
- 换 tenant/project/resource ID 不能读到消息、附件、搜索结果或通知。
- 被撤销 runner 无法领取、续租或获取新资料。
- 模型输出不能自行扩大工具范围。
- 发布预览包含实际将发出的文件和受众。
- 下载链接有效性与撤销语义符合声明。
- 私有上下文未被默认上传。

### 23.3 执行与恢复

- 两个 runner 抢同一任务，只一个有效领取。
- 旧 epoch 结果被拒绝或隔离为待审，不覆盖新结果。
- runner 断线时界面不显示成功。
- 外部操作执行后回传丢失，不重复副作用，进入 reconcile。
- 取消无法确认时显示未确认，而不是假成功。
- 离线队列恢复后可继续；终态任务后续改进创建新任务。

### 23.4 文件、环境与证据

- untracked 文件只有显式选择才上传。
- 抓取中修改文件被检测，不能混合成无提示快照。
- binary/LFS/submodule 不支持时明确说明。
- 路径穿越与 symlink/junction 越界被阻止。
- 测试代码尝试访问宿主凭据/网络时受隔离限制。
- 自报日志不显示成独立复现。
- 输入版本改变，旧结果标为可能过期。

### 23.5 真实异构 E2E

验收必须至少一次在两种真实环境完成，例如 macOS 本地入口 + Linux 远程 runner；Windows 声称正式支持前必须有对应 CI/人工验收，不能仅靠代码看起来跨平台。

---

## 24. 指标与试点方法

主要指标：

- 每任务人工复制/转发次数。
- 请求到有效响应、可接受成果的时间。
- 因缺 context 或旧版本造成的返工。
- 带明确输入版本与证据的结果比例。
- 人必须处理的有效决策次数与无效通知量。
- 任务失败、失联、结果不确定与人工核对比例。
- 重复副作用事件数，目标为零。
- 各客户端/OS/local-remote 路径的完成率。

试点方式：选真实但低风险的探索任务，对比原工作流与平台工作流，记录全过程。不要单纯比较 Agent 消息数量或 token 消耗；需要结合任务难度与交付质量。

---

## 25. 风险、取舍与待决事项

### 25.1 已选择的取舍

- 共享检查点优先于全量 conversation 同步。
- 任务协议优先于透明远程控制。
- 新任务 session 优先于强行接管个人活跃 session。
- 模块化单体优先于微服务。
- 明确声明执行可信度优先于统一的 Verified 徽章。
- Web 兜底优先于兼容所有封闭客户端。

### 25.2 开工前必须确认

1. 第一款实际 CLI/runtime 是什么，版本与合法接入方式是什么？
2. 第一款 desktop 是否支持工具扩展；不支持时是否接受 Web 兜底？
3. 首次部署自托管还是托管服务，代码能否离开组织网络？
4. 组织允许哪些模型服务处理共享源码？
5. 首次可执行任务是否限定在隔离环境中的测试？
6. 对个人自管 runner 的信任边界是否接受？
7. 基线源码与未提交文件如何获得授权并传输？
8. 哪些人可以发任务、哪些人可以批准、是否允许自动接手？
9. 保留、删除、备份、地域和审计策略是什么？
10. GitHub 是否先只读引用，后续再加写集成？

不确定项应写入配置/ADR/限制说明，不能由编码模型默默作出高权限默认选择。

---

## 26. 给编码模型的实施指令

以下内容可以作为开工提示的一部分：

```text
请基于本文档实现一个可运行、可测试的人与个人 Agent 团队协作平台。

先不要生成整个项目。先提交：
1. 你对范围的理解与尚未确定的决策。
2. MVP 切分、目录结构与 ADR。
3. 数据模型、权限矩阵、任务状态机和 OpenAPI 草案。
4. 威胁模型，尤其是本地命令执行、私有 context 与跨租户边界。
5. 第一个可验收垂直切片与测试计划。

获得明确技术选择后，分阶段实现。每个阶段都提交：
- 可运行代码、依赖锁文件、数据库迁移、环境模板。
- 单元/集成/E2E 测试，以及可实际执行的命令。
- 已实现能力、限制、风险、尚未通过的测试。
- README 与操作说明。

不要把 mock 当真实 adapter；同时保留 mock 以便确定性测试。
不要用 UI 自动化或模拟键盘作为关键集成路径。
不要默认读取 home、上传私有会话、开放任意 shell、持有生产凭据。
不要把 prompt 中的“只读”当操作系统级安全边界。
不要在没有测试和证据时宣称支持任意模型、OS、原会话接管或 exactly-once。
不要自动 push、建 PR、发外部消息或发布新资料。
未经权限链路和幂等测试，不要增加新的外部副作用。
先完成登录→检查点→同事提问→任务→授权→执行→证据回流的闭环。
```

### 26.1 建议目录

```text
apps/web/                 Web UI
apps/api/                 控制面 HTTP API
apps/worker/              outbox、通知、后台作业
apps/runner/              connector/执行端
packages/domain/          实体、事件、状态机
packages/policy/          ACL、委托、审批
packages/contracts/       OpenAPI/JSON Schema、共享类型
packages/adapters/        runtime、MCP、A2A、provider 适配
packages/testing/         fixture、mock runner、故障注入
infra/                    本地依赖与部署模板
docs/                     ADR、威胁模型、runbooks
```

### 26.2 每次变更的完成定义

- 有测试和可复现运行步骤。
- 通过类型、lint、单元和相关集成检查。
- 权限位于服务端，不只在前端隐藏按钮。
- 数据库迁移和回滚/前向修复说明齐全。
- 不引入真实秘密或个人源码到测试 fixture。
- 失败时有明确错误、恢复路径和日志关联。
- 功能声明与实际 adapter 能力一致。

### 26.3 发布交付物

- 可启动的开发环境与最小生产部署说明。
- `.env.example`，不含真实凭据。
- schema/migrations、API 文档与权限矩阵。
- connector 安装、授权、暂停与撤销说明。
- 至少一条真实 adapter 的端到端验证记录。
- 安全测试报告、已知限制与风险清单。
- 备份恢复、故障 reconcile、升级与回滚 runbook。
- 用户示例：未 push 重构探索的完整闭环。

---

## 27. 最终产品定义

这是一个人和异构个人 Agent 的协作基础设施：

- 人有账号，Agent 有稳定身份。
- 人和 Agent 都能被寻址、接收留言和工作。
- 工作不是一句聊天，而是带目标、上下文、权限和验收条件的任务。
- 平台维护共同事实、成果版本和责任记录。
- Agent 保留独立工作区与私有 context。
- 本地和远程执行通过受限 connector 接入。
- 重要结果能被追溯、审阅、复核，并在明确授权后进入正式开发流程。

平台应让团队更少依赖个人搬运背景，而不是让团队更依赖无法解释的自动化。
