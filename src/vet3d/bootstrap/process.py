# 文件信息：R01 有限本地机械探测的进程执行入口。
# 用途：排空有界输出，并在完成、失败或取消后收尾本次 Linux 进程组。
# 边界：不管理原生 Agent 或远端作业，不保证脱离进程组或宿主强退后的停止。

"""执行一次 Python／Blender 机械检查，不提供通用任务运行时。"""

import asyncio
import codecs
import logging
import math
import os
from pathlib import Path
import signal
import sys


_OUTPUT_LIMIT = 64 * 1024
_READ_SIZE = 4096
_STOP_GRACE_SECONDS = 1.0
_POLL_SECONDS = 0.02


class ProbeError(RuntimeError):
    """表示机械探测失败或本次进程组的收尾无法确认。"""


def _group_is_running(group_id: int) -> bool:
    """从 Linux 进程事实判断本次组是否仍有执行中的成员。

    :param group_id: 创建进程时取得的进程组标识。
    :return: 是否存在非僵尸且未死亡的同组进程。
    :raises ProbeError: 无法读取必要的进程事实。
    """
    try:
        for entry in Path("/proc").iterdir():
            if not entry.name.isdecimal():
                continue
            try:
                fields = (entry / "stat").read_text(
                    encoding="utf-8", errors="replace"
                ).rsplit(")", 1)[1].split()
            except (FileNotFoundError, ProcessLookupError):
                continue
            if int(fields[2]) == group_id and fields[0] not in {"Z", "X", "x"}:
                return True
    except (OSError, ValueError, IndexError) as error:
        raise ProbeError("无法确认机械探测进程组是否停止") from error
    return False


def _signal_group(group_id: int, requested_signal: signal.Signals) -> None:
    """向本次创建的进程组发送停止信号，不按名称搜索其他进程。

    :param group_id: 本次创建的进程组标识。
    :param requested_signal: TERM 或 KILL 信号。
    :raises ProbeError: 组仍存在但信号无法发送。
    """
    try:
        os.killpg(group_id, requested_signal)
    except ProcessLookupError:
        return
    except OSError as error:
        raise ProbeError("无法停止机械探测进程组") from error


async def _stop_group(group_id: int) -> None:
    """先 TERM 后 KILL，并核对同组成员已停止计算。

    :param group_id: 本次创建的进程组标识。
    :raises ProbeError: 信号失败或宽限后仍存在运行成员。
    """
    for requested_signal in (signal.SIGTERM, signal.SIGKILL):
        if not await asyncio.to_thread(_group_is_running, group_id):
            return
        _signal_group(group_id, requested_signal)
        deadline = asyncio.get_running_loop().time() + _STOP_GRACE_SECONDS
        while await asyncio.to_thread(_group_is_running, group_id):
            if asyncio.get_running_loop().time() >= deadline:
                break
            await asyncio.sleep(_POLL_SECONDS)
    if await asyncio.to_thread(_group_is_running, group_id):
        raise ProbeError("机械探测进程组在强停后仍未确认停止")


