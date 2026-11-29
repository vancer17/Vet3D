# 文件信息：R03 明确文件引用的局部观察。
# 用途：提交前验证图片可读性，并逐项观察工作目录内候选文件。
# 边界：不扫描目录、不解析资产、不推导本轮归属、质量或访问授权。
"""通过当前本机文件事实支持输入与交付查询，不复制任务状态。"""

import errno
import os
from pathlib import Path
import stat

from .contracts import CandidateFile, validate_references


def _error_text(error: OSError) -> str:
    """给出有界错误类别，不输出异常携带的外部路径或原文。

    :param error: 当前文件操作捕获的系统错误。
    :return: 不超过 160 字符的错误原因。
    """
    return f"{type(error).__name__}（errno={error.errno}）"[:160]


def validate_image_files(images: tuple[Path, ...]) -> None:
    """验证显式图片输入是当前可读的普通文件，不解码图片内容。

    :param images: 调用方已授权提供的图片路径。
    :raises TypeError: 输入不是 Path 元组。
    :raises ValueError: 图片文件缺失、不是普通文件或不能读取。
    """
    if not isinstance(images, tuple) or any(not isinstance(path, Path) for path in images):
        raise TypeError("图片引用必须是 Path 元组")
    for index, path in enumerate(images, 1):
        try:
            resolved = path.expanduser().resolve(strict=True)
            if not stat.S_ISREG(resolved.stat().st_mode):
                raise ValueError(f"第 {index} 个图片输入不是普通文件")
            descriptor = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                    raise ValueError(f"第 {index} 个图片输入不是普通文件")
                os.read(descriptor, 1)
            finally:
                os.close(descriptor)
        except OSError as error:
            raise ValueError(f"第 {index} 个图片输入不可读：{_error_text(error)}") from None


def _read_relative(root: Path, relative: Path, reference: str) -> CandidateFile:
    """按目录描述符读取已解析的内部路径，不跟随随后置换的符号链接。

    :param root: 已规范化的工作根目录。
    :param relative: 已确认位于根目录内的解析后相对路径。
    :param reference: 用户原始引用，随事实返回。
    :return: 单个候选当前的存在、读取和大小事实。
    """
    directory_descriptor: int | None = None
    file_descriptor: int | None = None
    metadata: os.stat_result | None = None
    try:
        directory_descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        if not relative.parts:
            return CandidateFile(reference, True, False, None, "候选是目录，不是普通文件")
        for part in relative.parts[:-1]:
            following = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_descriptor)
            os.close(directory_descriptor)
            directory_descriptor = following
        name = relative.parts[-1]
        metadata = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
        if stat.S_ISLNK(metadata.st_mode):
            return CandidateFile(reference, None, False, None, "候选在观察时变为符号链接，未查询目标")
        if not stat.S_ISREG(metadata.st_mode):
            return CandidateFile(reference, True, False, None, "候选不是普通文件")
        file_descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_descriptor)
        metadata = os.fstat(file_descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            return CandidateFile(reference, True, False, None, "候选在观察时变为非普通文件")
        os.read(file_descriptor, 1)
        return CandidateFile(reference, True, True, metadata.st_size, None)
    except FileNotFoundError as error:
        return CandidateFile(reference, False, False, None, f"候选不存在：{_error_text(error)}")
    except OSError as error:
        if error.errno == errno.ELOOP:
            return CandidateFile(reference, None, False, None, "候选在观察时涉及符号链接，未读取目标")
        exists = True if metadata is not None and stat.S_ISREG(metadata.st_mode) else None
        size = metadata.st_size if exists else None
        return CandidateFile(reference, exists, False, size, f"候选不可读：{_error_text(error)}")
    finally:
        if file_descriptor is not None:
            os.close(file_descriptor)
        if directory_descriptor is not None:
            os.close(directory_descriptor)


def inspect_candidates(work_dir: Path, references: tuple[str, ...]) -> tuple[CandidateFile, ...]:
    """逐项观察明确候选，允许内部符号链接并拒绝工作目录外目标。

    检查只记录当前定位与读取事实；文件可在前后继续变化，结果不是
    内容快照，也不证明文件属于本轮、业务验收通过或生产隔离成立。

    :param work_dir: 当前任务工作目录。
    :param references: 明确指定的相对文件引用，不隐式扫描其他文件。
    :return: 与输入顺序对应的文件观察结果，失败保留在各项中。
    :raises TypeError: 引用结构不符合约定。
    :raises ValueError: 引用不是允许的相对文件路径或存在重复。
    """
    validate_references(references)
    if not references:
        return ()
    try:
        root = work_dir.expanduser().resolve(strict=True)
        if not stat.S_ISDIR(root.stat().st_mode):
            return tuple(CandidateFile(reference, None, False, None, "工作位置不是目录，未查询候选") for reference in references)
    except OSError as error:
        return tuple(CandidateFile(reference, None, False, None, f"工作目录不可定位：{_error_text(error)}") for reference in references)
    results: list[CandidateFile] = []
    for reference in references:
        try:
            resolved = (root / reference).resolve(strict=False)
        except OSError as error:
            results.append(CandidateFile(reference, None, False, None, f"候选不可定位：{_error_text(error)}"))
            continue
        if not resolved.is_relative_to(root):
            results.append(CandidateFile(reference, None, False, None, "候选引用越出工作目录，未读取目标"))
            continue
        results.append(_read_relative(root, resolved.relative_to(root), reference))
    return tuple(results)
