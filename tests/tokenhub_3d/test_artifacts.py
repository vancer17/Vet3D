# 文件信息：R04 GLB 取件的机械协议与真实文件行为测试。
# 用途：验证有限下载、HTTPS 跳转、损坏与中断不发布、独占写入及敏感地址不外泄。
# 边界：网络由替身提供，不调用服务，不证明真实粗模质量或服务兼容性。
"""通过公共下载入口核对临时文件与返回结果，不测试未授权网络。"""

import http.client
import logging
from pathlib import Path
import socket
import struct
from tempfile import TemporaryDirectory
import traceback
import unittest
from unittest.mock import MagicMock, patch

from vet3d.infrastructure.tokenhub_3d import fetch_glb


def _glb() -> bytes:
    """构造包含一个 JSON chunk 的机械 GLB v2，不生成动物资产。

    :return: 文件头长度与实际长度一致的容器字节。
    """
    content = b'{"asset":{"version":"2.0"}}'
    content += b" " * (-len(content) % 4)
    return struct.pack("<4sII", b"glTF", 2, 20 + len(content)) + struct.pack("<II", len(content), 0x4E4F534A) + content


def _response(blocks: list[bytes | BaseException], *, status: int = 200, headers: dict[str, str] | None = None) -> MagicMock:
    """建立有限机械响应，使真实下载循环消费指定块或异常。

    :param blocks: 每次 read1 的数据或注入故障。
    :param status: 合成 HTTP 状态。
    :param headers: 合成响应头，不包含真实服务信息。
    :return: 具有真实 HTTPResponse 规格的响应替身。
    """
    response = MagicMock(spec=http.client.HTTPResponse)
    response.status = status
    response.__enter__.return_value = response
    response.read1.side_effect = blocks
    values = headers or {}

    def getheader(name: str, default: str | None = None) -> str | None:
        """提供当前替身的固定响应头。

        :param name: 请求的响应头名。
        :param default: 头部缺失时返回的值。
        :return: 固定响应头或默认值。
        """
        return values.get(name, default)

    response.getheader.side_effect = getheader
    return response


def _connection(response: MagicMock) -> MagicMock:
    """提供单次 HTTPS 连接及可观察的 socket timeout。

    :param response: 本次连接应返回的机械响应。
    :return: 不会访问网络的具体连接替身。
    """
    connection = MagicMock(spec=http.client.HTTPSConnection)
    connection.sock = MagicMock(spec=socket.socket)
    connection.getresponse.return_value = response
    return connection