async def _drain_output(reader: asyncio.StreamReader, logger: logging.Logger) -> None:
    """固定块排空合流输出，仅将有限前缀交给集中日志。

    :param reader: 本次进程的 stdout／stderr 合流管道。
    :param logger: 由装配负责初始化和轮转的日志对象。
    :raises Exception: 日志写入失败，交由执行入口收尾进程组。
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    remaining = _OUTPUT_LIMIT
    truncated = False
    while data := await reader.read(_READ_SIZE):
        retained = data[:remaining]
        remaining -= len(retained)
        text = decoder.decode(retained)
        if text:
            logger.debug("机械探测输出：%s", text)
        if len(retained) < len(data) and not truncated:
            truncated = True
            logger.warning("机械探测输出已截断；继续排空剩余内容")
    tail = decoder.decode(b"", final=True)
    if tail:
        logger.debug("机械探测输出：%s", tail)


async def _wait_for_exit(
    process: asyncio.subprocess.Process, output: asyncio.Task[None]
) -> None:
    """观察直接进程退出，不让后代持有的管道阻止组收尾。

    :param process: 本次创建的直接进程。
    :param output: 同时排空管道的任务。
    :raises Exception: 输出读取或日志写入失败。
    """
    while process.returncode is None:
        if output.done():
            output.result()
        await asyncio.sleep(_POLL_SECONDS)


async def _complete_owned[T](task: asyncio.Task[T]) -> bool:
    """等待已拥有的创建或清理任务，不让重复取消遗失其所有权。

    :param task: 必须取得结果的有限创建或清理任务。
    :return: 等待期间是否收到调用方取消；调用方随后读取任务结果。
    """
    interrupted = False
    while not task.done():
        try:
            await asyncio.wait((task,))
        except asyncio.CancelledError:
            interrupted = True
    return interrupted


async def _finish_process(
    process: asyncio.subprocess.Process, output: asyncio.Task[None]
) -> None:
    """收尾进程组、回收直接进程并完成有限管道排空。

    :param process: 本次创建的直接进程。
    :param output: 输出排空任务。
    :raises ProbeError: 组停止、进程回收或输出收尾无法完成。
    """
    try:
        await _stop_group(process.pid)
    finally:
        try:
            async with asyncio.timeout(2 * _STOP_GRACE_SECONDS):
                await process.wait()
                await output
        except TimeoutError as error:
            output.cancel()
            await asyncio.gather(output, return_exceptions=True)
            raise ProbeError("机械探测退出或管道收尾无法确认") from error


async def run_probe_process(
    arguments: tuple[str, ...],
    *,
    directory: Path,
    timeout_seconds: float,
    logger: logging.Logger,
) -> None:
    """执行一次受限用途的机械探测，并收尾本次同进程组后代。

    超时包含可异步观察的创建与执行时间；操作系统阻塞和宿主强退不在
    此保证内。停止宽限独立于执行期限，不接管主动脱离本组的进程。

    :param arguments: 装配提供的 Python 或 Blender 检查程序及参数。
    :param directory: 本次检查的工作目录。
    :param timeout_seconds: 本次检查的有限执行期限。
    :param logger: 已由装配初始化的有界日志对象。
    :raises ProbeError: 创建、输出、非零退出或收尾失败。
    :raises TimeoutError: 执行期限耗尽且已完成收尾。
    :raises asyncio.CancelledError: 调用方取消且收尾已执行。
    """
    if sys.platform != "linux":
        raise ProbeError("本机械探测进程入口只支持 Linux")
    if not arguments or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ProbeError("机械探测需要非空命令和正的有限期限")
    process: asyncio.subprocess.Process | None = None
    output: asyncio.Task[None] | None = None
    failure: BaseException | None = None
    creation = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *arguments,
            cwd=directory,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
            limit=_READ_SIZE,
        )
    )
    try:
        async with asyncio.timeout(timeout_seconds):
            process = await asyncio.shield(creation)
            assert process.stdout is not None
            output = asyncio.create_task(_drain_output(process.stdout, logger))
            await _wait_for_exit(process, output)
    except BaseException as error:
        failure = error
    if process is None:
        try:
            await _complete_owned(creation)
            process = creation.result()
        except Exception as error:
            if isinstance(failure, asyncio.CancelledError):
                raise failure from error
            raise ProbeError("无法创建机械探测进程") from error
    if output is None:
        assert process.stdout is not None
        output = asyncio.create_task(_drain_output(process.stdout, logger))
    finishing = asyncio.create_task(_finish_process(process, output))
    interrupted = await _complete_owned(finishing)
    try:
        finishing.result()
    except Exception as error:
        if isinstance(failure, asyncio.CancelledError) or interrupted:
            raise ProbeError("机械探测已收到取消，但停止情况无法确认") from error
        raise ProbeError("机械探测收尾或输出失败") from error
    if interrupted and failure is None:
        raise asyncio.CancelledError
    if failure is not None:
        if isinstance(failure, TimeoutError):
            raise TimeoutError(f"机械探测超过 {timeout_seconds:g} 秒，已完成本次进程组收尾") from failure
        if isinstance(failure, asyncio.CancelledError):
            raise failure
        if not isinstance(failure, Exception):
            raise failure
        raise ProbeError("机械探测执行或输出失败") from failure
    if process.returncode != 0:
        raise ProbeError(f"机械探测返回非零退出码：{process.returncode}")
