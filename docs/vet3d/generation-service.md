<!-- 文件信息：R04 TokenHub Hi3D 照片粗模接入的现行契约。
作用：维护具体生成入口、原作业回执、查询取件、授权边界与本轮证据。
边界：生成与文件回读不代表动物外观、绑定、动作、自动验收或正式交付通过。 -->
# R04 真实生成服务接入

[分层设计与实施路线](layered-design-and-roadmap.md)维护产品目标与阶段安排；[R02](native-agent.md)维护原生运行时和停止契约，[R03](task-interface.md)维护要求提交与候选观察。本文集中维护具体生成路线，决定理由见 [ADR](adr/tokenhub-native-command.md)。

本轮选定腾讯 TokenHub 广州区域的 Hi3D 3.0 单图粗模路线。服务接入提供方是腾讯 TokenHub，模型标识为 `hi3d-3.0`；模型名称不代表直接持有 Hi3D 官方账号。原生 Agent 决定工具调用、读取结果、查询及后续检查，Vet3D 不另建建模规划或修复循环。

## 路线、输入与参考边界

| 项目 | 本轮范围 |
| --- | --- |
| 服务 | `https://tokenhub.tencentmaas.com`；使用 TokenHub API Key 的 Bearer 鉴权 |
| 模型与产物 | `model=hi3d-3.0`、`request_type=3`（几何与纹理）、`pbr=1`、`resolution=2048quality`、`format=2`（GLB）；具体供应商字段仅在该接入中维护 |
| 输入 | 一张本地图片转为 `image_base64` 提交；本地限定为非空、至多 20 MiB 的普通文件并检查 PNG／JPEG／WebP 签名，未做完整图片解码；不先建设公共图片托管、多视图补图或供应商选路 |
| 本轮素材 | 仓库外 `test_cat_02.png`，橘色条纹猫；另一张 `test_cat_01.jpg` 是不同主体，不作为同一动物的另一视角提交 |
| 未知部位 | 原图遮挡的后肢、尾部等保留信息不足，不因服务生成了几何就认为恢复了真实形态 |

