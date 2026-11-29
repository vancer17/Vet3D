# 文件信息：R03 候选观察与图片可读性的公共行为测试。
# 用途：验证真实文件、缺失、链接边界、非普通文件及逐项读取失败。
# 边界：仅检查机械文件事实，不证明图片解码、资产质量或生产隔离。
"""在临时目录验证明确文件引用，不扫描或读取真实用户素材。"""

import errno
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from vet3d.tasks import inspect_candidates, validate_image_files


class FileObservationTests(unittest.TestCase):
    """观察真实临时文件并验证失败不转成成功或错误的缺失事实。"""

    def setUp(self) -> None:
        """为每项检查建立独立工作目录及同级外部位置。"""
        self.temporary = TemporaryDirectory(prefix="vet3d-task-files-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.work = self.base / "work"
        self.work.mkdir()

    def test_existing_empty_and_missing_files_have_separate_facts(self) -> None:
        """空文件仍可读，缺失与目录分别报告，旧文件不被推定属于本轮。"""
        original = self.work / "old.glb"
        original.write_bytes(b"existing-model")
        os.utime(original, (1, 1))
        (self.work / "empty.blend").touch()
        (self.work / "directory").mkdir()
        results = inspect_candidates(self.work, ("old.glb", "empty.blend", "missing.glb", "directory"))
        self.assertEqual([item.reference for item in results], ["old.glb", "empty.blend", "missing.glb", "directory"])
        self.assertTrue(results[0].exists)
        self.assertTrue(results[0].readable)
        self.assertEqual(results[0].size_bytes, len(b"existing-model"))
        self.assertIsNone(results[0].error)
        self.assertTrue(results[1].readable)
        self.assertEqual(results[1].size_bytes, 0)
        self.assertFalse(results[2].exists)
        self.assertFalse(results[2].readable)
        self.assertIsNone(results[2].size_bytes)
        self.assertTrue(results[3].exists)
        self.assertFalse(results[3].readable)
        self.assertIsNone(results[3].size_bytes)
        self.assertEqual(original.read_bytes(), b"existing-model")

    def test_internal_symlinks_work_and_external_targets_are_not_opened(self) -> None:
        """内部文件与目录链接可定位，外链不读取内容或报告目标大小。"""
        assets = self.work / "assets"
        assets.mkdir()
        (assets / "actual.glb").write_bytes(b"asset")
        (self.work / "internal.glb").symlink_to("assets/actual.glb")
        (self.work / "internal-directory").symlink_to("assets", target_is_directory=True)
        valid = inspect_candidates(self.work, ("internal.glb", "internal-directory/actual.glb"))
        self.assertTrue(all(item.readable and item.size_bytes == 5 for item in valid))
        outside = self.base / "outside.glb"
        outside.write_bytes(b"outside-content")
        (self.work / "external.glb").symlink_to(outside)
        (self.work / "external-directory").symlink_to(self.base, target_is_directory=True)
        with patch("vet3d.tasks.files.os.open", wraps=os.open) as open_file:
            rejected = inspect_candidates(self.work, ("external.glb", "external-directory/outside.glb"))
        open_file.assert_not_called()
        for item in rejected:
            self.assertIsNone(item.exists)
            self.assertFalse(item.readable)
            self.assertIsNone(item.size_bytes)
            self.assertIn("越出工作目录", item.error or "")

    def test_dangling_internal_link_is_missing_and_loop_is_unknown(self) -> None:
        """内部断链报告缺失，无法解析的链接环保留未知事实。"""
        (self.work / "dangling").symlink_to("absent")
        (self.work / "loop").symlink_to("loop")
        missing, loop = inspect_candidates(self.work, ("dangling", "loop"))
        self.assertFalse(missing.exists)
        self.assertFalse(missing.readable)
        self.assertIsNone(loop.exists)
        self.assertFalse(loop.readable)
        self.assertIsNotNone(loop.error)

    def test_link_replacement_after_resolution_cannot_read_external_file(self) -> None:
        """普通候选在打开前被换成外链时，实际打开仍拒绝跟随链接。"""
        candidate = self.work / "swapped.glb"
        candidate.write_bytes(b"internal")
        outside = self.base / "outside.glb"
        outside.write_bytes(b"external")
        original_open = os.open

        def replace_before_open(path: str | Path, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
            """在候选打开前改变目录项，保留真实系统调用的链接检查。

            :param path: 实际传给系统的目录或文件路径。
            :param flags: 文件检查选用的原生打开标志。
            :param mode: 原生创建权限，本测试不创建文件。
            :param dir_fd: 相对路径对应的已打开目录。
            :return: 真实系统调用取得的文件描述符。
            :raises OSError: 原生打开拒绝置换后的符号链接。
            """
            if path == "swapped.glb" and dir_fd is not None:
                candidate.unlink()
                candidate.symlink_to(outside)
            return original_open(path, flags, mode, dir_fd=dir_fd)

        with patch("vet3d.tasks.files.os.open", side_effect=replace_before_open):
            result = inspect_candidates(self.work, ("swapped.glb",))[0]
        self.assertIsNone(result.exists)
        self.assertFalse(result.readable)
        self.assertIsNone(result.size_bytes)
        self.assertIn("符号链接", result.error or "")

    def test_fifo_is_rejected_without_opening_the_candidate(self) -> None:
        """命名管道不能当作文件读取，也不因没有写入者而阻塞。"""
        os.mkfifo(self.work / "pipe")
        with patch("vet3d.tasks.files.os.open", wraps=os.open) as open_file:
            result = inspect_candidates(self.work, ("pipe",))[0]
        self.assertEqual(open_file.call_count, 1)
        self.assertTrue(result.exists)
        self.assertFalse(result.readable)
        self.assertIsNone(result.size_bytes)
        self.assertIn("不是普通文件", result.error or "")

    def test_read_failure_preserves_known_file_and_continues_other_items(self) -> None:
        """单个文件读取失败保留已知大小，后续文件仍独立观察且错误有界。"""
        (self.work / "denied.glb").write_bytes(b"first")
        (self.work / "readable.glb").write_bytes(b"second")
        failure = PermissionError(errno.EACCES, "sensitive-diagnostic-" + "x" * 10000)
        with patch("vet3d.tasks.files.os.read", side_effect=(failure, b"s")):
            failed, succeeded = inspect_candidates(self.work, ("denied.glb", "readable.glb"))
        self.assertTrue(failed.exists)
        self.assertFalse(failed.readable)
        self.assertEqual(failed.size_bytes, 5)
        self.assertIn("PermissionError", failed.error or "")
        self.assertNotIn("sensitive-diagnostic", failed.error or "")
        self.assertLessEqual(len(failed.error or ""), 160)
        self.assertTrue(succeeded.readable)
        self.assertEqual(succeeded.size_bytes, 6)

    def test_unavailable_work_directory_does_not_report_missing_candidates(self) -> None:
        """工作位置不可定位时，候选存在性保持未知且逐项保留原因。"""
        results = inspect_candidates(self.base / "absent-work", ("one.glb", "two.blend"))
        self.assertEqual(len(results), 2)
        self.assertTrue(all(item.exists is None and not item.readable and item.error for item in results))

    def test_invalid_references_fail_before_any_file_open(self) -> None:
        """独立查询复用相同的引用规则，越界文本不进入文件读取。"""
        with patch("vet3d.tasks.files.os.open") as open_file:
            with self.assertRaises(ValueError):
                inspect_candidates(self.work, ("../outside.glb",))
        open_file.assert_not_called()

    def test_image_validation_reads_regular_files_without_decoding(self) -> None:
        """图片预检只确认普通文件可读，不把字节读取误称图片内容通过。"""
        path = self.work / "input.png"
        path.write_bytes(b"not-a-decoded-image")
        validate_image_files((path,))
        for candidate in (self.work, self.work / "missing.png"):
            with self.subTest(candidate=candidate):
                with self.assertRaises(ValueError):
                    validate_image_files((candidate,))
        with patch("vet3d.tasks.files.os.read", side_effect=PermissionError(errno.EACCES, "hidden-detail")):
            with self.assertRaisesRegex(ValueError, "PermissionError") as caught:
                validate_image_files((path,))
        self.assertNotIn("hidden-detail", str(caught.exception))

    def test_image_fifo_is_rejected_before_open(self) -> None:
        """图片路径指向命名管道时，预检不尝试打开或等待输入。"""
        path = self.work / "input.png"
        os.mkfifo(path)
        with patch("vet3d.tasks.files.os.open") as open_file:
            with self.assertRaisesRegex(ValueError, "不是普通文件"):
                validate_image_files((path,))
        open_file.assert_not_called()


if __name__ == "__main__":
    unittest.main()
