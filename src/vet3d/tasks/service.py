# 文件信息：R03 应用级任务操作。
# 用途：把明确的要求交给具体原生接入，并分别返回执行、回复与文件事实。
# 边界：不解释建模错误、不安排修法、不存任务状态或原生历史，不作业务验收。
"""供本地入口与 Python 调用方使用的薄任务操作。"""

import asyncio
from dataclasses import dataclass
from typing import Any

from vet3d.infrastructure.codex_app_server import CodexSession, TurnMessages

from .contracts import CandidateFile, TaskInput, render_input, validate_references
from .files import inspect_candidates, validate_image_files


@dataclass(frozen=True)
class ExecutionObservation:
    """一次提交的原生结果与当前文件观察，不是任务验收结论。

    :param native_result: 具体接入返回的原生事实，不转换为镜像业务状态。
    :param candidates: 本次明确关心的文件；存在不证明由本轮生成。
    """

    native_result: dict[str, Any]
    candidates: tuple[CandidateFile, ...]


@dataclass(frozen=True)
class ResultObservation:
    """指定轮次的一页最终回复与当前文件观察，保持两个事实来源独立。

    :param reply_page: 原生记录中的最终回复文本及分页游标，不代表验收。
    :param candidates: 当前工作目录内明确指定文件的实际观察。
    """

    reply_page: TurnMessages
    candidates: tuple[CandidateFile, ...]


async def run_task(
    task: TaskInput, session: CodexSession, *, create: bool, timeout_seconds: float,
) -> ExecutionObservation:
    """提交一次明确要求或追加事实，由原生 Agent 决定全部建模操作。

    调用者持有会话目录锁；取消当前协程即传给唯一原生执行所有者。
    create=False 仅续接已知空闲会话，不自动追加到活动或受理不明轮次。

    :param task: 唯一的本次输入，不包含部署 Settings 或供应商凭证。
    :param session: Bootstrap 显式构造的具体接入，不是通用运行时端口。
    :param create: 创建原生会话或使用既有关联。
    :param timeout_seconds: 已明确的本轮期限，不是金额硬上限。
    :return: 原生执行与当前候选事实；缺文件不被掩盖为业务成功。
    :raises Exception: 输入、接入或停止失败；不自动重发。
    :raises asyncio.CancelledError: 收尾后传播取消，不合成为成功结果。
    """
    await asyncio.to_thread(validate_image_files, task.images)
    native_result = await session.execute(
        create=create, prompt=render_input(task), images=task.images,
        timeout_seconds=timeout_seconds,
    )
    candidates = await asyncio.to_thread(
        inspect_candidates, session.working_directory, task.deliverables,
    )
    return ExecutionObservation(native_result=native_result, candidates=candidates)


async def inspect_task_result(
    session: CodexSession, turn_id: str, *, references: tuple[str, ...] = (),
    cursor: str | None = None,
) -> ResultObservation:
    """读取一页原生最终回复与指定文件，不解析日志或自述中的路径。

    :param session: 已装配为无鉴权查询的具体接入；调用者持有目录锁。
    :param turn_id: 明确选择的原生轮次身份，不从身份推导权限。
    :param references: 调用方明确关心的工作目录相对文件引用。
    :param cursor: 上次原生回包的分页游标，不自行解释或生成。
    :return: 当前一页回复与文件观察；空页不表示没有执行。
    :raises Exception: 非法输入或原生查询失败，不能返回伪空成功。
    """
    validate_references(references)
    if not turn_id.strip() or cursor == "":
        raise ValueError("查询需要非空轮次身份，游标只能省略或使用原回包")
    page = await session.query(turn_id, cursor=cursor)
    candidates = await asyncio.to_thread(
        inspect_candidates, session.working_directory, references,
    )
    return ResultObservation(reply_page=page, candidates=candidates)