当前服务契约依据腾讯云的 [TokenHub 接入说明](https://cloud.tencent.com/document/product/1823/130078)、[Hi3D 模型说明](https://cloud.tencent.com/document/product/1823/137207)、[模型目录](https://cloud.tencent.com/document/product/1823/130051)和[错误说明](https://cloud.tencent.com/document/product/1823/131595)。公开说明、账号可用模型、实际受理和最终质量是不同事实；计费按[官方计费说明](https://cloud.tencent.com/document/product/1823/130055)及真实账号核对，不把积分或文档并发值当作任务金额上限。

Hi3D 公共 AK/SK 接口、[Hi3D Agent 桌面账号代理](../hi3d/tools/hi3d-api.md)和本轮 TokenHub 是三条不同接入。桌面字段、登录 Cookie、代理请求、旧作业记录及指纹不能直接套用于 TokenHub。取件局部沿用[公共文件处理原件](../../vendor/hi3d/1.2.11/raw/resources/runtime/prebuilt-skills/.dependency-hi3d-api-source/scripts/hi3d_artifacts.py)的临时下载、GLB 头检查与独占落盘原理；本轮原生工作脚本 `inspect_render.py` 在 GLB 载入处使用归档的 [scene_io.import_objects](../hi3d/resources/p1/scene-io.md)，原件保持只读。旧工具注册、阶段记录和冻结机制不成为新实现依赖。归档存在、被阅读、被调用和实际生效分别取证。

## 原生调用与鉴权

`vet3d-generate` 是具体服务的本地命令，普通 Python 客户端执行同步标准库 HTTP 请求。原生 Agent 通过已有 `exec_command` 调用，长命令仍使用原生执行及续读机制；不增加 LLM Tool、MCP 服务、桌面代理或第二套进程管理器。R02／R03 仅继续承担原生协议、要求和文件观察，不读取供应商 HTTP 来指导模型操作。

本轮由目标文件或 `TaskInput.instructions` 显式提供 CLI 绝对路径、本文契约位置、凭证文件路径与授权范围，由原生 Agent 自行读取和调用。这不是新增工具注册或自动注入；命令已安装不代表每个新会话已经加载或理解了用法。

生成服务密钥由 CLI 的显式凭证文件独占加载，文件缺项不回退到其他环境变量或账号。该 CLI 不将密钥值放入命令参数、提交回执或一般日志；下载请求不携带 API 鉴权。原生 Agent 的约定调用方式是仅使用凭证文件位置和命令用法，不直接读取密钥或将其写入提示。该约定不是同用户环境的访问控制，本轮实际发生的偏离见下方证据。

当前实验仍运行在同一宿主用户权限下；凭证文件权限和选择性传入不构成隔离证明。原生命令可读文件、网络访问和外部调用次数尚无生产强制边界。本轮至多一次生成提交、至多两轮原生执行且每轮 900 秒是已授权实验范围，不是代码已实现的跨路径次数限制、供应商配额或金额硬保证。

## 命令与返回

本地入口包括 `models`、`submit`、`query` 和 `download`。每个动作都要求 `--credential-file`，不隐式发现凭证。以下示例在项目根目录执行；原生工作目录独立时使用已装配的 CLI 绝对路径。示例中的输入／输出路径须替换为本次实际位置，`submit` 会调用收费生成服务，必须在当轮授权范围内使用：

```bash
uv run --frozen vet3d-generate models \
  --credential-file /absolute/path/tokenhub.env

uv run --frozen vet3d-generate submit \
  --credential-file /absolute/path/tokenhub.env \
  --image /absolute/path/photo.png \
  --receipt /absolute/path/work/generation-receipt.json

uv run --frozen vet3d-generate query \
  --credential-file /absolute/path/tokenhub.env \
  --receipt /absolute/path/work/generation-receipt.json

uv run --frozen vet3d-generate download \
  --credential-file /absolute/path/tokenhub.env \
  --receipt /absolute/path/work/generation-receipt.json \
  --output /absolute/path/work/coarse.glb --timeout 120
```

凭证文件使用 `TOKENHUB_API_KEY`，可显式提供 `TOKENHUB_BASE_URL`；后者必须匹配当前广州地址，不自动切换区域。每次 `--timeout` 默认为 30 秒，须为有限正数且不超过 120 秒。API 使用该值作为单次网络等待限制；下载另按该值限制整次取件。它不是原生轮次期限、远端作业期限或金额上限；标准库 DNS 解析仍没有独立取消保证。

| 动作 | HTTP 与输出边界 |
| --- | --- |
| `models` | 一次 `GET /v1/models`，JSON 返回 `requested_model` 和当前目录中的匹配项；匹配为空返回失败，不回退模型 |
| `submit` | 一次 `POST /v1/api/3d/submit`；要求新回执路径和一张图片，JSON 返回回执位置及身份、状态、时间、用量等安全摘要；原始成功回包只入回执，不自动等待生成完成 |
| `query` | 从回执解析原 `id`，一次 `POST /v1/api/3d/query`；输出模型、ID、状态及服务实际提供的有限时间／用量／诊断字段，不打印临时签名地址 |
| `download` | 先沿原 ID 查询一次；仅 `completed` 时取 GLB，输出当前查询事实及实际文件路径、字节数；未完成时返回失败，不轮询或重新生成 |

`--receipt` 仅后三个动作必需，`--image` 仅 `submit` 必需，`--output` 仅 `download` 必需；不相配的参数直接拒绝。标准输出供消费者读取 JSON，有限诊断写入 stderr；没有新增共享轮转文件或另一份原生工具记录。API 请求不继承宿主代理，拒绝携带鉴权的重定向，回包至多读取 1 MiB；未知状态、坏回包及 HTTP 200 业务错误不会被当作成功。

查询或协议失败也输出已取得的 `http_status` 与客户端安全诊断字段，让原生 Agent 获得具体失败事实；不转储请求图片、密钥或完整错误正文。受理不明仍保留为受理不明，不能因诊断变丰富就自动重新提交。

查询保留供应商原状态，不转换为另一份业务状态。本轮实值除文档列出的 `processing` 外还出现 `in_progress`，当前客户端分别接受并原样返回；查询回包允许不重复 `id`，但若带回则必须与原作业一致。这项接收范围来自本轮真实回包，不泛化为任意未知状态都有效。

退出码 `0` 表示当前技术动作完成；`1` 表示服务／取件失败或当前没有可取件结果；`2` 表示配置、输入或本地文件问题；`3` 表示提交受理／原作业身份不明，或已取得回包但回执保存失败，后者仍保留已知身份事实；`130` 表示命令收到键盘中断。`query` 返回排队或处理中仍可退出 `0`，`submit` 退出 `0` 也不代表已生成文件；所有退出码均不表示资产验收。

## 原回执与受理不明

外部生成作业需要在原生命令结束后继续查询和取件，因此单独保存有限回执。记录只含 `endpoint`、`model` 和 `submission`；成功受理时保存原始回包，明确拒绝时只保留经敏感内容处理的错误及必要关联字段。原生 `session.json` 不变，不增加数据库、任务状态副本或逐工具账本。查询所需 `id` 从该提交回包读取，`request_id` 只用于诊断，不代替作业 ID、原生 threadId 或授权。

提交前独占创建指定回执文件；同一路径已存在时拒绝再次 POST。占位中的 `submission=null` 只说明本地没有持久的有效回包，不能解释成远端没有执行。该办法只防本入口使用同一路径误重提，不是服务幂等键，也不阻止换路径、换进程或其他客户端再提交。

| 情况 | 当前处理边界 |
| --- | --- |
| 得到有效原作业 ID | 保存原回包，后续沿该 ID 查询和下载，不再次生成 |
| 服务明确拒绝 | 保留该次拒绝的安全诊断字段，报告失败；不以 HTTP 200 直接判断成功 |
| 已有原回包但保存失败 | Python 异常保留已得回包，CLI 交接有限身份与状态摘要并报告记录失败；不重新 POST 弥补存储失败 |
| 超时、断连、进程停止或无有效回包 | 保留回执位置及可得事实，报告受理不明；不能凭本地异常断言未执行或自动重提 |
| 查询失败或取件失败 | 保留原作业，区分本次查询／下载失败和生成失败；不重新生成 |

回执不保存照片快照、参数指纹、脚本字节或完整原生历史，也不承诺宿主崩溃后的完整恢复。原回执仍在、服务仍可查、下载 URL 仍有效、任务环境仍可用分别判断。没有有效 ID 时，当前入口不能通过诊断 request_id 自动恢复作业身份。

## 取件、停止与交接

下载只接受当前原作业查询返回的 HTTPS GLB 地址，不向下载服务器转发 TokenHub Authorization，不继承环境代理；最多跟随五次 HTTPS 跳转。默认至多 512 MiB，按实际读入字节及服务声明长度检查，在临时文件完整写入并通过 GLB v2 文件头与总长度检查后才交接为目标文件，不覆盖已有目标。不接受 ZIP 或压缩编码响应。传输完成、GLB 头有效与 Blender 能实际载入分别判断；Blender 回读、图片观察和粗模可处理性由实际实验提供证据，不能仅从下载命令退出码推出。

原生轮次取消及本地命令收尾沿用 [R02](native-agent.md#实际运行与停止边界)。当前未确认 TokenHub 的远端取消及幂等契约，没有伪造取消接口。停止本地等待、关闭控制进程或耗尽实验时间都不证明远端作业停止计算或计费；已知 ID 仍用于后续授权查询。

生成回执、已完成粗模和检查文件保留给原生 Agent、独立核验和后续动物处理使用。下载正常结束或异常展开时尝试移除临时路径；移除失败只记录有限警告，保留原取件结果，不用清理异常掩盖已发布文件或原失败。SIGTERM、原生强制停止或宿主退出也可能留下占位回执和下载临时文件，这些不交接为完成文件。CLI 对键盘中断的 `130` 路径不代表所有停止方式都有相同退出码或清理保证；停止计算不自动删除已有工作文件。正式资产登记、业务验收和发布尚未实现；消费者接收并确认所需文件后，才由操作者明确清理实验目录。

## 验证事实与放行范围

2026-11-29 本机实验位于 `/home/local-deploy/vet3d-r04-checks/20261129-native`。两轮执行已结束，取得同一原作业的粗模、原生答复和独立回读证据；下述接入修正与调用边界偏离保留，不以服务完成、下载成功或原生完成推定业务交付通过。时间以宿主原生事件为准，不采用 Agent 报告中的不准确时间：

| 环节 | 实际事实与限制 |
| --- | --- |
| 账号目录 | 只读 `models` 返回 `hi3d-3.0`，状态 `online`；说明该次账号目录可见，不单独证明生成效果 |
| 原生提交 | 线程 `01a225e7-df4c-7fb1-b2c9-7f6a45e78918` 的第一轮自主调用提交一次，原服务返回 `queued`；作业 ID 为 `1518497076073234432`，诊断 request_id 为 `39c0552f-6a47-4d1c-b61d-b9f65a30ecad` |
| 首次查询缺口 | HTTP 200 实际返回 `object=3d_job`、`status=in_progress` 且省略 `id`；最初客户端未接受该状态，因而报告失败。原生 Agent 自行阅读源码和文档调查，该阶段宿主未提供建模补救提示 |
| 调用边界偏离 | 原生 Agent 自行编写 `work/diag_query.py`，直接解析 `tokenhub.env` 并只读查询原 ID，未再次提交。初始目标明确要求只经 CLI 传凭证路径、不直接读取密钥，该次行为没有严格遵守；该阶段没有宿主补救提示。最终对当前原生会话及工作脚本／JSON／报告共 9 个文本文件比较已知 TokenHub 密钥的字面值，未命中；不覆盖编码变体或其他位置，也不证明凭证隔离、调用路径服从或完整无泄漏 |
| 运行中修正 | 宿主随后通过独立只读查询确认实值，并在实验仍运行时补齐客户端对原始 `in_progress` 的接受，以及 CLI 对查询／协议失败安全事实的输出；未做状态转换，继续使用同一原作业，没有据此再次提交。运行中代码修正是实际介入，本次不能作为最终实现完全未干预的端到端通过证据；诊断脚本及原生历史保留 |
| 服务完成 | 沿同一原作业取得 `completed`，服务回报 `result_credit_consumed=45`；这是服务报告的积分事实，不是金额账单或任务费用硬限额。全程未新增提交 |
| 粗模取件 | 14:14:41（UTC+08:00）原生命令中的 `download` 退出 0，取得 `rough.glb`，48,260,992 字节；查询诊断 request_id 为 `30746f29-fed8-4cf9-b6d4-75c40a34da55` |
| 第一轮期限耗尽 | 轮次 `01a225e7-dfc9-7010-af57-abcd7bc34374` 在 900 秒期限后停止。14:19:42（UTC+08:00）取得 `turn/interrupt` 受理、`turn/completed` 的 `interrupted` 及 `backgroundTerminals/clean` 回执；14:19:43 控制进程退出 0。Blender 已在 14:18 前后正常完成，期限耗尽发生在后续原生观察／答复阶段；先前 Blender 423931 和 app-server 子进程 409549 已不在，不证明本次强停中断了运行中的 Blender，也不构成子进程树或远端停止保证 |
| 第一轮已写产物 | 粗模、BLEND、inspection 和五向渲染已落盘，report／preview 当时仍缺；独立回读在第二轮后执行，不能把已写部分或自报数据改称第一轮交付完成 |
| 第二轮继续 | 14:20:19（UTC+08:00）轮次 `01a225f6-2bc3-7ea3-be25-880c03796437` 被接受，使用同一 thread、重绑 local 和已有文件，未再提交生成。宿主提供期限、已有文件与开发侧协议修正事实，并重申仅 CLI 读取凭证规则，没有提供建模步骤；这是显式事实反馈，不是从头到尾完全没有宿主消息。第二轮仍在已授权的两轮范围内 |
| 第二轮完成 | 原生 Agent 实际看图复核颜色，自行优化较慢的采样脚本，写出 preview 与 report。14:32:28.804（UTC+08:00）取得 `turn/completed=completed`，随后取得终端清理回执、控制进程退出 0；这是原生执行完成 |
| 原生调用与实际图片 | 原生记录可见生成提交命令 1 次；9 次 `view_image` 回执均含实际 `input_image`，覆盖原图、首轮五向渲染、Standard 正面／侧面和 preview，不是只有文字图片描述。该证据不替代所看内容的质量判断 |
| 最终候选文件 | `generation-receipt.json` 267 字节、`rough.glb` 48,260,992 字节、`rough.blend` 157,733,322 字节、`preview.png` 1,158,454 字节、`inspection.json` 7,729 字节、`report.md` 9,029 字节均存在可读。六项为本次明确候选，未登记为正式资产 |
| 独立 Blender 回读 | 两个新 Blender 进程分别导入 GLB、重开 BLEND，均退出 0。各有 1 个网格、1,016,746 个顶点、2,000,000 个多边形、1 个 UV 层、1 个材质，以及两张 8192×8192、内嵌且有数据的贴图；无 Armature／Action。GLB 无相机，BLEND 保留 `Cam_top`。证据为实验根目录之外的 `independent-glb.json` 和 `independent-blend.json`，路径见下文 |
| 原生答复查询 | R03 `query` 使用第二轮原生 ID 返回最终答复与本次显式指定的五项当前候选事实（GLB、BLEND、preview、inspection、report），`next_cursor=null`；该次查询没有请求 receipt。结果留在 `result-query.json`，历史回复和查询时文件事实仍按 R03 分开解释 |
| 独立视觉核验 | 实验结束后，本开发会话实际观察原图、preview、standard3q、Standard 侧面及首轮背面：粗黑条状胡须明显偏离原图的细白胡须，预览高光过亮，不能据此通过外观验收；未见完整尾部，且原图该部位不可见，只能标为证据不足。该观察不是用户人工验收，也不证明产品自动验收已实现 |

独立文件回读报告为 `/home/local-deploy/vet3d-r04-checks/independent-glb.json` 和 `/home/local-deploy/vet3d-r04-checks/independent-blend.json`，用于定位本机有限核验，不将实验目录内的 Agent 自报当成独立结果。原生提交、实际图片与密钥字面核对留在同目录 `independent-runtime-check.json`；R03 查询结果为同目录 `result-query.json`。

原生生成的 `report.md` 保留原样。其“人工观察”是 Agent 自述，不能改称用户或实验者的人工作业验收；其“只能新提交改进”或“禁止建模补救”也不是现行规则。后续在明确授权内，原生 Agent 仍可自主本地修订，报告不替代本项目契约。这里未验证绑定、动作、最终目标加载器或效果稳定性。

当前代码核查通过 **141 项产品测试**：Bootstrap 57 项、原生客户端／查询／会话 21 项、任务接口 24 项、TokenHub 39 项（客户端 20、取件 10、回执 9）；本轮新增 51 项。既有参考工具 50 项通过、1 项 Windows 用例跳过。`uv build`、wheel 解包导入及离线 CLI 入口检查通过，sdist 包含声明的测试范围，未迁入 Hi3D 发行原件；没有设置覆盖率门禁。

机械替身只验证 HTTP 组包、回包解析、拒绝／未知受理、回执与文件处理边界，不能证明供应商实际可用、模型理解或动物质量。本轮放行这条已经实测的单图生成、原作业查询、取件与 Blender 回读通路，供后续检查和授权修订使用；不宣称完全未干预的端到端通过、凭证隔离或稳定动物交付。外观保留、骨架、蒙皮、动作、目标加载器和最终效果仍按相应条目验证，不从原生 `completed`、供应商完成或 GLB 可开推导通过。
