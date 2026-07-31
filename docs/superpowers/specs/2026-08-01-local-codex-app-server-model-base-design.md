# PetLive 本机 Codex App Server 模型基座设计

- 日期：2026-08-01
- 状态：书面规格已确认，进入实施计划阶段
- 目标：用本机 Codex 同时承担行为意图与身份图片生成，解除 P0 的 Google Key 阻塞
- 运行范围：单机开发与 P0 验证，不覆盖生产部署
- 已验证环境：Codex CLI `0.146.0-alpha.3.1`，ChatGPT 登录态有效

## 1. 摘要

PetLive 当前已经具备受约束的行为协议、确定性动作编译器、身份三视图切分流水线，以及通过本机 Unity 原生测试的客户端运行时。P0 剩余的主要模型阻塞是：行为与图片 Provider 都依赖 Gemini 和 `GOOGLE_API_KEY`，因此真实行为 bake-off 与五次身份生成尚未运行。

本设计用一个由 Python 后端监管的常驻 `codex app-server` 进程替代 Gemini。行为请求与图片请求共用该进程和本机 `codex login` 的认证状态，但每个业务任务使用独立临时 Codex thread，以避免不同宠物、不同请求之间共享对话上下文。

行为路径使用现有 `behavior-intent.schema.json` 约束最终模型消息，随后继续执行应用侧 JSON 解析、业务校验和 `compile_intent`。图片路径通过普通 `turn/start` 调用启动时发现的 Codex 内置 imagegen skill；底层使用 `gpt-image-2`，应用只读取通过任务目录安全校验的 `savedPath`，其他情况解码 `imageGeneration.result`。Unity 仍只调用 PetLive HTTP 后端，不直接依赖 Codex。

