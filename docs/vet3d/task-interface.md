<!-- 文件信息：R03 应用级任务接口与本地入口的现行契约。
作用：维护任务输入、原生结果查询、候选文件观察与实际调用边界。
边界：不将原生答复或文件可读解释成业务验收，不提供 HTTP、产品授权或任务历史副本。 -->
# R03 应用级任务接口与本地入口

[分层设计与实施路线](layered-design-and-roadmap.md)维护完整产品目标与阶段安排；[R02 原生接入](native-agent.md)维护连接、环境、身份和停止契约。本文是 R03 当前应用接口的唯一维护位置，决定理由见 [ADR](adr/local-task-interface.md)。

当前消费者是本地实验入口与 Python 调用方。已提供明确要求提交、空闲会话续接、指定原生轮次的最终答复分页查询，以及明确文件引用的当前观察；没有 HTTP 服务、独立业务 taskId、数据库、任务状态枚举或第二份会话历史。BFF 的网络接入、产品授权和持久业务查询仍按实际消费者后续落实。

产品目标仍包括普通 RGB 照片、专用服务粗模、外观修订、骨架、蒙皮、动作、导出及约定验收。本条目让这些业务实验消费已有原生能力；[R04 生成服务](generation-service.md)由原生工具调用具体命令，本应用接口不解释供应商 HTTP 或将外部作业回执并入原生会话关联。接口可用不宣称动物处理、自动验收或正式资产交付已经实现。

## 应用输入与返回值

调用方通过 `vet3d.tasks` 公共导出使用以下契约，不读取 Bootstrap Settings 或供应商配置：

| 接口／类型 | 当前语义 |
| --- | --- |
| `TaskInput(instructions, images=(), deliverables=(), source="用户要求")` | 本次唯一输入类型：明确要求原文、选中的图片路径、约定交付引用及要求／评估事实来源。目标与来源不能为空；不包含线程身份或运行状态。 |
| `run_task(task, session, *, create, timeout_seconds)` | 校验显式图片文件，将要求、来源和交付引用格式化给原生 Agent，至多提交一个轮次；随后观察明确候选文件。`create=False` 仅续接已知空闲会话。 |
| `ExecutionObservation(native_result, candidates)` | 保留原生结果字典及当前候选事实。原生 `completed` 不派生为业务成功，缺文件也不会被隐藏。 |
| `inspect_task_result(session, turn_id, *, references=(), cursor=None)` | 读取指定原生轮次的一页最终答复，并观察调用方本次明确指定的文件。不开新模型轮次，不解析日志、回复中的路径或扫描目录。 |
| `ResultObservation(reply_page, candidates)` | 原生答复页与当前文件观察分别返回，不将两种不同来源的事实合并为验收结论。 |

`images` 使用 `Path` 元组，交付与查询引用使用字符串元组。图片提交前检查是否为当前可读的普通文件，不解码图片、不证明其内容有效或适合动物重建。图片仍由 R02 的原生 `localImage` 通路交给 Agent。

交付与查询引用相对于当前 `work/`，使用正斜线，可包含子目录；拒绝空值、绝对路径、驱动器写法、反斜线、`..`、控制字符、目录写法及规范化后重复的引用。交付引用可以省略，不据此生成默认资产或目录模板。`source` 是要求或事实的来源说明，不构成访问授权或可信评估认证。

`TaskInput` 的不可变值只约束本次调用对象；不冻结照片、脚本、工作文件或代码。格式化输入不增加建模步骤、固定工具列表或修复方案，动态规划和修订继续由原生 Agent 决定。

## 文件观察与原生答复

每个 `CandidateFile` 只有以下观察字段：

| 字段 | 含义 |
| --- | --- |
| `reference` | 调用方明确指定的原始相对引用 |
| `exists` | 定位时存在为 `True`、不存在为 `False`；越界未查询或无法确定时为 `None` |
| `readable` | 本次成功打开普通文件并尝试读取至多一个字节；空文件也可能可读 |
| `size_bytes` | 本次观察到的普通文件大小；未取得时为 `None` |
| `error` | 有限的定位或读取失败说明；成功时为 `None` |

