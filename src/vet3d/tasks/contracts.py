# 文件信息：R03 任务输入与候选文件事实的权威类型。
# 用途：表达本次要求、来源、图片引用与明确交付引用。
# 边界：不定义任务身份、运行状态、建模步骤或业务验收结论。
"""保留用户输入语义，并校验文件引用的结构。"""

from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath


def validate_references(references: tuple[str, ...]) -> None:
    """校验工作目录下的相对文件引用，不访问文件系统。

    使用正斜线分隔路径，允许普通文件名与子目录；规范化后相同的
    引用不能重复。本函数不承诺目标存在、可读或属于本轮输出。

    :param references: 用户明确给出的交付或查询引用。
    :raises TypeError: 引用集合或元素类型不正确。
    :raises ValueError: 引用为空、越界、具有目录写法或重复。
    """
    if not isinstance(references, tuple):
        raise TypeError("文件引用必须使用元组")
    seen: set[str] = set()
    for reference in references:
        if not isinstance(reference, str):
            raise TypeError("文件引用必须是字符串")
        path = PurePosixPath(reference)
        if (
            not reference.strip()
            or "\\" in reference
            or any(ord(character) < 32 or ord(character) == 127 for character in reference)
            or path.is_absolute()
            or PureWindowsPath(reference).drive
            or ".." in path.parts
            or not path.parts
            or reference.endswith(("/", "/."))
        ):
            raise ValueError("文件引用必须是工作目录内使用正斜线的相对文件路径")
        normalized = path.as_posix()
        if normalized in seen:
            raise ValueError("文件引用不能重复")
        seen.add(normalized)


@dataclass(frozen=True)
class TaskInput:
    """表达一次目标输入，不携带运行时身份或复制运行状态。

    :param instructions: 本次明确要求，保留原文。
    :param images: 明确提供的图片路径，可读性由提交边界检查。
    :param deliverables: 相对于任务工作目录的明确交付引用。
    :param source: 该次要求或评估事实的来源说明。
    """

    instructions: str
    images: tuple[Path, ...] = ()
    deliverables: tuple[str, ...] = ()
    source: str = "用户要求"

    def __post_init__(self) -> None:
        """在构造时验证纯输入规则，不读取图片或任务目录。

        :raises TypeError: 字段类型不符合不可变输入契约。
        :raises ValueError: 目标、来源或交付引用无效。
        """
        if not isinstance(self.instructions, str) or not isinstance(self.source, str):
            raise TypeError("目标和来源必须是字符串")
        if not self.instructions.strip() or not self.source.strip():
            raise ValueError("目标和来源不能为空")
        if not isinstance(self.images, tuple) or any(not isinstance(path, Path) for path in self.images):
            raise TypeError("图片引用必须是 Path 元组")
        validate_references(self.deliverables)


@dataclass(frozen=True)
class CandidateFile:
    """表达一次明确文件引用的观察事实，不表示正式接收或质量通过。

    :param reference: 调用方明确指定的相对文件引用。
    :param exists: 定位时的存在事实；无法确定或越界未查询时为 None。
    :param readable: 本次已成功打开普通文件并读取至多一个字节。
    :param size_bytes: 本次观察到的普通文件大小；未取得时为 None。
    :param error: 有限的定位或读取失败说明；成功时为 None。
    """

    reference: str
    exists: bool | None
    readable: bool
    size_bytes: int | None
    error: str | None


def render_input(task: TaskInput) -> str:
    """将明确要求格式化为原生输入文本，不增加建模修法。

    :param task: 已通过结构校验的本次输入。
    :return: 包含要求、来源与明确交付引用的文本。
    """
    deliverables = "\n".join(f"- {reference}" for reference in task.deliverables)
    return (
        f"本次要求：\n{task.instructions}\n\n"
        f"要求来源：\n{task.source}\n\n"
        f"明确交付要求：\n{deliverables or '本次未指定交付文件。'}"
    )
