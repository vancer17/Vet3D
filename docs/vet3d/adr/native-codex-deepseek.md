<!-- 文件信息：R02 具体原生接入决定的理由记录。
作用：解释本轮选择及未采用方案，现行契约只维护在 native-agent.md。
边界：不是新的实施条目、运行时选型评审流程或生产版本承诺。 -->
# R02：直接使用原生 Responses 与本地执行环境

2026-11-29 采用。用户已确认 Codex app-server 直接承载唯一建模循环，本次只确定具体实验接线；[现行契约与证据](../native-agent.md)维护实际行为。

- 选用已安装的 0.165.0，以该版本生成的协议定义与实际握手核对字段，不先升级，也不把历史相同版本的实验当作新模型证明。
- 采用 stdio；当前消费者是一个本地实验宿主，不需要 WebSocket 服务、连接池或远端执行服务器。
- 采用 `deepseek-flash` 与供应商原生 Responses。供应商已有工具和图片接入说明，不为假定不兼容提前建设转换代理；工具、图片和实际完成质量仍必须真实验证。[DeepSeek Codex 接入](https://api-docs.deepseek.com/quick_start/agent_integrations/codex/)、[Responses 说明](https://api-docs.deepseek.com/guides/responses_api/)。
- 0.165.0 的自定义模型目录需要基础指令。使用简短 Vet3D Agent 职责描述，不假设省略后会采用默认指令，不迁入官方一键安装脚本的个人配置、搜索服务和长提示词。[该版本模型类型源码](https://raw.githubusercontent.com/openai/codex/rust-v0.165.0/codex-rs/protocol/src/openai_models.rs)。
- 新增具体双向 JSONL 客户端，因为 R01 的有限机械检查函数关闭 stdin、合并输出并截断诊断，不适合作为长期协议连接。没有建立通用 Runtime Protocol；原生原有工具与会话职责继续直接复用。[原生 app-server 文档](https://learn.chatgpt.com/docs/app-server)。
- 使用专用原生状态目录和必要线程／文件关联，支持实验续接并避免修改个人 Codex 配置；不复制历史，不增加执行账本。凭证通过原生 `env_key` 接入，当前实验不宣称进程或文件权限隔离。[原生配置参考](https://learn.chatgpt.com/docs/config-file/config-reference)。

第一轮曾错误地将空环境数组当成本地环境选择，实际工具全部不可用。按原生接口修正为已核查的 local 环境并逐轮重绑；保留该失败轮次，不恢复旧远端部署拓扑，也不因此建设任务环境平台。
