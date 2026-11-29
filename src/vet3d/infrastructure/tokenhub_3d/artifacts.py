# 文件信息：TokenHub 3D 候选 GLB 的独立 HTTPS 取件。
# 用途：在有限期限与字节上限内下载，验证 GLB 头后独占写入指定路径。
# 边界：不携带 API 鉴权、不读取环境代理、不接受 ZIP，不判断动物质量或登记正式资产。
# 来源：局部沿用 Hi3D 1.2.11 公共 hi3d_artifacts.py 的临时下载、GLB 头检查与独占发布原理；
# 原件位于 vendor/hi3d/1.2.11/raw/resources/runtime/prebuilt-skills/.dependency-hi3d-api-source/scripts/hi3d_artifacts.py。
"""只返回完整落盘的候选文件，不引入任务账本、指纹或产物清单。"""

from contextlib import closing
import http.client
import logging
import math
import os
from pathlib import Path
import socket
import struct
import tempfile
import time
from typing import BinaryIO
from urllib.parse import SplitResult, urljoin, urlsplit, urlunsplit


_CHUNK_BYTES = 64 * 1024
_MAX_REDIRECTS = 5


class _DownloadFailure(RuntimeError):
    """携带本模块生成的固定诊断，不包含响应正文或签名 URL。"""


def _https_url(url: str) -> SplitResult:
    """检查独立下载地址，拒绝明文协议、用户信息和不可用主机。

    :param url: 服务提供的结果地址或解析后的重定向地址。
    :return: 已校验的地址组件，查询参数仅用于实际请求。
    :raises ValueError: 地址不符合允许的 HTTPS 下载形式，错误不含原地址。
    """
    try:
        if not isinstance(url, str) or not url or any(character.isspace() or ord(character) < 32 or ord(character) == 127 for character in url):
            raise ValueError
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise ValueError
        if parsed.port is not None and parsed.port <= 0:
            raise ValueError
        return parsed
    except (ValueError, UnicodeError):
        raise ValueError("GLB 下载只接受不含用户信息的有效 HTTPS 地址") from None


def _remaining(deadline: float) -> float:
    """计算同一次取件的剩余期限，跳转和读取不重置预算。

    :param deadline: 单调时钟表示的整体截止点。
    :return: 当前正的剩余秒数。
    :raises _DownloadFailure: 已到达本次取件期限。
    """
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _DownloadFailure("GLB 下载超过本次总期限")
    return remaining


def _content_length(response: http.client.HTTPResponse, max_bytes: int) -> int | None:
    """校验服务声明的体积，不将声明替代实际字节计数。

    :param response: 已收到响应头的下载响应。
    :param max_bytes: 本次最大下载字节数。
    :return: 有效的声明长度；未声明时返回 None。
    :raises _DownloadFailure: 长度畸形、为空或超过上限。
    """
    value = response.getheader("Content-Length")
    if value is None:
        return None
    value = value.strip()
    if not value or len(value) > 20 or not value.isascii() or not value.isdecimal():
        raise _DownloadFailure("GLB 下载响应的 Content-Length 无效")
    length = int(value)
    if length == 0:
        raise _DownloadFailure("GLB 下载响应为空")
    if length > max_bytes:
        raise _DownloadFailure("GLB 下载声明长度超过字节上限")
    return length


def _copy_response(
    response: http.client.HTTPResponse,
    network_socket: socket.socket,
    output: BinaryIO,
    *,
    deadline: float,
    max_bytes: int,
) -> int:
    """有限地读取响应并核对实际体积，不发布尚未读完的临时文件。

    :param response: 当前成功下载响应。
    :param network_socket: 本次 HTTPS 连接持有的套接字。
    :param output: 尚未正式落盘的临时文件流。
    :param deadline: 同一次下载的截止点。
    :param max_bytes: 最大实际下载体积。
    :return: 完整读到的字节数。
    :raises _DownloadFailure: 空响应、长度不符、超限或总期限耗尽。
    """
    declared = _content_length(response, max_bytes)
    total = 0
    while True:
        network_socket.settimeout(_remaining(deadline))
        block = response.read1(min(_CHUNK_BYTES, max_bytes - total + 1))
        _remaining(deadline)
        if not block:
            break
        total += len(block)
        if total > max_bytes:
            raise _DownloadFailure("GLB 下载实际长度超过字节上限")
        if declared is not None and total > declared:
            raise _DownloadFailure("GLB 下载实际长度超过 Content-Length")
        output.write(block)
    if total == 0:
        raise _DownloadFailure("GLB 下载响应为空")
    if declared is not None and total != declared:
        raise _DownloadFailure("GLB 下载不完整，实际长度不足 Content-Length")
    return total