class ArtifactDownloadTests(unittest.TestCase):
    """使用真实临时文件验证取件结果与失败边界。"""

    def setUp(self) -> None:
        """为每项检查建立独立目标，避免任何真实产物参与测试。"""
        temporary = TemporaryDirectory(prefix="vet3d-artifact-tests-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.target = self.directory / "candidate.glb"
        self.url = "https://assets.example.invalid/model.glb?signature=test-sensitive-value"
        self.logger = logging.Logger("vet3d-artifact-test")

    def test_success_is_streamed_without_credentials_or_environment_proxy(self) -> None:
        """下载块正确聚合，直连与请求不读取代理或附带 API 鉴权。"""
        body = _glb()
        response = _response([body[:12], body[12:], b""], headers={"Content-Length": str(len(body))})
        connection = _connection(response)
        with patch("vet3d.infrastructure.tokenhub_3d.artifacts.http.client.HTTPSConnection", return_value=connection) as create, patch.dict("os.environ", {"HTTPS_PROXY": "https://proxy.invalid", "HTTP_PROXY": "http://proxy.invalid"}):
            actual = fetch_glb(self.url, self.target, logger=self.logger, max_bytes=len(body))
        self.assertEqual(actual, self.target)
        self.assertEqual(actual.read_bytes(), body)
        self.assertEqual(list(self.directory.iterdir()), [self.target])
        self.assertEqual(create.call_args.args, ("assets.example.invalid",))
        headers = connection.request.call_args.kwargs["headers"]
        self.assertNotIn("Authorization", headers)
        self.assertNotIn("Proxy-Authorization", headers)
        self.assertEqual(connection.request.call_args.args[:2], ("GET", "/model.glb?signature=test-sensitive-value"))
        connection.close.assert_called_once()

    def test_https_redirect_is_explicit_and_receives_no_credentials(self) -> None:
        """允许跨域 HTTPS 下载跳转，不读取跳转正文或传递账号凭证。"""
        first = _response([], status=302, headers={"Location": "https://cdn.example.invalid/result.glb?sig=next"})
        second = _response([_glb(), b""])
        connections = [_connection(first), _connection(second)]
        with patch("vet3d.infrastructure.tokenhub_3d.artifacts.http.client.HTTPSConnection", side_effect=connections) as create:
            fetch_glb(self.url, self.target, logger=self.logger)
        self.assertEqual([call.args[0] for call in create.call_args_list], ["assets.example.invalid", "cdn.example.invalid"])
        first.read1.assert_not_called()
        for connection in connections:
            self.assertNotIn("Authorization", connection.request.call_args.kwargs["headers"])
            connection.close.assert_called_once()

    def test_unsafe_initial_and_redirect_urls_never_follow_the_destination(self) -> None:
        """明文、用户信息、控制字符和非法端口均不发往该地址。"""
        unsafe = ("http://asset.invalid/a", "https://user:secret@asset.invalid/a", "https://asset.invalid:99999/a", "https://asset.invalid/a\nsecret")
        for url in unsafe:
            with self.subTest(url=url), patch("vet3d.infrastructure.tokenhub_3d.artifacts.http.client.HTTPSConnection") as create:
                with self.assertRaises(ValueError):
                    fetch_glb(url, self.target, logger=self.logger)
                create.assert_not_called()
        for url in unsafe:
            response = _response([], status=302, headers={"Location": url})
            with self.subTest(redirect=url), patch("vet3d.infrastructure.tokenhub_3d.artifacts.http.client.HTTPSConnection", return_value=_connection(response)) as create:
                with self.assertRaises(RuntimeError):
                    fetch_glb(self.url, self.target, logger=self.logger)
                self.assertEqual(create.call_count, 1)
                self.assertEqual(list(self.directory.iterdir()), [])

    def test_invalid_and_zip_contents_are_not_published(self) -> None:
        """空响应、截断头、ZIP、错误版本和伪造总长度都不能成为 GLB。"""
        valid = _glb()
        contents = (b"", b"glTF", b"PK\x03\x04" + b"x" * 30, valid[:4] + struct.pack("<I", 1) + valid[8:], valid[:-1])
        for body in contents:
            with self.subTest(length=len(body)), patch("vet3d.infrastructure.tokenhub_3d.artifacts.http.client.HTTPSConnection", return_value=_connection(_response([body, b""]))):
                with self.assertRaises(RuntimeError):
                    fetch_glb(self.url, self.target, logger=self.logger)
                self.assertEqual(list(self.directory.iterdir()), [])

    def test_declared_and_actual_lengths_cannot_hide_truncation_or_excess(self) -> None:
        """声明超限、实际超限和声明与实际不一致均删除临时文件。"""
        body = _glb()
        cases = (
            ({"Content-Length": str(len(body) + 1)}, len(body), [body, b""]),
            ({}, len(body) - 1, [body, b""]),
            ({"Content-Length": str(len(body) + 1)}, len(body) + 10, [body, b""]),
            ({"Content-Length": str(len(body) - 1)}, len(body) + 10, [body, b""]),
            ({"Content-Length": "broken-secret-value"}, len(body), [body, b""]),
        )
        for headers, limit, blocks in cases:
            with self.subTest(headers=headers, limit=limit), patch("vet3d.infrastructure.tokenhub_3d.artifacts.http.client.HTTPSConnection", return_value=_connection(_response(blocks, headers=headers))):
                with self.assertRaises(RuntimeError) as caught:
                    fetch_glb(self.url, self.target, logger=self.logger, max_bytes=limit)
                self.assertNotIn("secret-value", str(caught.exception))
                self.assertEqual(list(self.directory.iterdir()), [])

    def test_network_failure_and_keyboard_interrupt_leave_no_delivery(self) -> None:
        """半下载网络失败或调用中断均关闭连接并清理未发布文件。"""
        for failure in (OSError("failed at " + self.url), KeyboardInterrupt()):
            connection = _connection(_response([_glb()[:12], failure]))
            with self.subTest(failure=type(failure).__name__), patch("vet3d.infrastructure.tokenhub_3d.artifacts.http.client.HTTPSConnection", return_value=connection):
                expected = KeyboardInterrupt if isinstance(failure, KeyboardInterrupt) else RuntimeError
                with self.assertRaises(expected) as caught:
                    fetch_glb(self.url, self.target, logger=self.logger)
                rendered = "".join(traceback.format_exception(caught.exception))
                self.assertNotIn("test-sensitive-value", rendered)
                self.assertEqual(list(self.directory.iterdir()), [])
                connection.close.assert_called_once()

    def test_existing_target_and_concurrent_publisher_are_never_overwritten(self) -> None:
        """已有文件及下载期间抢先写入的目标都保留其原始内容。"""
        self.target.write_bytes(b"existing")
        with patch("vet3d.infrastructure.tokenhub_3d.artifacts.http.client.HTTPSConnection") as create:
            with self.assertRaises(FileExistsError):
                fetch_glb(self.url, self.target, logger=self.logger)
            create.assert_not_called()
        self.assertEqual(self.target.read_bytes(), b"existing")
        self.target.unlink()

        def publish_before_link(source: Path, target: Path) -> None:
            """模拟另一个调用先建立目标，不让当前下载覆盖它。

            :param source: 当前已验证的临时文件。
            :param target: 当前尝试独占创建的目标。
            :raises FileExistsError: 其他调用已先发布。
            """
            target.write_bytes(b"other-publisher")
            raise FileExistsError("target already exists")

        with patch("vet3d.infrastructure.tokenhub_3d.artifacts.http.client.HTTPSConnection", return_value=_connection(_response([_glb(), b""]))), patch("vet3d.infrastructure.tokenhub_3d.artifacts.os.link", side_effect=publish_before_link):
            with self.assertRaises(FileExistsError):
                fetch_glb(self.url, self.target, logger=self.logger)
        self.assertEqual(self.target.read_bytes(), b"other-publisher")
        self.assertEqual(list(self.directory.iterdir()), [self.target])

    def test_remaining_socket_timeout_and_total_deadline_are_not_reset(self) -> None:
        """每次阻塞前设置剩余期限，超时后即使获得完整字节也不发布。"""
        connection = _connection(_response([_glb(), b""]))
        with patch("vet3d.infrastructure.tokenhub_3d.artifacts.http.client.HTTPSConnection", return_value=connection), patch("vet3d.infrastructure.tokenhub_3d.artifacts.time.monotonic", side_effect=(0, 0, 1, 2, 3, 4, 6)):
            with self.assertRaisesRegex(RuntimeError, "总期限"):
                fetch_glb(self.url, self.target, logger=self.logger, timeout_seconds=5)
        self.assertEqual([call.args[0] for call in connection.sock.settimeout.call_args_list], [4, 3, 1])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_invalid_limits_fail_before_network(self) -> None:
        """无限或非正期限及非整数上限在下载前拒绝。"""
        with patch("vet3d.infrastructure.tokenhub_3d.artifacts.http.client.HTTPSConnection") as create:
            for timeout in (float("nan"), float("inf"), 0.0, -1.0, True):
                with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                    fetch_glb(self.url, self.target, logger=self.logger, timeout_seconds=timeout)
            for maximum in (0, -1, True, 1.5):
                with self.subTest(maximum=maximum), self.assertRaises(ValueError):
                    fetch_glb(self.url, self.target, logger=self.logger, max_bytes=maximum)
            create.assert_not_called()

    def test_cleanup_failure_preserves_primary_failure_or_published_success(self) -> None:
        """清理失败仅记录有限警告，既不掩盖下载失败，也不误报已发布文件失败。"""
        body = _glb()
        for succeeded in (False, True):
            target = self.directory / f"cleanup-{succeeded}.glb"
            response = _response([body if succeeded else b"invalid-glb", b""])
            failure = PermissionError("cannot remove " + self.url)
            with self.subTest(succeeded=succeeded), self.assertLogs(self.logger, level="WARNING") as logs:
                with patch("vet3d.infrastructure.tokenhub_3d.artifacts.http.client.HTTPSConnection", return_value=_connection(response)), patch("vet3d.infrastructure.tokenhub_3d.artifacts.Path.unlink", side_effect=failure):
                    if succeeded:
                        result = fetch_glb(self.url, target, logger=self.logger)
                        self.assertEqual(result, target)
                        self.assertEqual(target.read_bytes(), body)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "文件头不完整"):
                            fetch_glb(self.url, target, logger=self.logger)
                        self.assertFalse(target.exists())
            self.assertEqual(len(logs.records), 1)
            message = logs.records[0].getMessage()
            self.assertIn("清理失败", message)
            self.assertIn("PermissionError", message)
            self.assertNotIn("test-sensitive-value", message)
            self.assertNotIn("https://", message)


if __name__ == "__main__":
    unittest.main()
