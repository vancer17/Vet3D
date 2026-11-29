# 文件信息：本地检查的集中日志装配。
# 用途：向操作者显示关键事件，并保留有界、轮转的本次诊断。
# 边界：单次检查独占自身日志，不接管原生 Agent 输出或扫描秘密。
"""为一次本地检查创建和关闭日志输出。"""

from collections.abc import Iterator
from contextlib import contextmanager
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys


class _BoundedFormatter(logging.Formatter):
    """限制最终日志条目字节数，包括异常堆栈。"""

    def format(self, record: logging.LogRecord) -> str:
        """格式化并限制单条诊断，防止异常或进程输出放大日志。

        :param record: 本次检查产生的日志事件。
        :return: 最多约四 KiB 的 UTF-8 文本。
        """
        content = super().format(record).encode("utf-8")
        if len(content) > 4096:
            return content[:4000].decode("utf-8", errors="ignore") + " …[本条截断]"
        return content.decode("utf-8")


class _VisibleFileHandler(RotatingFileHandler):
    """使日志写入故障传播到检查边界，避免静默丢失诊断。"""

    def handleError(self, record: logging.LogRecord) -> None:
        """将文件输出失败交回检查入口处理。

        :param record: 未能写出的事件，不转储其正文。
        :raises OSError: 文件写入或轮转失败。
        """
        raise OSError("本次检查日志写入或轮转失败") from sys.exception()


@contextmanager
def diagnostic_log(directory: Path, *, max_bytes: int, backups: int) -> Iterator[logging.Logger]:
    """为单次检查配置独占文件和标准错误输出，并在结束时关闭。

    :param directory: 本次检查的新建目录。
    :param max_bytes: 单个日志文件的轮转上限。
    :param backups: 保留的历史日志文件数，必须至少为一。
    :yield: 显式传给本地检查的 Logger。
    """
    logger = logging.Logger("vet3d.check", level=logging.DEBUG)
    logger.propagate = False
    formatter = _BoundedFormatter("%(asctime)s %(levelname)s %(message)s")
    file_handler = _VisibleFileHandler(
        directory / "check.log", maxBytes=max_bytes, backupCount=backups,
        encoding="utf-8", errors="replace",
    )
    console = logging.StreamHandler(sys.stderr)
    console.setLevel(logging.INFO)
    for handler in (file_handler, console):
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    try:
        yield logger
    finally:
        for handler in (file_handler, console):
            logger.removeHandler(handler)
            handler.close()
