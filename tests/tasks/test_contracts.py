# 文件信息：R03 输入契约的公共行为测试。
# 用途：核对来源与目标必填、相对交付引用及纯格式化边界。
# 边界：不验证模型理解、真实图片内容或运行时能力。
"""通过公共导出验证唯一输入类型，不启动运行时。"""

from dataclasses import FrozenInstanceError
from pathlib import Path
import unittest

from vet3d.tasks import TaskInput, render_input, validate_references


class TaskInputTests(unittest.TestCase):
    """验证输入规则及任务目标向原生文本的直接表达。"""

    def test_instructions_and_source_must_be_nonempty(self) -> None:
        """空目标与空来源在构造时失败，不产生无来源的任务输入。"""
        for instructions, source in (("", "用户要求"), (" \n", "用户要求"), ("检查模型", "\t")):
            with self.subTest(instructions=instructions, source=source):
                with self.assertRaises(ValueError):
                    TaskInput(instructions=instructions, source=source)

    def test_frozen_input_preserves_text_without_reading_images(self) -> None:
        """输入保存原文与路径，图片读取留给提交边界且字段不可变。"""
        path = Path("/image-not-read-during-construction.png")
        task = TaskInput("  保持原有比例\n核对材质  ", images=(path,), source="评估事实：左右宽度不一致")
        self.assertEqual(task.instructions, "  保持原有比例\n核对材质  ")
        self.assertEqual(task.images, (path,))
        with self.assertRaises(FrozenInstanceError):
            setattr(task, "instructions", "另一目标")

    def test_mutable_input_collections_are_rejected(self) -> None:
        """不可变输入不接受可在构造后变更的图片或交付列表。"""
        with self.assertRaises(TypeError):
            TaskInput("检查", images=[])  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            TaskInput("检查", deliverables=[])  # type: ignore[arg-type]

    def test_reference_rules_are_shared_by_input_and_query(self) -> None:
        """输入与独立引用校验均拒绝越界、绝对路径和目录写法。"""
        invalid = ("", " ", ".", "./", "../out.glb", "a/../out.glb", "/out.glb", "C:/out.glb", "C:out.glb", "a\\out.glb", "folder/", "folder/.", "bad\x00name", "bad\nname")
        for reference in invalid:
            with self.subTest(reference=reference):
                with self.assertRaises(ValueError):
                    validate_references((reference,))
                with self.assertRaises(ValueError):
                    TaskInput("检查", deliverables=(reference,))

    def test_normalized_duplicate_references_are_rejected(self) -> None:
        """同一相对文件的点前缀和重复分隔符不形成多个交付要求。"""
        for references in (("out.glb", "out.glb"), ("out.glb", "./out.glb"), ("a/out.glb", "a//out.glb")):
            with self.subTest(references=references):
                with self.assertRaises(ValueError):
                    validate_references(references)

    def test_render_keeps_request_source_and_explicit_deliverables(self) -> None:
        """格式化只表达已给目标、来源与交付文件，不自动补充流程。"""
        task = TaskInput("检查已有模型的外观", deliverables=("交付/final.blend", "交付/final.glb"), source="领域评估：左侧有明显凹陷")
        text = render_input(task)
        self.assertIn(task.instructions, text)
        self.assertIn(task.source, text)
        self.assertIn("- 交付/final.blend", text)
        self.assertIn("- 交付/final.glb", text)
        self.assertNotIn(".png", text)
        self.assertNotIn("验收通过", text)
        unspecified = render_input(TaskInput("观察当前模型"))
        self.assertIn("本次未指定交付文件", unspecified)


if __name__ == "__main__":
    unittest.main()
