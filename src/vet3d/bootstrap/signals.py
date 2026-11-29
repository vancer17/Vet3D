# 文件信息：本地原生入口的信号装配。
# 用途：将 CLI 停止信号交给当前协程，复用原生连接所有者的收尾。
# 边界：仅供拥有本进程信号的入口使用，不创建按业务 ID 的取消服务。
"""集中处理 R02／R03 本地命令的终端停止信号。"""

import asyncio
from collections.abc import Coroutine
import signal
from typing import Any


async def run_with_signals[T](operation: Coroutine[Any, Any, T]) -> T:
    """在当前 CLI 协程上转交 SIGINT／SIGTERM，不接管工具进程。

    :param operation: 具有自身取消和收尾职责的已装配操作。
    :return: 操作的实际结果；失败及取消保持原语义。
    """
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()

    def cancel() -> None:
        """请求取消当前操作，由实际连接所有者负责停止确认。"""
        if task is not None:
            task.cancel()

    installed: list[signal.Signals] = []
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, cancel)
            installed.append(sig)
        return await operation
    finally:
        for sig in installed:
            loop.remove_signal_handler(sig)
        operation.close()