文件观察允许指向工作目录内部的符号链接，拒绝已解析到工作目录外的目标；局部读取检查不代表整个任务环境已经隔离。检查期间文件仍可能变化，结果不是内容快照、完整性证明或正式资产登记。即使文件存在且可读，也不能证明它由本轮生成、写出完整、格式有效或质量通过。

`reply_page` 使用具体接入导出的 `TurnMessages(thread_id, turn_id, messages, next_cursor)`。一次请求最多读取 **50 个原生条目**，仅返回指定轮次中 `agentMessage` 且 `phase=final_answer` 的文本，不把中间分析或说明冒充最终答复。调用方沿原生游标分页；空消息且游标非空不表示没有答复，游标为空也不证明轮次已经终结。该文本仍是 Agent 的报告，不代替实际检查。

查询历史轮次时，回复来自该轮的原生记录，候选文件则是查询时的当前内容；文件可能已被后续轮次修改。接口不追认为“该历史轮次交付的原文件”，也不从 Agent 自述“成功”生成验收结果。原生轮次摘要继续由 `vet3d-agent inspect` 提供。

## 本地命令

本地入口为 `vet3d-task start`、`continue`、`query`。运行环境配置和鉴权来源沿用 [R02](native-agent.md#使用与配置)，不增加第二套 Settings 或凭证发现方式。`start`／`continue` 会真实调用模型并可能产生费用，须在当轮授权内使用：

```bash
uv run --frozen vet3d-task start \
  --session-dir /home/local-deploy/vet3d-experiments/example \
  --codex /usr/bin/codex --model deepseek-flash \
  --credential-file /absolute/path/deepseek.env \
  --prompt-file /absolute/path/goal.txt \
  --image /absolute/path/reference.png \
  --expect-file candidate.blend --expect-file candidate.glb \
  --source "用户要求" --timeout 900
```

`start` 创建新的仓库外会话目录；操作者应选在 API、原始照片和参考原件目录之外。`continue` 使用同一 `--session-dir`，明确提供新的要求或有来源的评估事实，且仅向空闲原生会话提交。图片和交付引用按本次需要提供；不从上次调用隐式继承业务要求，也不要求每次重发已有图片。

查询必须指定原生 `--turn-id`，无需密钥，不调用模型。以下 ID 为示例，应替换为实际回执：

```bash
uv run --frozen vet3d-task query \
  --session-dir /home/local-deploy/vet3d-experiments/example \
  --codex /usr/bin/codex --model deepseek-flash \
  --turn-id actual-native-turn-id \
  --expect-file candidate.blend --expect-file candidate.glb
```

`--image`、`--expect-file` 可按需重复；提交时 `--source` 默认“用户要求”。提交要求 `--prompt-file`，期限为有限正数且不超过 900 秒；它不是金额硬上限。查询用 `--cursor` 传回上一页的原生游标，不接受目标、图片、来源或轮次期限。`--model-catalog`、Codex 与模型的环境变量来源继续遵循 R02；这些程序条件不构成业务验收资格。

标准输出为对应观察结果的 JSON，诊断使用标准错误。CLI 返回 0 表示原生 `completed` 或本次查询完成，1 表示原生失败／中断、期限耗尽、通信或收尾问题，2 表示输入／配置／文件操作异常，130 表示宿主取消且收尾未抛失败。单个候选不存在或不可读时保留其观察项，不据此改写原生状态；查询退出 0 也可能包含缺失文件。调用方必须消费这些具体事实，不能把退出码当作验收门槛。

## 装配、关联与停止

Bootstrap 加载配置和必要凭证、初始化日志、持有会话目录锁，并显式构造具体 `CodexSession` 后注入任务操作。`vet3d.tasks` 只校验本次要求、调用具体接入并观察明确文件；`CodexSession` 持有一个 `AppServerClient`，承担原生握手、会话执行、通知、查询和收尾。没有通用运行时 Protocol、DI 容器、后台调度器或外层建模循环。

每个 `CodexSession` 只完成一次执行或查询，结束后关闭自有控制进程；后续命令使用新的连接和原有关联。`working_directory` 从同一会话目录单向派生，同时服务原生 cwd 和候选观察，不是另一份路径配置。R02 的公共 `run_agent` 和 `vet3d-agent` 继续服务已有原生接入调用，由同一具体会话实现执行，不维护第二份轮次逻辑。

当前仅保存 R02 原有 `session.json` 三字段关联，格式与用途见 [R02 身份说明](native-agent.md#身份文件与源码依赖)。调用者持有本次要求及交付／查询引用；实际已提交内容由原生历史保存。本条目不另存 `task.json`、输入快照、任务版本账本或完整历史。跨重启查询需要明确给出会话目录、原生轮次及关心的文件引用，知道这些标识不等于具有产品访问授权。

本地入口在整个操作期间持有原有独占锁。另一入口已使用该会话时，提交、续接和查询都明确拒绝；没有绕过锁另起进程查询活动任务。当前提供的是同宿主操作及原生历史读取，不是并发 BFF 查询服务。

本期没有独立 `cancel` 命令或按任务 ID 取消接口。Python 调用方取消自己持有的协程，本地 CLI 接收 SIGINT／SIGTERM，再由唯一原生连接所有者按 [R02 停止边界](native-agent.md#实际运行与停止边界)中断和收尾。断连、无回执或停止无法确认时保持失败／未知，不自动重发；受理不明不能解释成“没有执行”。模型终态、受管终端清理回执、实际进程停止及远端作业停止仍分别判断。

## 当前证据与后续范围

2026-11-29 已用安装后的 `vet3d-task query` 读取 R02 成功轮次 `01a2258f-fcb8-71a3-a38b-50368b2a33ae`：移除环境密钥并传入不存在的鉴权文件，仍退出 0，返回一条 773 字符的最终答复且无后续游标；该次查询未新增 LLM 轮次。候选观察分别报告 `final.blend` 可读、436878 字节，`final.glb` 可读、3032 字节，以及 `r03-not-created.glb` 不存在。

本机证据报告为 `/home/local-deploy/vet3d-r03-checks/20261129-local-query.json`，仅用于定位当前机器的实测记录。首次核查命令误填未登记型号，被配置校验拒绝且未启动运行时；随后按实际目录使用 `deepseek-flash` 查询成功，先前失败保留在诊断与报告中。原生工具、视觉修订、有限接续及信号停止的既有证据继续按 [R02](native-agent.md#验证事实与上层放行)原范围引用，不改写为 R03 新增真实建模验证。

本轮最终核查通过 90 项产品测试：Bootstrap 45 项、任务输入／文件观察／应用操作 24 项、原生客户端／查询／会话 21 项。既有参考工具 50 项通过、1 项 Windows 用例跳过。机械用例覆盖非法输入、真实文件读取、缺失及越界引用、分页与空页、原生失败传播、取消、无鉴权查询和会话重复使用时的收尾归属；替身不能证明模型理解、动物质量或产品自动验收。

在已安装的项目环境复核这些测试：

```bash
uv run --frozen python -B -m unittest discover -s tests/bootstrap
uv run --frozen python -B -m unittest discover -s tests/tasks
uv run --frozen python -B -m unittest discover -s tests/codex_app_server
uv run --frozen python -B -m unittest discover -s tests/hi3d
```

`uv sync --locked` 与最终 `uv build` 已通过。wheel 已核对包含新 CLI、任务与会话实现和模型目录，sdist 包含源码与声明的测试范围，均未迁入 Hi3D 发行原件。文本编码、中文说明与注解、文档本地链接／锚点和差异空白检查通过；没有设置覆盖率门禁，也没有为 R03 新增收费模型轮次。

R03 当前交接供本地实验和后续真实业务步骤使用。HTTP／BFF 接入、产品身份授权、必要业务持久查询、正式资产登记、生产隔离、费用硬限制及完整恢复仍后置；应用接口存在不代表这些服务化要求已经完成。后续由真实消费者补齐，不从本次包结构反推新增平台或通用状态机。
