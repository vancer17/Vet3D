# 文件信息：Codex app-server 的具体 JSONL／stdio 客户端。
# 用途：关联 RPC 回执、消费原生通知并持有本次控制进程。
# 边界：不保存历史、不重发请求、不接管建模规划或原生工具子进程。

"""连接一个 app-server 控制进程，保留请求受理不明的事实。"""

import asyncio
import codecs
from collections.abc import Callable
import json
import logging
import math
from pathlib import Path
import re
from typing import Any


_MAX_FRAME_BYTES = 16 * 1024 * 1024
_STOP_GRACE_SECONDS = 1.0
_STDERR_LOG_BYTES = 64 * 1024


class AppServerError(RuntimeError):
    """表示本地连接、协议或控制进程关闭失败，不代表业务任务失败。"""


class AppServerRequestRejected(AppServerError):
    """表示收到原生 RPC 错误回执，不保留 data 或请求参数。"""

    def __init__(self, code: int, safe_message: str = "") -> None:
        """保留错误码和已做已知凭证替换的有限诊断。

        :param code: 原生 JSON-RPC 错误码，不是业务状态。
        :param safe_message: 客户端已处理的有限 message，不含 data。
        """
        self.code = code
        super().__init__(f"app-server 拒绝请求，RPC 错误码：{code}；{safe_message}")


class AppServerRequestOutcomeUnknown(AppServerError):
    """表示未取得确定回执；调用方不得据此认为未执行或自动重发。"""


