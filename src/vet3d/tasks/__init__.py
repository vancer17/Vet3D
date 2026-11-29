# 文件信息：R03 薄任务应用的公共入口。
# 用途：向本地调用方导出要求提交、结果查询与文件观察的契约。
# 边界：导入不读取配置、不启动运行时、不建立任务历史副本。
"""公开明确任务操作与事实观察，不附加建模控制循环。"""

from .contracts import CandidateFile, TaskInput, render_input, validate_references
from .files import inspect_candidates, validate_image_files
from .service import ExecutionObservation, ResultObservation, inspect_task_result, run_task

__all__ = [
    "CandidateFile", "TaskInput", "render_input", "validate_references",
    "inspect_candidates", "validate_image_files",
    "ExecutionObservation", "ResultObservation", "inspect_task_result", "run_task",
]