def _download(url: str, output: BinaryIO, *, deadline: float, max_bytes: int) -> int:
    """建立无代理及无账号凭证的直连，按同一预算处理 HTTPS 跳转。

    :param url: 已校验的首个下载地址。
    :param output: 当前临时输出流。
    :param deadline: 整体下载截止点。
    :param max_bytes: 实际与声明体积的共同上限。
    :return: 最终成功响应的实际长度。
    :raises _DownloadFailure: 状态、跳转、内容或期限不满足取件条件。
    :raises Exception: 底层网络异常，由公共入口转换为不含 URL 的有限诊断。
    """
    current = url
    for redirects in range(_MAX_REDIRECTS + 1):
        parsed = _https_url(current)
        with closing(http.client.HTTPSConnection(parsed.hostname, port=parsed.port, timeout=_remaining(deadline))) as connection:
            connection.connect()
            network_socket = connection.sock
            if network_socket is None:
                raise _DownloadFailure("GLB 下载未建立 HTTPS 连接")
            network_socket.settimeout(_remaining(deadline))
            request_path = urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
            connection.request("GET", request_path, headers={"User-Agent": "Vet3D/0.1", "Accept-Encoding": "identity"})
            network_socket.settimeout(_remaining(deadline))
            with connection.getresponse() as response:
                _remaining(deadline)
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.getheader("Location")
                    if not location or redirects == _MAX_REDIRECTS:
                        raise _DownloadFailure("GLB 下载跳转缺少地址或超过次数上限")
                    if any(character.isspace() or ord(character) < 32 or ord(character) == 127 for character in location):
                        raise _DownloadFailure("GLB 下载跳转地址包含空白或控制字符")
                    current = urljoin(current, location)
                    try:
                        _https_url(current)
                    except ValueError:
                        raise _DownloadFailure("GLB 下载跳转不是允许的 HTTPS 地址") from None
                    continue
                if response.status != 200:
                    raise _DownloadFailure(f"GLB 下载被 HTTP {response.status} 拒绝")
                if response.getheader("Content-Encoding", "identity").lower().strip() not in {"", "identity"}:
                    raise _DownloadFailure("GLB 下载不接受压缩编码响应")
                return _copy_response(response, network_socket, output, deadline=deadline, max_bytes=max_bytes)
    raise _DownloadFailure("GLB 下载未取得最终响应")


def _validate_glb(path: Path, actual_bytes: int) -> None:
    """核对 GLB v2 文件头及实际长度，不将容器检查解释为模型验收。

    :param path: 已关闭并完整下载的临时文件。
    :param actual_bytes: 下载阶段实际写入的体积。
    :raises _DownloadFailure: 文件不是满足基本头部条件的 GLB v2。
    """
    with path.open("rb") as source:
        header = source.read(12)
    if len(header) != 12:
        raise _DownloadFailure("GLB 下载文件头不完整")
    magic, version, declared_bytes = struct.unpack("<4sII", header)
    if magic != b"glTF" or version != 2 or declared_bytes < 20 or declared_bytes != actual_bytes or actual_bytes != path.stat().st_size:
        raise _DownloadFailure("下载结果不是长度一致的 GLB v2；ZIP 或其他格式尚不支持")


def fetch_glb(
    url: str, target: Path, *, logger: logging.Logger,
    timeout_seconds: float = 60.0, max_bytes: int = 512 * 1024 * 1024,
) -> Path:
    """下载一个明确候选 GLB，经完整性检查后独占写入目标文件。

    :param url: 服务回执提供的 HTTPS 地址，签名参数只用于请求。
    :param target: 调用方选定的本地输出路径，不覆盖任何已有目录项。
    :param logger: 装配提供的有限诊断输出，清理失败只记录固定说明与异常类型。
    :param timeout_seconds: 跳转、网络读取与发布前检查共用的有限期限。
    :param max_bytes: 最大允许字节数，不以服务声明代替实际计数。
    :return: 已经完整落盘的同一目标路径。
    :raises ValueError: URL 或下载限额不合法，尚未下载。
    :raises FileExistsError: 目标已存在或被其他调用抢先创建。
    :raises RuntimeError: 下载、完整性检查或文件写入失败；诊断不含签名地址。
    :raises KeyboardInterrupt: 调用被中断，仍尝试清理未发布的临时文件。

    网络阻塞按剩余期限设置 socket timeout，并在操作返回后核对总期限。
    标准库 DNS 解析没有独立取消接口，受管 CLI 的进程期限仍由外层持有。
    """
    _https_url(url)
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (float, int)) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("GLB 下载期限必须为正的有限秒数")
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("GLB 下载字节上限必须为正整数")
    deadline = time.monotonic() + timeout_seconds
    temporary: Path | None = None
    try:
        if target.exists() or target.is_symlink():
            raise FileExistsError("GLB 下载目标已经存在，不覆盖")
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="wb", prefix=".vet3d-glb-", dir=target.parent, delete=False) as output:
            temporary = Path(output.name)
            actual_bytes = _download(url, output, deadline=deadline, max_bytes=max_bytes)
        _validate_glb(temporary, actual_bytes)
        _remaining(deadline)
        os.link(temporary, target)
        return target
    except FileExistsError:
        raise
    except _DownloadFailure as error:
        raise RuntimeError(str(error)) from None
    except Exception as error:
        raise RuntimeError(f"GLB 取件失败，底层异常类型：{type(error).__name__}") from None
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError as error:
                logger.warning("GLB 临时文件清理失败，保留原取件结果；异常类型：%s", type(error).__name__)