def _encode(message: dict[str, Any]) -> bytes:
    """编码一条完整 JSONL 消息，在写入前拒绝非法或超大载荷。

    :param message: 调用方或具体协议处理产生的消息。
    :return: 包含末尾换行的 UTF-8 字节。
    :raises AppServerError: 载荷无法编码或超过当前连接的有限帧上限。
    """
    try:
        frame = (json.dumps(message, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise AppServerError("app-server 请求不是可编码的 JSON 对象") from None
    if len(frame) > _MAX_FRAME_BYTES:
        raise AppServerError("app-server 请求超过 16 MiB 单帧上限；尚未写入")
    return frame


def _invalid_constant(value: str) -> None:
    """拒绝 Python 解码器默认允许的非标准 JSON 数值。

    :param value: NaN 或 Infinity 等协议外的常量文本。
    :raises ValueError: 当前帧不符合 JSON。
    """
    raise ValueError("非标准 JSON 常量")


async def _finish_owned[T](task: asyncio.Task[T]) -> bool:
    """取得已拥有的创建或关闭任务，不让重复取消遗失进程。

    :param task: 必须收取结果的本客户端任务。
    :return: 等待过程中是否收到取消。
    """
    cancelled = False
    while not task.done():
        try:
            await asyncio.wait((task,))
        except asyncio.CancelledError:
            cancelled = True
    return cancelled


class AppServerClient:
    """持有一个具体 stdio 连接；初始化与业务 RPC 由装配调用。

    原生通知同步交给轻量回调，不在客户端积累历史。实例关闭或失效后
    不复用；重新连接须由调用方显式新建实例并按原生机制恢复会话。
    """

    def __init__(
        self,
        command: tuple[str, ...],
        *,
        cwd: Path,
        env: dict[str, str],
        logger: logging.Logger,
        on_notification: Callable[[dict[str, Any]], None],
        request_timeout: float = 30,
        secrets_to_hide: tuple[str, ...] = (),
    ) -> None:
        """接收已装配的程序、环境和通知消费者，不自行发现配置。

        :param command: app-server 程序及参数；不会写入日志。
        :param cwd: 控制进程的明确工作目录。
        :param env: 子进程的完整环境；不会写入日志或关联文件。
        :param logger: 已集中初始化的有界日志对象。
        :param on_notification: 同步、轻量且不阻塞的原生通知消费者。
        :param request_timeout: 单次协议写入与回执等待的有限期限。
        :param secrets_to_hide: 装配明确提供的实际凭证值，仅做字面替换。
        :raises ValueError: 命令为空或期限非法。
        """
        if not command or not math.isfinite(request_timeout) or request_timeout <= 0:
            raise ValueError("app-server 需要非空命令和正的有限请求期限")
        self._command = command
        self._cwd = cwd
        self._env = env.copy()
        self._logger = logger
        self._on_notification = on_notification
        self._request_timeout = request_timeout
        known_secrets = tuple(sorted((value for value in secrets_to_hide if value), key=len, reverse=True))
        self._secret_pattern = re.compile("|".join(re.escape(value) for value in known_secrets)) if known_secrets else None
        self._secret_tail_length = max((len(value) for value in known_secrets), default=1) - 1
        self._process: asyncio.subprocess.Process | None = None
        self._creation: asyncio.Task[None] | None = None
        self._closing: asyncio.Task[None] | None = None
        self._readers: tuple[asyncio.Task[None], ...] = ()
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._next_id = 1
        self._write_lock = asyncio.Lock()
        self._disconnected = asyncio.Event()
        self._failure: str | None = None

    def _diagnostic(self, text: str, byte_limit: int) -> str:
        """替换装配已知凭证后限制诊断大小，不扫描协议字段树。

        :param text: 服务端 message 或 stderr 的待输出文本。
        :param byte_limit: 本次允许写入的 UTF-8 字节上限。
        :return: 已替换且有限的诊断文本。
        """
        if self._secret_pattern is not None:
            text = self._secret_pattern.sub("[已隐藏]", text)
        encoded = text.encode("utf-8", errors="replace")
        return encoded[:byte_limit].decode("utf-8", errors="ignore")

    async def start(self) -> None:
        """创建本次控制进程并开始读流，不隐式执行 initialize 或模型请求。

        :raises AppServerError: 启动失败、实例已启动或已关闭。
        :raises asyncio.CancelledError: 创建期间取消，已收取并关闭所创建进程。
        """
        if self._creation is not None or self._closing is not None:
            raise AppServerError("app-server 客户端实例不能重复启动")
        self._creation = asyncio.create_task(self._launch())
        try:
            await asyncio.shield(self._creation)
        except asyncio.CancelledError:
            await _finish_owned(self._creation)
            if not self._creation.cancelled():
                self._creation.exception()
            await self.close()
            raise
        except Exception:
            await self.close()
            raise AppServerError("无法启动 app-server 控制进程") from None
        if self._closing is not None:
            raise AppServerError("app-server 启动期间连接已关闭")

    async def _launch(self) -> None:
        """完成进程所有权交接后立即读流，避免管道堵住创建后的控制进程。"""
        self._process = await asyncio.create_subprocess_exec(
            *self._command,
            cwd=self._cwd,
            env=self._env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            limit=_MAX_FRAME_BYTES,
        )
        self._readers = (
            asyncio.create_task(self._read_stdout()),
            asyncio.create_task(self._read_stderr()),
            asyncio.create_task(self._watch_exit()),
        )
        self._logger.info("app-server 控制进程已启动，pid=%s", self._process.pid)

    def _fail(self, reason: str) -> None:
        """使连接失效并失败所有待定回执，不复制原生业务状态。

        :param reason: 不含载荷或凭证的本地失败原因。
        """
        if self._failure is None:
            self._failure = reason
        self._disconnected.set()
        for future in self._pending.values():
            if not future.done():
                future.set_exception(AppServerRequestOutcomeUnknown(self._failure))

    def _connected_process(self) -> asyncio.subprocess.Process:
        """取得仍可写入的已启动进程，不把已关闭连接解释为未执行。

        :return: 当前已持有的控制进程。
        :raises AppServerError: 当前没有可用连接。
        """
        if self._failure is not None:
            raise AppServerError(self._failure)
        if self._closing is not None or self._process is None:
            raise AppServerError("app-server 连接尚未启动或已关闭")
        if self._process.returncode is not None:
            self._fail("app-server 控制进程已经退出")
            raise AppServerError(self._failure)
        return self._process

    async def _write(self, frame: bytes) -> None:
        """串行写入完整帧，不在超时或断连后重发。

        :param frame: 已验证的完整 JSONL 字节。
        :raises AppServerError: 无可用连接。
        :raises AppServerRequestOutcomeUnknown: 写入过程中连接失效。
        """
        async with self._write_lock:
            process = self._connected_process()
            assert process.stdin is not None
            try:
                process.stdin.write(frame)
                await process.stdin.drain()
            except (ConnectionError, OSError):
                self._fail("app-server 写入失败；请求受理情况未知")
                raise AppServerRequestOutcomeUnknown(self._failure) from None

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """发送一次原生 RPC 并返回对象回执，不自动重试或解释建模结果。

        取消调用仅取消本地等待，不发送 turn/interrupt；已经写出的请求仍
        可能执行，调用方须沿已知原生身份查询或中断。

        :param method: 原生 RPC 方法名。
        :param params: 原生开放 JSON 参数，不记录正文。
        :return: 原生 result 对象。
        :raises AppServerRequestRejected: 收到服务端明确错误码。
        :raises AppServerRequestOutcomeUnknown: 超时、断连或协议损坏导致无确定回执。
        :raises AppServerError: 写入前本地输入或连接不可用。
        :raises asyncio.CancelledError: 本地等待取消，不代表原生请求已取消。
        """
        self._connected_process()
        request_id = self._next_id
        self._next_id += 1
        frame = _encode({"id": request_id, "method": method, "params": params})
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            async with asyncio.timeout(self._request_timeout):
                await self._write(frame)
                return await asyncio.shield(future)
        except TimeoutError:
            raise AppServerRequestOutcomeUnknown("app-server 请求回执超时；受理情况未知") from None
        finally:
            self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        """写入一次原生通知，返回不表示服务端已完成业务处理。

        :param method: 原生通知方法名。
        :param params: 原生通知参数。
        :raises AppServerError: 本地输入或连接不可用。
        :raises AppServerRequestOutcomeUnknown: 写入失败或超时。
        :raises asyncio.CancelledError: 取消本地写入等待，受理情况仍可能未知。
        """
        frame = _encode({"method": method, "params": params})
        try:
            async with asyncio.timeout(self._request_timeout):
                await self._write(frame)
        except TimeoutError:
            raise AppServerRequestOutcomeUnknown("app-server 通知写入超时；受理情况未知") from None

    async def _read_stdout(self) -> None:
        """完整读取独立协议流，坏帧或 EOF 立即失败待定请求。"""
        assert self._process is not None and self._process.stdout is not None
        try:
            while True:
                frame = await self._process.stdout.readuntil(b"\n")
                if len(frame) > _MAX_FRAME_BYTES:
                    raise ValueError("单帧超过上限")
                message = json.loads(frame.decode("utf-8"), parse_constant=_invalid_constant)
                if not isinstance(message, dict):
                    raise ValueError("消息不是对象")
                await self._receive(message)
        except asyncio.CancelledError:
            raise
        except asyncio.IncompleteReadError as error:
            if self._closing is None:
                self._fail("app-server 协议帧中途结束" if error.partial else "app-server 协议流已关闭")
        except asyncio.LimitOverrunError:
            self._fail("app-server 响应超过 16 MiB 单帧上限；未截断解析")
        except Exception:
            self._fail("app-server 协议或通知消费失败；未取得确定回执")

    async def _receive(self, message: dict[str, Any]) -> None:
        """按原生消息类别交付通知、响应回执或拒绝未知服务端请求。

        :param message: 已完整解码的协议对象。
        :raises ValueError: 消息不符合所用 JSON-RPC 外壳。
        :raises Exception: 写入拒绝回执或通知消费者失败。
        """
        if "method" in message:
            if not isinstance(message["method"], str) or not isinstance(message.get("params", {}), dict):
                raise ValueError("方法或参数类型错误")
            if "result" in message or "error" in message:
                raise ValueError("请求与响应字段混用")
            if "id" in message:
                if type(message["id"]) not in (int, str):
                    raise ValueError("服务端请求身份类型错误")
                async with asyncio.timeout(self._request_timeout):
                    await self._write(_encode({
                        "id": message["id"],
                        "error": {"code": -32601, "message": "Unsupported client request"},
                    }))
                self._logger.warning("已拒绝不支持的 app-server 服务端请求，未批准工具或权限")
            else:
                self._on_notification(message)
            return
        if type(message.get("id")) is not int:
            raise ValueError("响应身份类型错误")
        if ("result" in message) == ("error" in message):
            raise ValueError("响应缺少唯一结果")
        if "error" in message:
            error = message["error"]
            if not isinstance(error, dict) or type(error.get("code")) is not int or not isinstance(error.get("message"), str):
                raise ValueError("错误回执类型错误")
        elif not isinstance(message["result"], dict):
            raise ValueError("当前使用的 RPC 需要对象结果")
        future = self._pending.get(message["id"])
        if future is None or future.done():
            return  # 已超时或取消的迟到回执不触发重发，也不积累历史。
        if "error" in message:
            future.set_exception(AppServerRequestRejected(
                message["error"]["code"],
                self._diagnostic(message["error"]["message"], 2000),
            ))
        else:
            future.set_result(message["result"])

    async def _read_stderr(self) -> None:
        """排空独立诊断流，跨块替换已知凭证并保留有限诊断前缀。"""
        assert self._process is not None and self._process.stderr is not None
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        total = 0
        remaining = _STDERR_LOG_BYTES
        buffer = ""
        truncated = False
        try:
            while True:
                data = await self._process.stderr.read(2048)
                total += len(data)
                buffer += decoder.decode(data, final=not data)
                cutoff = len(buffer) if not data else max(0, len(buffer) - self._secret_tail_length)
                if self._secret_pattern is not None:
                    for match in self._secret_pattern.finditer(buffer):
                        if match.start() < cutoff < match.end():
                            cutoff = match.start()
                part, buffer = buffer[:cutoff], buffer[cutoff:]
                if part and remaining:
                    safe = self._diagnostic(part, remaining)
                    for offset in range(0, len(safe), 500):
                        self._logger.debug("app-server stderr：%s", safe[offset:offset + 500])
                    remaining -= len(safe.encode("utf-8"))
                if part and not remaining and not truncated:
                    truncated = True
                    self._logger.warning("app-server stderr 已达 64 KiB 诊断保留上限，继续排空")
                if not data:
                    break
            self._logger.debug("app-server 标准错误流已排空，共 %s 字节", total)
        except asyncio.CancelledError:
            raise
        except Exception:
            self._fail("app-server 诊断读取或日志写入失败")

    async def _watch_exit(self) -> None:
        """观察直接进程退出，不因后代仍持有协议管道而无限等待 EOF。"""
        assert self._process is not None
        while self._process.returncode is None:
            await asyncio.sleep(0.05)
        if self._closing is None:
            self._fail(f"app-server 控制进程已退出，退出码：{self._process.returncode}")

    async def wait_closed(self) -> None:
        """让等待原生轮次通知的消费者同时观察连接丢失。

        运行中失效会立即报告，控制进程仍由 close 收尾；正常 close 完成
        后返回。此方法不证明原生轮次或工具后代已停止。

        :raises AppServerError: 运行中连接或通知消费者失效。
        """
        await self._disconnected.wait()
        if self._failure is not None:
            raise AppServerError(self._failure)

    async def _wait_exit(self) -> bool:
        """在一个停止宽限内观察自有控制进程是否退出。

        :return: 直接进程是否已退出，不代表其后代停止。
        """
        assert self._process is not None
        deadline = asyncio.get_running_loop().time() + _STOP_GRACE_SECONDS
        while self._process.returncode is None:
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(0.02)
        return True

    async def _shutdown(self) -> None:
        """关闭 stdin 后有限等待、TERM／KILL 自有控制进程并回收读流。

        :raises AppServerError: 直接进程或管道关闭无法确认。
        """
        try:
            if self._creation is not None:
                await _finish_owned(self._creation)
                if not self._creation.cancelled():
                    self._creation.exception()
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(AppServerRequestOutcomeUnknown("app-server 连接关闭，待定请求受理情况未知"))
            if self._process is not None:
                if self._process.stdin is not None:
                    self._process.stdin.close()
                for stop in (None, self._process.terminate, self._process.kill):
                    if stop is not None and self._process.returncode is None:
                        try:
                            stop()
                        except ProcessLookupError:
                            pass
                    if await self._wait_exit():
                        break
                else:
                    raise AppServerError("app-server 自有控制进程停止无法确认")
                async with asyncio.timeout(_STOP_GRACE_SECONDS):
                    await self._process.wait()
                if self._readers:
                    _, pending = await asyncio.wait(self._readers, timeout=_STOP_GRACE_SECONDS)
                    if pending:
                        self._logger.warning("app-server 控制进程已退出，但读流未自然结束；仅取消本地读取，不推定后代已停止")
                self._logger.info("app-server 控制进程已退出，退出码=%s；不据此推定工具后代停止", self._process.returncode)
        except Exception:
            reason = "app-server 控制进程或读流收尾无法确认"
            self._fail(reason)
            raise AppServerError(reason) from None
        finally:
            for reader in self._readers:
                reader.cancel()
            await asyncio.gather(*self._readers, return_exceptions=True)
            self._disconnected.set()

    async def close(self) -> None:
        """有界关闭本实例控制进程，不发送隐含业务取消或删除工作文件。

        创建期需先收取进程所有权；操作系统阻塞或宿主强退不在保证内。

        :raises AppServerError: 控制进程关闭未确认。
        :raises asyncio.CancelledError: 关闭期间收到取消，完成收尾后传播。
        """
        if self._closing is None:
            self._closing = asyncio.create_task(self._shutdown())
        cancelled = await _finish_owned(self._closing)
        self._closing.result()
        if cancelled:
            raise asyncio.CancelledError