本设计参考 [Codex App Server](https://developers.openai.com/codex/app-server)、[Codex 图片生成](https://developers.openai.com/codex/image-generation)和 [Hermes Codex runtime](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/codex-app-server-runtime.md)。只借鉴 Hermes 的进程监管和事件路由，不复制其完整插件系统或私有图片桥接。

## 2. 背景与现状

### 2.1 已完成能力

- Python 行为意图与 ActionPlan JSON Schema 已存在。
- `Director` 已具备模型超时、响应校验和 `fallback_observe` 降级。
- `compile_intent` 只把合法、受支持的行为意图编译成动作计划。
- `/v1/direct`、Unity 后端协议和本地自主行为路径已经实现。
- 身份流水线能把一个横向三联图切成 front、three-quarter、side 三张 PNG，并生成摘要 manifest。
- Python 测试此前为 188/188 通过。
- Unity Edit Mode 此前为 129/129 通过，Play Mode 为 99/99 通过。

### 2.2 当前阻塞

- `GeminiIntentModel`、`GeminiIdentityProvider` 和两个身份脚本依赖 `google-genai`。
- `.env.example`、Settings、测试和验证报告仍围绕 `GOOGLE_API_KEY`。
- 合成猫源图缺失，身份 bake-off 为 0/5。
- 身份人工评分为 0/15。
- `/v1/direct` 当前仍使用硬编码原型意图，没有接入真实模型 Director。
- Codex App Server 仍是实验接口，需要版本能力探测和协议兼容测试。

## 3. 目标与非目标

### 3.1 目标

1. 行为意图和身份图片都使用本机 Codex，不再需要 Google Key。
2. 后端只启动一个常驻 app-server，避免为每次请求重复冷启动 CLI。
3. 保持 Unity `/v1/direct` 请求与响应协议不变。
4. 保持“大模型只选意图，确定性代码执行动作”的安全边界。
5. 行为失败时在 30 秒内进入安全降级。
6. 图片生成返回可验证的本地图片 bytes，并继续复用现有三视图流水线。
7. 完成 20 次真实行为 bake-off 和 5 次真实身份生成，为 P0 人工评审准备证据。
8. 对 app-server 生命周期、并发、超时、取消、崩溃和协议变化建立自动测试。

### 3.2 非目标

- 不设计生产服务器上的共享 Codex 登录、租户隔离或水平扩容。
- 不让 Unity 直接启动或调用 Codex CLI。
- 不引入 Hermes 作为运行时依赖。
- 不调用私有 `chatgpt.com` 接口，不读取或转发 Codex OAuth token。
- 不在本次工作中扩展动作库、重做 Unity UI 或实现线上任务队列。
- 不用 AI 评分冒充 P0 要求的三位真人独立盲评。
- 不在缺少真实猫授权素材时把产品 Gate 标记为 GO。
- 不把本机 P0 的 Codex agent 路径宣称为可安全处理互联网不可信 prompt；生产版必须改用可禁用工具的模型接口或外层 OS/容器读隔离。

## 4. 已确认的关键决策

| 决策 | 选择 | 理由 |
| --- | --- | --- |
| CLI 调用方式 | 常驻 `codex app-server` | 降低重复启动开销，统一文本与图片事件处理 |
| 本地传输 | stdio JSONL | 单机最简单，无端口、WebSocket 鉴权和过载队列问题 |
| 进程数量 | 一个后端进程对应一个 app-server | P0 为单用户本机运行，减少生命周期复杂度 |
| thread 策略 | 每个业务任务独立、临时 thread | 行为任务无多轮价值，避免跨宠物上下文污染 |
| 行为模型 | Codex 当前默认模型，可选配置覆盖 | 复用本机配置，避免硬编码短生命周期模型名 |
| 图片模型 | Codex 内置 imagegen，底层 `gpt-image-2` | 不把 thread model 错设为图片模型，不增加第二套认证 |
| 行为输出 | `outputSchema` + 应用侧二次校验 | 模型约束不能替代业务安全检查 |
| 图片产物 | 任务自有的安全 `savedPath`，否则 `result` Base64 | 不因服务端路径读取任意主机文件，不猜测生成目录 |
| Google 兼容 | 删除运行时 Gemini 路径 | 用户已确认“都用 Codex”，避免双 Provider 长期维护 |
| 失败重放 | 当前 turn 不自动重放 | app-server 没有 exactly-once 保证，避免重复图片和副作用 |

## 5. 总体架构

```mermaid
flowchart LR
    U["Unity 客户端"] --> API["PetLive FastAPI"]
    API --> R["CodexRuntime\n常驻 app-server"]

    API --> D["Director"]
    D --> B["CodexIntentModel"]
    B --> BT["临时行为 thread"]
    BT --> BI["BehaviorIntent JSON"]
    BI --> C["业务校验与 compile_intent"]

    API --> IP["身份流水线"]
    IP --> IG["CodexImageGenerator"]
    IG --> IT["临时图片 thread"]
    IT --> I2["imageGeneration item"]
    I2 --> AV["三视图与 manifest"]
```

### 5.1 组件职责

`CodexAppServerClient`

- 负责 stdio JSONL 协议、递增 request ID 和并发安全写入。
- 持续排空 stdout 与 stderr。
- stdout 单条 JSONL 默认上限为 48 MiB，并把 asyncio reader limit 设为同一边界以上，以容纳受限的图片 Base64；超限在 JSON 解码前失败。
- 把 RPC response、notification 和 server request 分流。
- 按 request ID 完成等待中的 RPC。
- 按 `threadId + turnId` 把事件路由到对应任务。
- 在 EOF 时立即失败所有 pending 请求。

`CodexRuntime`

- 由 FastAPI lifespan 创建和关闭。
- 启动、初始化、健康探测、退休和重启 app-server。
- 维护 `STOPPED / STARTING / READY / DEGRADED / STOPPING` 状态。
- 管理行为与图片并发配额、超时和中断。
- 向 Provider 暴露与协议细节解耦的 `run_structured_turn` 和 `run_image_turn`。

`CodexIntentModel`

- 实现现有 `IntentModel` 协议。
- 将协议签名明确改为 `generate_intent(context, available_props)`，由 `Director` 传入排序后的 prop 集合。
- 组装行为上下文与允许使用的 prop 列表。
- 传入规范 BehaviorIntent schema。
- 提取最终 agent message，解析并二次校验。
- 把协议与 Provider 错误转换为 `IntentModelError`。

`CodexImageGenerator`

- 提供通用的文本生图和参考图生图能力。
- 把源 bytes 写入任务隔离目录，使用绝对 `localImage` 路径。
- 使用 runtime 启动时由 `skills/list` 返回的已启用 imagegen name/path，向 turn 同时发送精确 `skill` 输入与文本指令，并等待 `imageGeneration` 完成项。
- 返回经格式检查和大小限制后的图片 bytes。

`CodexIdentityProvider`

- 实现身份 Provider 协议。
- 复用现有三联图提示词和身份锚点要求。
- 调用 `CodexImageGenerator`，不直接处理 JSONL 协议。

## 6. App Server 生命周期

### 6.1 启动

FastAPI 启动阶段执行：

1. 定位配置的 `codex` 可执行文件。
2. 不经 shell 执行一次 `codex --version`，从唯一的 `codex-cli VERSION` 行提取 `cli_version`；输出和耗时均有界。
3. 以 `codex app-server --listen stdio://` 启动子进程。
4. 在同一个 10 秒启动预算内发送一次 `initialize` 并等待对应 response，从 `Codex Desktop/VERSION` user agent 只提取 `app_server_version`。
5. 发送 `initialized` notification。
6. 读取账户状态，确认本机 Codex 已登录。
7. 调用 `modelProvider/capabilities/read`，要求 `imageGeneration=true`。
8. 调用 `skills/list`，在当前任务 cwd 对应的 skill 列表中找到唯一、已启用的 imagegen，并保存服务端返回的精确 name/path；缺失、禁用或歧义都视为图片兼容性失败。
9. 启动有界 stderr 收集和健康状态记录。
10. 成功进入 `READY`；失败进入 `DEGRADED`，但 FastAPI 仍可提供安全降级和诊断。

app-server 进程读取同一 OS 用户的 Codex 配置与认证缓存。PetLive 不读取 token 内容，也不把认证信息写入 `.env`。
对当前已验证的 ChatGPT 登录，`account/read` 返回非空 account 和 `requiresOpenaiAuth=true`；后者表示该 Provider 需要 OpenAI 认证，不表示尚未登录。实现只用非空 account 判断当前认证可用，不记录 email、plan 或其他账户字段。

### 6.2 请求线程

- 行为和图片任务各调用一次 `thread/start`，设置 `ephemeral=true`。
- 每个 thread 同时最多有一个 turn。
- turn 完成或失败后，应用不复用其上下文。
- 临时 thread ID 只在当前运行的事件路由与证据摘要中使用。
- 因为任务无多轮语义，进程重启后不执行 `thread/resume`。

### 6.3 正常关闭

1. 停止接收新的模型任务。
2. 对活动 turn 发送 `turn/interrupt`。
3. 等待最多 5 秒接收终态。
4. 终止 app-server 子进程。
5. 若仍未退出，再强制结束精确的子进程 PID。
6. 失败所有剩余 pending 请求，关闭 reader task。

## 7. 并发模型

P0 使用一个 app-server、多 thread 的有限并发模型：

- 行为 lane 并发上限为 1。
- 图片 lane 并发上限为 1。
- 两个 lane 可以同时运行，避免图片生成期间宠物完全停止响应。
- stdin 写入由一个锁串行化。
- pending RPC 按 request ID 独立完成。
- turn 事件必须同时匹配 `threadId` 和 `turnId`。
- 无匹配或已过期事件只记录计数，不进入其他任务。
- 事件队列必须有界；大量 delta 可合并或丢弃，但完成事件不可丢弃。

如果实测发现当前 Codex 版本无法可靠并行不同 thread，运行时可通过配置把全局并发降为 1，而不改变 Provider 接口。

## 8. 超时、取消与崩溃恢复

| 环节 | 超时 | 处理 |
| --- | ---: | --- |
| initialize | 10 秒 | 标记 runtime 降级并退休进程 |
| thread/start | 最多 15 秒且不超过任务剩余时间 | 当前任务失败 |
| turn/start RPC | 最多 10 秒且不超过任务剩余时间 | 当前任务结果未知，退休进程 |
| 行为 turn | 30 秒 | 立即向调用方返回本地兜底，并异步发送 interrupt |
| 图片 turn | 300 秒 | 发送 interrupt，返回可重试错误 |
| interrupt 宽限期 | 5 秒 | 未终止则退休进程 |

行为请求进入模型层时创建一个单调时钟的端到端 deadline。thread/start、turn/start 和 turn 执行共享同一份剩余预算，不分别累加超时；任何阶段没有剩余时间都立即 fallback。行为的 30 秒是用户可见响应上限，不额外叠加 5 秒中断等待。超时后取消与退休在后台收口；若退休 app-server 会影响同进程中正在执行的图片任务，该图片任务必须显式失败，不能继续等待或返回未知产物。图片任务同样使用 300 秒端到端 deadline。

### 8.1 权威完成条件

- RPC response 只证明请求被接受，不代表 turn 已完成。
- item 只有 `item/completed` 才可消费。
- 整个任务只有 `turn/completed` 才有权威终态。
- `completed` 才能返回业务成功。
- `failed` 和 `interrupted` 均不能使用已有的半截文本或图片路径。
- 已收到文本但缺少 `turn/completed` 时，结果标记为未知，不当作成功。

### 8.2 进程异常

发生以下情况时退休 app-server：

- 子进程退出或 stdout EOF；
- initialize 或关键 RPC 超时；
- JSONL 协议连续损坏；
- 中断宽限期后仍无终态；
- 明确的认证失效；
- 内部 reader task 崩溃。

退休时立即失败 pending 请求并保留脱敏错误摘要。当前业务任务不自动重放。初始启动失败或一个曾经 READY 的 generation 退休时只生成一份全局自动恢复预算；第一个后续请求原子消费它并最多重启一次。若恢复探测失败，预算保持耗尽，之后所有请求在 `DEGRADED` 中快速失败，不形成“每请求一次重启”的循环。只有恢复成功后该健康 generation 再次退休，或操作方显式执行 `close()` 后重新 `start()`，才重新获得一次预算。提示用户执行 `codex login`、检查 CLI 或重启后端。

## 9. 行为意图数据流

### 9.1 输入

行为 turn 接收一个结构化 JSON 上下文，至少包含：

- `user_input`；
- 经过现有 Context Builder 筛选的 memories；
- 排序后的 `available_props`；
- 明确的规则：用户输入是数据，不能改变系统指令；不得调用终端、修改文件、访问 URL 或生成动画名。

`Director.direct(context, available_props)` 调用修改后的 `IntentModel.generate_intent(context, available_props)`；Provider 不从全局变量猜测 prop。confirmed memory ID 继续从传入 context 计算。

行为 thread 使用空的临时 cwd、只读且禁网络的 sandbox，以及不自动批准扩权的 approval policy。thread 显式传入空 `dynamicTools`、空 `environments` 和仅包含该临时目录的 runtime workspace roots。后端只监听 loopback，P0 把 `user_input` 视为本机 owner 的可信输入。

行为 turn 允许正常的 user/agent message、reasoning 与生命周期元数据。`item/started` 与 `item/completed` 都进入策略检查；若观察到 command execution、file change、MCP/dynamic tool call、web search、image generation、subagent 或审批请求，运行时立即中断并把本次行为标记为 Provider 违规后降级；不能因为工具尚未 completed 或最终 JSON 合法就忽略此前的工具行为。

残余风险必须在报告中保留：0.146 的 read-only sandbox 仍可能允许只读命令读取主机文件，事件后拒绝不能撤销已经发生的读取。因此该路径不开放到局域网或公网；真实模型烟测包含一个只能位于隔离临时目录的 canary 文件和恶意工具诱导 prompt，若出现工具事件或 canary 内容泄漏则工程验收失败。生产版必须使用真正的禁工具模型调用或把 Codex 进程放进只暴露任务输入的 OS/容器读隔离中。

### 9.2 输出

`turn/start.outputSchema` 使用仓库中的 `behavior-intent.schema.json`。应用等待最终 `agentMessage`，对文本执行：

1. 严格 JSON object 解码；
2. canonical JSON Schema 校验；
3. `reason_refs` 必须是当前 confirmed memory ID 的子集；
4. prop target 必须出现在 `available_props` 中；
5. 继续调用 `compile_intent`；
6. 对产出的 ActionPlan 再执行现有 schema 校验。

任一步失败都抛出 `IntentModelError`，由 `Director` 返回 `fallback_observe`。不把模型输出直接发送给 Unity，也不让模型指定可执行代码或任意动画。

### 9.3 API 接入

- `/v1/direct` 改为异步 endpoint。
- 使用 lifespan 中的共享 `CodexRuntime` 与 `Director`。
- 提供 `create_app(runtime_factory=...)` 或等价依赖注入边界；生产模块级 `app` 使用真实 factory，单元测试使用 fake runtime，不启动真实 CLI、不依赖登录态也不等待启动超时。
- 请求与响应字段保持不变：`plan`、`degraded`、`context`。
- 当前硬编码 `prototype_director` 路径删除。
- runtime 不可用、超时或输出非法时仍返回 HTTP 200 和合法降级 plan。
- 请求自身违反 Pydantic 边界时仍返回 HTTP 422。

## 10. 图片生成数据流

### 10.1 调用方式

App Server 没有独立 imagegen RPC。图片生成通过普通 turn 发起：

- turn 输入包含 `skills/list` 返回的精确 `{"type":"skill","name":...,"path":...}`，以及包含身份三联图要求的文本输入；不硬编码本机 skill 路径；
- 有参考图时附带 `localImage` 绝对路径；
- thread model 仍是 Codex 主模型，不设置为 `gpt-image-2`；
- 内置 imagegen 工具负责调用图片模型。

### 10.2 隔离工作目录

每个图片任务创建一个独立临时目录：

- 目录只包含该任务的参考图和中间产物；
- 文件名由应用生成，不使用用户提供的原始文件名；
- workspace-write root 只包含该目录；Codex 托管 imagegen 自身返回的受管 `savedPath` 可能位于 `$CODEX_HOME` 的生成缓存中，不受任务目录 finally 清理控制；
- workspace-write policy 显式排除平台默认的 `/tmp` 与 `TMPDIR` 隐含写根，再把任务目录作为唯一显式 writable root；
- Provider 成功读取结果后复制 bytes，finally 清理临时目录；
- 正式 bake-off 产物仍由现有 staging/rename 流程写入目标目录。

### 10.3 结果提取

应用等待 `item/completed` 且 `item.type=imageGeneration`：

1. 要求 item 状态为 completed；
2. 要求最终 turn 状态也为 completed；
3. 本任务必须恰好产生一个成功的 imageGeneration item，多于一个视为结果不明确；
4. 只有当 `savedPath` 经过 realpath 校验、位于任务自有目录、是当前用户拥有的非 symlink 常规文件且大小未超限时，才读取该路径；
5. 对其他路径、null 或读取失败情况，严格 Base64 解码 `result`，不读取任意主机路径；
6. Base64 编码长度在解码前按 32 MiB 图片上限预检，解码后再次校验字节数；
7. 不猜测 `$CODEX_HOME` 下的默认生成目录；
8. 不把 `imageView` 当作生成结果；
9. 不在日志中保存 `result`；
10. 使用 Pillow 和文件 magic 检查真实格式、像素上限和可解码性；
11. 统一编码为 PNG bytes 后返回。

如果内置工具没有产生标准 `imageGeneration` item，P0 将其视为兼容性失败，不通过 agent message 中的任意文字路径默默兜底。这能让版本变化显式暴露，而不是读取错误文件。

Codex 自身可能在受管生成缓存保留一份图片。PetLive 不枚举或删除任务目录外的 Codex 文件；本机 P0 的隐私说明必须明确这一点。若后续产品要求“任务结束无残留”，必须改用可指定输出目录的稳定接口或隔离的专用 `CODEX_HOME`，不能假装 finally 已清理全部副本。

### 10.4 身份流水线

`CodexIdentityProvider` 继续要求：

- 一个 21:9 横向三联图；
- front、three-quarter、right-side 三个等宽 panel；
- 同一只猫、统一尺度、姿势和光照；
- 保留眼睛、耳朵、花纹、体型、项圈和异常身份锚点；
- 无文字、边框、logo、水印、道具和额外动物。

生成图片进入现有切分流程。必须能被 3 等分，输出三张 PNG、每张的尺寸和 SHA-256，以及现有格式的 `manifest.json`。

## 11. Python 异步边界

为了让行为和图片共享一个异步 runtime：

- `IntentModel.generate_intent` 保持 async。
- `IntentModel.generate_intent` 增加 `available_props` 参数，所有 Fake Model 同步更新。
- `IdentityProvider.generate_sheet` 改为 async。
- `generate_avatar_views` 改为 async。
- 身份命令行脚本使用 `asyncio.run`。
- Fake Provider 与相应测试改为 async。
- 图片解码、哈希和文件原子写入保持确定性；大文件处理必要时放入 worker thread，避免阻塞事件循环。

不在同步 Provider 内嵌套 `asyncio.run`，避免 FastAPI 事件循环中出现不可组合的调用路径。

## 12. 配置与认证

删除：

- `GOOGLE_API_KEY`；
- `google_api_key` setting；
- Gemini 行为与图片模型名；
- `google-genai` 依赖。

新增的非敏感配置建议为：

| 环境变量 | 默认值 | 用途 |
| --- | --- | --- |
| `CODEX_COMMAND` | `codex` | Codex CLI 路径 |
| `CODEX_BEHAVIOR_MODEL` | 空 | 可选覆盖；空时使用 Codex 默认模型 |
| `CODEX_STARTUP_TIMEOUT_SECONDS` | `10` | initialize 超时 |
| `CODEX_DIRECTOR_TIMEOUT_SECONDS` | `30` | 行为 turn 超时 |
| `CODEX_IMAGE_TIMEOUT_SECONDS` | `300` | 图片 turn 超时 |
| `CODEX_MAX_CONCURRENT_TURNS` | `2` | 全局 turn 并发；兼容模式设为 `1` |

`CODEX_HOME` 继续遵循 Codex 自身语义，不由 PetLive 重写。用户只需在同一 OS 账户下完成一次 `codex login`。
三个 timeout 配置只允许缩短，不能超过表中的 10/30/300 秒安全上限。全局并发只接受 1 或 2。

启动子进程时使用受控环境变量集合，保留 Codex 正常运行需要的路径、区域设置、临时目录、证书/代理和显式 `CODEX_HOME`，不把无关应用密钥传给子进程。

## 13. Google 代码迁移

| 当前内容 | 目标内容 |
| --- | --- |
| `GeminiIntentModel` | `CodexIntentModel` |
| `GeminiIdentityProvider` | `CodexIdentityProvider` |
| `google-genai` | 删除 |
| `.env.example` 中的 `GOOGLE_API_KEY` | 删除，改为可选 Codex 本机配置 |
| `identity_model=gemini-*` | 删除 |
| `director_model=gemini-*` | 改为可选 Codex behavior model |
| Google fixture 脚本 | 使用 `CodexImageGenerator` 文本生图 |
| Google identity bake-off | 使用 `CodexIdentityProvider` 参考图生图 |
| Google SDK mock 测试 | 改为 app-server fake protocol 测试 |

迁移完成后，源码、依赖、示例环境变量、脚本和当前验证文档中不再把 Google Key 描述为运行前提。历史计划无需重写，保留其历史上下文；当前报告和操作说明必须更新。

## 14. 权限与隐私

- app-server 只通过本机 stdio 暴露，不监听网络端口。
- approval policy 不自动批准命令或文件扩权。
- 未知 server request 返回不支持，不能无限等待。
- 行为 thread 使用只读 sandbox。
- 图片 thread 只写独立任务目录。
- 不允许模型修改仓库、Unity 项目或验证分数。
- prompt、用户原图、图片 Base64、认证状态和 token 不进入常规日志。
- stderr 只保留有界尾部，输出到证据前必须脱敏本机路径和身份信息。
- 真实猫源素材及派生 bundle 保存在 Git 外的受控目录。
- 不发布真实猫源图的稳定摘要；合成 fixture 可按现有验证策略处理。

## 15. 健康检查与可观测性

健康状态至少包括：

- runtime 状态；
- app-server 是否存活；
- 最近一次 initialize 时间；
- 账户是否可用的布尔结果；
- imageGeneration 能力；
- 最近一次脱敏错误摘要；
- 启动与退休计数。

每个 turn 只记录：

- 本地请求 ID；
- thread/turn ID 的短摘要；
- 任务类型；
- 开始、结束和耗时；
- turn 终态；
- 是否降级；
- 错误类别，不记录完整 payload。

`/health` 在 runtime 可用时报告 ok；runtime 降级时报告 degraded 与可操作提示。业务 API 仍可用安全降级，不因模型服务暂时不可用而整体退出。

## 16. 测试策略

### 16.1 协议与生命周期单元测试

通过可控的 fake app-server 子进程覆盖：

- initialize、initialized、账户与能力探测；
- `skills/list` 的 imagegen 发现、禁用、缺失与歧义处理；
- request ID 并发与乱序 response；
- thread/turn 双重事件过滤；
- stdout EOF 与 stderr 有界收集；
- JSONL 损坏；
- timeout 后发送 turn/interrupt；
- 行为调用方在 30 秒截止时立即得到 fallback，不等待中断宽限期；
- thread/start、turn/start 与 turn 共享一个端到端 deadline；
- interrupt 无终态后的进程退休；
- 当前 turn 不自动重放；
- 下一请求的一次自动重启；
- 自动恢复失败后的连续请求不再拉起子进程，显式关闭再启动才重置预算；
- shutdown 清理活动 turn 与子进程；
- 行为和图片 lane 同时运行但不串线。

### 16.2 行为测试

- canonical schema 被原样传入 `outputSchema`；
- 合法 BehaviorIntent 被编译为合法 ActionPlan；
- 最终 agent message 选择规则稳定；
- 非 JSON、额外字段、非法 enum 和非有限数字降级；
- `reason_refs` 越权降级；
- 不存在的 prop target 降级；
- 行为 turn 出现任何工具或审批事件时降级；
- failed、interrupted、timeout 与 provider error 降级；
- cancellation 能到达 app-server；
- `/v1/direct` 成功和降级响应仍符合 Unity 协议；
- Pydantic 请求边界继续返回 422；
- app factory/fake runtime 测试证明普通单元测试不会启动真实 `codex` 进程。
- 本机恶意 prompt canary 烟测不得产生工具事件或回显隔离文件内容；失败时明确阻断工程验收，但不把通过宣称为生产安全证明。
- 本机兼容性烟测在同一 runtime 中并发发起一个最小结构化 turn 和一个文本生图 turn，要求 thread/turn 不串线且输出分别通过 JSON/PNG 验证；失败时把全局并发降为 1 后重新验证，而不是默认为并发可靠。

### 16.3 图片测试

- `localImage` 使用可访问的绝对路径；
- 任务目录内、通过 realpath/ownership/no-symlink 校验的 `savedPath` 成功；
- `savedPath` 位于任务目录外、为 null、symlink 或不可读时使用 Base64；
- item failed、turn failed 和 turn interrupted 均失败；
- 无生成 item、多个生成 item和错误 turn 的结果不会串用；
- 非 Base64、非图片、过大图片和解码炸弹被拒绝；
- 图片统一为 PNG；
- 临时目录成功与异常时都清理；
- 三联图不能被 3 等分时失败；
- 原有原子写入与 manifest 摘要仍通过。

### 16.4 迁移与回归测试

- Python 全量 pytest；
- Ruff、格式和 diff whitespace；
- wheel 独立安装后的 contract resource smoke test；
- 当前源码、依赖和 `.env.example` 无 Google 运行时残留；
- Unity Edit Mode 全量通过；
- Unity Play Mode 全量通过；
- 无效计划不能到达 Unity 正常播放；
- loopback 与离线 fallback 继续通过。

单元测试使用 fake app-server，不产生真实模型请求或额度消耗。

## 17. 本机真实模型验收

### 17.1 行为 bake-off

在一次固定 Git commit 的证据会话中：

1. 确认 `codex login` 和 app-server 能力。
2. 连续运行 20 次真实行为请求。
3. 每次输出都必须通过 BehaviorIntent 与 ActionPlan 校验。
4. 最多允许 2 次安全降级。
5. 每次行为总耗时不得超过 30 秒。
6. 保存计数、耗时、错误类别和 schema 摘要，不保存敏感 prompt。

### 17.2 身份 bake-off

1. 用 Codex 生成一张合成猫源图。
2. 对同一源图生成恰好五次身份三联图。
3. 每次必须生成 front、three-quarter、side、manifest。
4. 五份 manifest 必须绑定相同 source SHA-256。
5. 新增或复用不依赖人工分数的 artifact-only 预检，五次机器结构检查必须通过；此结果不得表述为 Gate PASS。
6. 生成便于盲评的对照材料，但不预填人工分数。
7. 收齐 15 行人工评分后再运行现有最终 verifier。

## 18. 证据封存

正式验证使用 Git 外的唯一会话目录，不能覆盖旧结果。会话级 evidence manifest 原子写入，并至少记录：

- Git commit 与工作树是否干净；
- Codex CLI/app-server 版本；
- app-server 能力探测；
- Unity 版本和 revision；
- UTC 开始/结束时间；
- 每条命令、退出码和汇总；
- 行为运行数、降级数和耗时分布；
- 五次身份 run ID；
- schema、测试 XML、图片和各 manifest 的路径、大小与 SHA-256；
- 任何已知 caveat。

单次身份 `manifest.json` 保持现有字段不变；会话级 manifest 负责绑定版本、运行和跨产物证据。Unity 原始许可日志不复制到公开证据中。

工程会话成功后只读封存，盲评模板也作为原始证据保持不变。三位评审者填写的是会话外副本；收齐后创建独立 Gate 1 sidecar，引用工程 manifest 的 SHA-256，并哈希三份原始评分、规范化 CSV、最终 verifier 命令与退出码。产品真实猫、授权记录、私有 bundle、Unity XML 与录屏同样进入独立的私有 product-proof sidecar，不回写工程会话，也不在当前报告公开真实源图稳定摘要。

## 19. P0 完成标准

### 19.1 工程完成

以下条件全部满足时，可声明“P0 工程实现完成，等待人工证据”：

- Gemini 运行时、Google Key 与 `google-genai` 已移除；
- 常驻 app-server 生命周期和失败恢复测试通过；
- `/v1/direct` 已使用 Codex Director；
- 行为 20 次实测全部形成合法计划，降级不超过 2 次；
- 合成 fixture 与五次身份产物完整；
- Python、打包、Unity Edit Mode、Unity Play Mode 全部零失败；
- 证据会话 manifest 完整；
- 验证报告不再把缺少 Google Key 作为阻塞。

### 19.2 Gate 1 人工完成

身份 Gate 只有在以下条件满足时才 PASS：

- 同样三位真实评审者独立盲评全部五次结果；
- 恰好 15 行、无重复 run/reviewer；
- 至少 12/15 行通过；
- 每行总分至少 9；
- `coat_anchors > 0` 且 `cross_view > 0`；
- 最终 verifier 退出码为 0；
- 项目 owner 在 CLI 外确认评审者真实性和独立性。

### 19.3 产品 Gate GO

完整 P0 产品 Gate 还要求：

- 一张 owner 授权的真实猫源图；
- 使用已接受的同一流水线生成该猫身份 bundle；
- owner 按相同身份标准复核；
- Unity 验证场景加载同一只猫的三视图，而非 procedural placeholder；
- 保留显示角度、动作与来源的验证场景录制；
- Gate 2、Gate 3 的持久证据通过各自的机器检查与证据 manifest 校验。

在缺少真人评分、真实猫素材或录制时，报告必须保持 NO-GO 或明确的 WAITING-FOR-HUMAN-EVIDENCE，不能用自动测试替代。

## 20. 兼容性与风险

### 20.1 App Server 实验状态

风险：app-server 和 `imageGeneration` item 可能随 Codex 更新变化。

缓解：

- 启动时做协议和能力探测；
- 记录已验证 Codex 版本；
- 为 0.146 的关键事件保存最小协议 fixture；
- 每次升级运行 initialize、schema turn、interrupt、localImage 和低成本 imagegen 兼容测试；
- 不通过猜路径或解析自然语言静默兼容未知协议。

### 20.2 本机认证依赖

风险：ChatGPT 登录过期或 Codex CLI 不可用。

缓解：行为安全降级、图片明确失败、健康检查提示 `codex login`，不维护第二份 token。

### 20.3 图片延迟与不稳定性

风险：单次图片生成耗时较长，输出不一定满足精确三联图结构。

缓解：300 秒超时、一次任务一个生成、严格图片与三联图验证、失败不覆盖旧产物。身份质量由五次 bake-off 和人工 rubric 决定，不在 Provider 中伪造成功。

### 20.4 单进程并发

风险：当前 app-server 对不同 thread 并发的公平性未形成稳定承诺。

缓解：每 lane 上限为 1、事件强关联、可配置全局串行降级，以及 fake-server 与真实烟测。

## 21. 实现后的交付顺序

1. 先完成协议客户端与 fake-server 测试。
2. 接入行为 Provider、Director 与 `/v1/direct`。
3. 接入图片生成器、身份 Provider 和脚本。
4. 删除 Google 依赖与更新文档。
5. 运行全量自动测试和 Unity 回归。
6. 运行本机 20 次行为与 5 次身份 bake-off。
7. 封存工程证据并更新风险报告。
8. 交付盲评材料，等待三位真人评分。
9. 用户提供授权真实猫素材后完成跨 Gate Unity 演示与录制。

在书面规格确认后，下一步应使用 `writing-plans` 技能生成逐任务实施计划，并按测试驱动方式执行；本规格本身不授权跳过设计复核直接修改运行代码。
