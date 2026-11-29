# 文件信息：R04 原作业回执保存与读取的公共行为测试。
# 用途：验证独占提交、真实身份交接、异常占位及回执写入失败不引发重提。
# 边界：服务由具体客户端机械替身提供，不验证真实受理、费用或宿主断电恢复。
"""以真实临时文件核对必要作业关联，不创建执行账本或输入快照。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
import unittest
from unittest.mock import Mock, patch

from vet3d.infrastructure.tokenhub_3d import (
    ReceiptWriteError, TokenHubClient, TokenHubOutcomeUnknown,
    TokenHubRejected, read_job_id, submit_job,
)


class ReceiptTests(unittest.TestCase):
    """验证已受理、受理未知和文件失败之间不会错误转换。"""

    def setUp(self) -> None:
        """建立含 PNG 签名的机械文件和无真实服务能力的客户端替身。"""
        temporary = TemporaryDirectory(prefix="vet3d-receipt-tests-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.image = self.directory / "input.png"
        self.image.write_bytes(b"\x89PNG\r\n\x1a\nsynthetic-picture-signature")
        self.receipt = self.directory / "receipt.json"
        self.client = Mock(spec=TokenHubClient)
        self.response: dict[str, Any] = {
            "object": "3d_job", "id": "full.job-id.with.dots", "status": "queued",
            "request_id": "diagnostic-request-id",
        }
        self.client.submit.return_value = self.response

    def _read_record(self, path: Path | None = None) -> dict[str, Any]:
        """读取测试实际生成的 JSON，核对已保留事实而非伪造状态。

        :param path: 指定检查的回执；省略时使用本项默认位置。
        :return: 当前文件中的完整关联对象。
        """
        return json.loads((path or self.receipt).read_text(encoding="utf-8"))

    def test_existing_receipt_is_exclusive_and_never_posts(self) -> None:
        """无论既有内容是否可解析，已有回执位置均不能触发新提交。"""
        original = b"preserve-existing-receipt-exactly"
        self.receipt.write_bytes(original)
        with self.assertRaises(FileExistsError):
            submit_job(self.client, self.image, self.receipt)
        self.client.submit.assert_not_called()
        self.assertEqual(self.receipt.read_bytes(), original)

    def test_invalid_image_cannot_create_receipt_or_its_parent(self) -> None:
        """图片签名不符合当前入口时，在预留回执及收费提交前停止。"""
        self.image.write_bytes(b"invalid-picture-content")
        receipt = self.directory / "new-output" / "receipt.json"
        with self.assertRaises(ValueError):
            submit_job(self.client, self.image, receipt)
        self.client.submit.assert_not_called()
        self.assertFalse(receipt.parent.exists())

    def test_real_service_identity_is_preserved_for_later_query(self) -> None:
        """回执保留原回包和完整作业 id，不把诊断 request_id 当作查询身份。"""
        result = submit_job(self.client, self.image, self.receipt)
        self.assertIs(result, self.response)
        self.client.submit.assert_called_once_with(self.image)
        self.client.query.assert_not_called()
        self.assertEqual(self._read_record()["submission"], self.response)
        self.assertEqual(read_job_id(self.receipt), self.response["id"])
        self.assertNotEqual(read_job_id(self.receipt), self.response["request_id"])

    def test_exception_and_interruption_keep_placeholder_and_block_resubmission(self) -> None:
        """未取得回包的异常与键盘中断都保留占位，同路径不能再次提交。"""
        failures: tuple[BaseException, ...] = (RuntimeError("mechanical-disconnection"), KeyboardInterrupt())
        for index, failure in enumerate(failures):
            receipt = self.directory / f"interrupted-{index}.json"
            self.client.reset_mock()
            self.client.submit.side_effect = failure
            with self.subTest(failure=type(failure).__name__):
                with self.assertRaises(type(failure)) as caught:
                    submit_job(self.client, self.image, receipt)
                self.assertIs(caught.exception, failure)
                self.assertIsNone(self._read_record(receipt)["submission"])
                with self.assertRaises(TokenHubOutcomeUnknown):
                    read_job_id(receipt)
                with self.assertRaises(FileExistsError):
                    submit_job(self.client, self.image, receipt)
                self.client.submit.assert_called_once_with(self.image)

    def test_unknown_request_id_is_saved_but_never_used_as_job_identity(self) -> None:
        """受理未知时保留可得诊断，但只有 request_id 仍无法查询作业。"""
        diagnostics = {"request_id": "known-diagnostic-request", "status": "queued"}
        failure = TokenHubOutcomeUnknown("受理未知", response=diagnostics, http_status=200)
        self.client.submit.side_effect = failure
        with self.assertRaises(TokenHubOutcomeUnknown) as caught:
            submit_job(self.client, self.image, self.receipt)
        self.assertIs(caught.exception, failure)
        self.assertEqual(self._read_record()["submission"], diagnostics)
        with self.assertRaisesRegex(TokenHubOutcomeUnknown, "request_id"):
            read_job_id(self.receipt)
        self.client.submit.assert_called_once_with(self.image)
        self.client.query.assert_not_called()

    def test_explicit_rejection_is_preserved_without_inventing_job_identity(self) -> None:
        """服务拒绝回包落盘并原样传播，没有作业 id 时不能进入查询。"""
        diagnostics = {"request_id": "rejected-request", "error": {"code": "insufficient-credit"}}
        failure = TokenHubRejected(diagnostics, 400)
        self.client.submit.side_effect = failure
        with self.assertRaises(TokenHubRejected) as caught:
            submit_job(self.client, self.image, self.receipt)
        self.assertIs(caught.exception, failure)
        self.assertEqual(self._read_record()["submission"], diagnostics)
        with self.assertRaises(ValueError):
            read_job_id(self.receipt)
        with self.assertRaises(FileExistsError):
            submit_job(self.client, self.image, self.receipt)
        self.client.submit.assert_called_once_with(self.image)

    def test_write_failure_returns_original_identity_and_keeps_placeholder(self) -> None:
        """原服务已受理但替换回执失败时，异常仍交接原 id，禁止重提。"""
        with patch("vet3d.infrastructure.tokenhub_3d.receipts.Path.replace", side_effect=PermissionError("mechanical-write-denied")):
            with self.assertRaises(ReceiptWriteError) as caught:
                submit_job(self.client, self.image, self.receipt)
        self.assertIs(caught.exception.response, self.response)
        self.assertEqual(caught.exception.response["id"], "full.job-id.with.dots")
        self.assertIsNone(self._read_record()["submission"])
        self.assertEqual(set(self.directory.iterdir()), {self.image, self.receipt})
        with self.assertRaises(FileExistsError):
            submit_job(self.client, self.image, self.receipt)
        self.client.submit.assert_called_once_with(self.image)

    def test_wrong_route_model_or_structure_is_not_a_queryable_receipt(self) -> None:
        """其他服务、型号及不符合关联格式的文件不能被当作当前原作业。"""
        submit_job(self.client, self.image, self.receipt)
        valid = self._read_record()
        cases: tuple[Any, ...] = (
            {**valid, "endpoint": "https://other.example.invalid"},
            {**valid, "model": "different-model"},
            {"submission": self.response},
            [valid],
        )
        for value in cases:
            with self.subTest(value=value):
                self.receipt.write_text(json.dumps(value), encoding="utf-8")
                with self.assertRaises(ValueError):
                    read_job_id(self.receipt)
        self.client.submit.assert_called_once_with(self.image)
        self.client.query.assert_not_called()

    def test_oversized_or_malformed_receipt_is_rejected_without_repair(self) -> None:
        """超出读取范围和损坏 JSON 明确失败，读取不会修改文件或调用服务。"""
        contents = (b" " * (1024 * 1024 + 1), b'{"submission":', b"\xff\xfe")
        for content in contents:
            with self.subTest(size=len(content)):
                self.receipt.write_bytes(content)
                with self.assertRaises(ValueError):
                    read_job_id(self.receipt)
                self.assertEqual(self.receipt.read_bytes(), content)
        self.client.submit.assert_not_called()
        self.client.query.assert_not_called()


if __name__ == "__main__":
    unittest.main()
