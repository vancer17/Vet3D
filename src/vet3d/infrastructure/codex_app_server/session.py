# 文件信息：Codex 原生会话的具体执行与查询职责。
# 用途：连接已装配的 app-server，维护真实轮次关联并转交中断与收尾。
# 边界：不读取 Settings 或凭证，不保存历史，不定义业务验收或建模循环。

"""复用原生会话、工具和历史，仅承担实际协议与连接所有权。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
import math
from pathlib import Path
from typing import Any

from .association import _save_association, read_association
from .client import AppServerClient, AppServerError, AppServerRequestRejected
from .query import TurnMessages, read_turn_result


class _TurnEvents:
    """仅持有当前连接的轮次通知，不维护原生工具状态机或历史副本。"""

    def __init__(self, logger: logging.Logger) -> None:
        """装配有界进度输出。

        :param logger: 由 Bootstrap 初始化的诊断输出。
        """
        self.logger = logger
        self.thread_id: str | None = None
        self.turn_id: str | None = None
        self.terminal: asyncio.Future[dict[str, Any]] | None = None

    def begin(self) -> asyncio.Future[dict[str, Any]]:
        """在提交前开始等待，允许完成通知早于提交回执。

        :return: 本轮唯一的终结通知 Future。
        """
        self.turn_id = None
        self.terminal = asyncio.get_running_loop().create_future()
        return self.terminal

    def receive(self, message: dict[str, Any]) -> None:
        """直接消费原生事实，只记录事件名与原生身份。

        :param message: 已由具体 JSONL 客户端解码的通知。
        """
        method = message.get("method")
        params = message.get("params", {})
        if not isinstance(params, dict) or params.get("threadId") != self.thread_id:
            return
        if method in ("turn/started", "turn/completed") and self.terminal is not None:
            turn = params["turn"]
            if self.turn_id is not None and turn["id"] != self.turn_id:
                self.logger.warning("忽略同一 thread 中不属于本轮的通知，不改变当前轮次身份")
                return
            self.turn_id = turn["id"]
            self.logger.info(
                "原生事件 %s threadId=%s turnId=%s status=%s",
                method, self.thread_id, self.turn_id, turn.get("status"),
            )
            if method == "turn/completed" and not self.terminal.done():
                self.terminal.set_result(turn)
        elif method in ("item/started", "item/completed"):
            item = params.get("item", {})
            self.logger.info("原生事件 %s type=%s itemId=%s", method, item.get("type"), item.get("id"))
        elif method == "error":
            # 完整错误和工具输出仍由原生会话保存、提供给模型；此处不转储内容。
            self.logger.warning("原生轮次发出错误通知，原因请查询原生会话；willRetry=%s", params.get("willRetry"))


async def _await_terminal(
    client: AppServerClient, terminal: asyncio.Future[dict[str, Any]],
) -> dict[str, Any]:
    """等待原生终结或真实断连，避免断连后一直等到业务期限。

    :param client: 当前具体连接。
    :param terminal: 已在提交前创建的通知等待。
    :return: 原生 turn/completed 的内容，不解释成业务验收。
    :raises AppServerError: 连接先于终结通知失效。
    """
    closed = asyncio.create_task(client.wait_closed())
    try:
        done, _ = await asyncio.wait((terminal, closed), return_when=asyncio.FIRST_COMPLETED)
        if terminal in done:
            return terminal.result()
        await closed
        raise AppServerError("连接已关闭，未取得轮次终结事实")
    finally:
        closed.cancel()
        await asyncio.gather(closed, return_exceptions=True)


async def _stop(client: AppServerClient, events: _TurnEvents, logger: logging.Logger) -> None:
    """通过原生接口中断轮次并清理它管理的终端，不接管每个工具进程。

    :param client: 拥有该原生会话的连接。
    :param events: 当前已观察的原生身份和终结通知。
    :param logger: 记录停止阶段的输出。
    :raises Exception: 无法确认原生中断或终端清理，不能报停止成功。
    """
    if events.thread_id is None:
        return
    if events.terminal is not None and not events.terminal.done():
        if events.turn_id is None:
            raise AppServerError("未取得 turnId，受理与停止情况未知；不自动重发任务")
        await client.request("turn/interrupt", {"threadId": events.thread_id, "turnId": events.turn_id})
        logger.warning("原生中断请求已受理；仍等待实际终结通知")
        async with asyncio.timeout(10):
            await _await_terminal(client, events.terminal)
    await client.request("thread/backgroundTerminals/clean", {"threadId": events.thread_id})
    logger.info("原生受管终端清理已回执；不证明逃逸进程、远端作业或宿主崩溃恢复")


class CodexSession:
    """为一次执行或查询持有一个具体连接，不重建原生建模循环。

    调用方在整个操作期间持有 session_directory 锁。每个实例只执行
    一次操作；操作结束关闭自有连接，跨命令接续使用已有原生关联。
    """

    def __init__(
        self,
        command: tuple[str, ...],
        *,
        directory: Path,
        environment: dict[str, str],
        model: str,
        logger: logging.Logger,
        secrets_to_hide: tuple[str, ...] = (),
    ) -> None:
        """接收显式装配的运行依赖并绑定唯一通知消费者。

        :param command: 已确定的 app-server argv，不包含密钥。
        :param directory: 调用方已锁定的会话目录。
        :param environment: 本次控制进程的完整环境，不在此发现或读取凭证。
        :param model: 本次明确选择并需核对回执的模型标识。
        :param logger: 已集中初始化的有界日志。
        :param secrets_to_hide: 装配提供的已知凭证值，仅交给客户端诊断替换。
        """
        self._directory = directory
        self._model = model
        self._logger = logger
        self._events = _TurnEvents(logger)
        self._client = AppServerClient(
            command,
            cwd=self.working_directory,
            env=environment,
            logger=logger,
            on_notification=self._events.receive,
            secrets_to_hide=secrets_to_hide,
        )

    @property
    def working_directory(self) -> Path:
        """提供当前候选文件观察与原生执行共同使用的工作位置。

        :return: 从会话目录单向派生的工作目录，不构成授权或隔离边界。
        """
        return self._directory / "work"

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[None]:
        """在单次原生操作周围完成握手与保持原有失败语义的收尾。

        :yield: 已核对原生状态目录的连接使用期。
        :raises Exception: 握手、主体或停止失败，不将未知结果改成成功。
        :raises asyncio.CancelledError: 收尾完成后传播调用方取消。
        """
        # 客户端负责创建失败和创建期间取消；重复使用拒绝不取得本次收尾权。
        await self._client.start()
        body_failed = False
        try:
            initialized = await self._client.request("initialize", {
                "clientInfo": {"name": "vet3d_experiment", "version": "0.1.0"},
                "capabilities": {"experimentalApi": True},
            })
            await self._client.notify("initialized", {})
            if initialized.get("codexHome") != str(self._directory / "native"):
                raise AppServerError("原生状态目录不符合本次装配，不继续提交")
            self._logger.info("原生握手完成 userAgent=%s", initialized.get("userAgent"))
            yield
        except BaseException:
            body_failed = True
            raise
        finally:
            stopping = asyncio.create_task(self._cleanup())
            cancelled_during_cleanup = False
            while not stopping.done():
                try:
                    await asyncio.shield(stopping)
                except asyncio.CancelledError:
                    cancelled_during_cleanup = True
            stopping.result()
            if cancelled_during_cleanup and not body_failed:
                raise asyncio.CancelledError

    async def _cleanup(self) -> None:
        """完成原生停止与控制连接关闭，不删除会话或工作文件。

        :raises Exception: 原生停止或控制进程关闭未确认。
        """
        try:
            async with asyncio.timeout(45):
                await _stop(self._client, self._events, self._logger)
        finally:
            await self._client.close()

    async def inspect(self) -> dict[str, Any]:
        """读取原生会话和最近十轮摘要，不提交目标或加载历史副本。

        :return: 保持 R02 格式的原生身份、状态、近期轮次和下一页游标。
        :raises Exception: 关联、原生读取或关闭失败。
        """
        association = read_association(self._directory)
        async with self._connection():
            result = await self._client.request("thread/read", {
                "threadId": association["thread_id"], "includeTurns": False,
            })
            thread = result["thread"]
            recent = await self._client.request("thread/turns/list", {
                "threadId": thread["id"], "limit": 10,
                "sortDirection": "desc", "itemsView": "summary",
            })
            return {
                "thread_id": thread["id"],
                "status": thread["status"],
                "recent_turns": [{"id": item["id"], "status": item["status"]} for item in recent["data"]],
                "next_cursor": recent["nextCursor"],
            }

    async def query(self, turn_id: str, *, cursor: str | None = None) -> TurnMessages:
        """读取指定原生轮次的一页最终答复，不启动或恢复模型轮次。

        :param turn_id: 本次明确查询的原生轮次身份。
        :param cursor: 原生上一页返回的不透明游标，None 表示第一页。
        :return: 本页原生最终答复及继续游标，不构成业务验收。
        :raises Exception: 关联、输入、原生读取或连接收尾失败。
        """
        association = read_association(self._directory)
        async with self._connection():
            return await read_turn_result(
                self._client, association["thread_id"], turn_id, cursor=cursor,
            )

    async def execute(
        self,
        *,
        create: bool,
        prompt: str,
        images: tuple[Path, ...],
        timeout_seconds: float,
    ) -> dict[str, Any]:
        """创建或续接原生会话，至多提交一个明确目标轮次。

        :param create: 是否创建新线程；否则只续接已有真实关联。
        :param prompt: 用户目标或有来源的事实，不在此制定建模修法。
        :param images: 本轮选中的真实图片文件。
        :param timeout_seconds: 本轮宿主等待期限，最多 900 秒，不是金额硬上限。
        :return: 原生 thread、turn 和状态，不构成资产验收。
        :raises Exception: 校验、通信或停止失败；原生 failed 仍作为真实结果返回。
        :raises asyncio.CancelledError: 取消后完成原生停止与连接收尾。
        """
        if not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 900:
            raise ValueError("轮次期限必须为有限正数且不超过 900 秒")
        if not prompt.strip():
            raise ValueError("目标不能为空")
        for path in images:
            if not path.is_file():
                raise ValueError("图片文件不存在")
        association = None if create else read_association(self._directory)
        async with self._connection():
            params: dict[str, Any] = {
                "model": self._model, "modelProvider": "deepseek", "cwd": str(self.working_directory),
                "approvalPolicy": "never", "sandbox": "danger-full-access",
            }
            # local 是所测原生内建环境身份，不是 Vet3D 新建的环境或工作区 ID。
            selection = {
                "environmentId": "local", "cwd": str(self.working_directory),
                "runtimeWorkspaceRoots": [str(self.working_directory)],
            }
            status = await self._client.request("environment/status", {"environmentId": "local"})
            info = await self._client.request("environment/info", {"environmentId": "local"})
            if status.get("status") != "ready" or info.get("cwd") != self.working_directory.as_uri():
                raise AppServerError("原生本地环境不可用或默认目录不匹配，不开始模型轮次")
            self._logger.info("原生 local 环境可用；每轮显式绑定工作目录，仍不等于隔离")
            if association is not None:
                existing = await self._client.request("thread/read", {
                    "threadId": association["thread_id"], "includeTurns": False,
                })
                recent = await self._client.request("thread/turns/list", {
                    "threadId": association["thread_id"], "limit": 10,
                    "sortDirection": "desc", "itemsView": "summary",
                })
                if existing["thread"]["status"]["type"] in ("active", "systemError") or any(
                    turn["status"] == "inProgress" for turn in recent["data"]
                ):
                    raise AppServerError("原生记录仍有活动轮次；先核查受理与进程，不自动开始下一轮")
                params["threadId"] = association["thread_id"]
                params["excludeTurns"] = True
            else:
                params.update({
                    "ephemeral": False, "historyMode": "paginated",
                    "environments": [selection], "allowProviderModelFallback": False,
                })
            result = await self._client.request("thread/start" if create else "thread/resume", params)
            thread = result["thread"]
            self._events.thread_id = thread["id"]
            if association is not None and self._events.thread_id != association["thread_id"]:
                raise AppServerError("原生恢复身份与已有关联不匹配")
            if create:
                _save_association(self._directory, self._events.thread_id)
            if (
                result.get("model") != self._model or result.get("modelProvider") != "deepseek"
                or result.get("cwd") != str(self.working_directory)
                or result.get("approvalPolicy") != "never"
                or result.get("sandbox", {}).get("type") != "dangerFullAccess"
                or (create and thread.get("environments") != [selection])
            ):
                raise AppServerError("原生实际模型、权限或环境选择与本次装配不匹配；身份已保留，不提交目标")
            inputs: list[dict[str, Any]] = [{"type": "text", "text": prompt, "text_elements": []}]
            for image_path in images:
                inputs.append({"type": "localImage", "path": str(image_path.resolve(strict=True))})
            terminal = self._events.begin()
            async with asyncio.timeout(timeout_seconds):
                try:
                    started = await self._client.request("turn/start", {
                        "threadId": self._events.thread_id, "input": inputs,
                        "cwd": str(self.working_directory), "environments": [selection],
                    })
                except AppServerRequestRejected:
                    self._events.terminal = None
                    raise
                acknowledged_id = started["turn"]["id"]
                if self._events.turn_id is not None and self._events.turn_id != acknowledged_id:
                    self._events.turn_id = acknowledged_id
                    self._events.terminal = asyncio.get_running_loop().create_future()
                    raise AppServerError("提前通知与提交回执的原生 turnId 不匹配，停止已确认的轮次")
                self._events.turn_id = acknowledged_id
                turn = await _await_terminal(self._client, terminal)
            if turn["id"] != acknowledged_id:
                raise AppServerError("终结通知与提交回执的原生 turnId 不匹配")
            return {
                "thread_id": self._events.thread_id,
                "turn_id": turn["id"],
                "status": turn["status"],
            }
