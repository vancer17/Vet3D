# 文件信息：原生会话与本地工作文件的必要关联。
# 用途：提供已有会话目录、独占锁和 thread 身份的唯一读写实现。
# 边界：保持 R02 关联格式，不定义业务任务身份、权限或会话历史副本。

"""维护原生会话与本机文件的实际关联，不保证执行环境恢复。"""

from collections.abc import Iterator
from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import sys


def _outside_git(path: Path) -> Path:
    """将实验路径规范化并排除 Git 工作树，避免污染源码与归档。

    :param path: 操作者指定的实验位置。
    :return: 规范化的绝对路径；这不构成文件系统隔离。
    :raises ValueError: 路径位于 Git 工作树内。
    """
    resolved = path.expanduser().resolve()
    if any((parent / ".git").exists() for parent in (resolved, *resolved.parents)):
        raise ValueError("实验会话必须位于 Git 工作树之外")
    return resolved


@contextmanager
def session_directory(path: Path, *, create: bool) -> Iterator[Path]:
    """独占使用本实验关联，防止两个本入口并发向同一会话提交。

    :param path: 明确指定的仓库外会话目录，包含工作文件与原生状态。
    :param create: 是否创建新目录；已有目录绝不当作新任务重试。
    :yield: 已校验且持有本机锁的会话目录。
    :raises ValueError: 目录缺失、关联位置改变或已有其他本入口使用。
    """
    directory = _outside_git(path)
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        (directory / "work").mkdir(mode=0o700)
        (directory / "native").mkdir(mode=0o700)
    elif not directory.is_dir():
        raise ValueError("会话目录不存在；不自动重建任务环境")
    with (directory / ".host.lock").open("a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("已有本地宿主使用该会话；不并发提交") from error
        try:
            yield directory
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def read_association(directory: Path) -> dict[str, str]:
    """读取唯一必要关联，拒绝丢失或被移动后未经核实的环境。

    :param directory: 本入口持有的会话目录。
    :return: 原生 threadId 与其工作目录、原生状态目录。
    :raises ValueError: 关联无效或其路径不再对应实际实验目录。
    """
    path = directory / "session.json"
    if path.stat().st_size > 8192:
        raise ValueError("会话关联大小异常")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or set(value) != {"thread_id", "working_directory", "codex_home"}:
        raise ValueError("会话关联字段不正确")
    if any(not isinstance(item, str) or not item for item in value.values()):
        raise ValueError("会话关联值不正确")
    for key, child in (("working_directory", "work"), ("codex_home", "native")):
        if value[key] != str(directory / child) or not (directory / child).is_dir():
            raise ValueError("任务文件或原生环境丢失、位置改变；不能仅凭 threadId 宣称恢复")
    return value


def _save_association(directory: Path, thread_id: str) -> None:
    """保存已收到的原生身份，失败时仍向操作者保留该身份。

    :param directory: 新建的实验目录。
    :param thread_id: thread/start 的真实回执，不是业务任务 ID。
    :raises OSError: 关联不能持久化；调用者不得重发 thread/start 补偿。
    """
    value = {
        "thread_id": thread_id,
        "working_directory": str(directory / "work"),
        "codex_home": str(directory / "native"),
    }
    print(f"原生 threadId={thread_id}；会话目录={directory}", file=sys.stderr)
    temporary = directory / "session.json.tmp"
    with temporary.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    temporary.replace(directory / "session.json")
