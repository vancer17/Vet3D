# 文件信息：最小装配的公共导出。
# 用途：供命令入口、后续具体接入与机械测试使用。
# 边界：不制定建模修法、不维护业务状态或原生历史副本。
"""公开本地检查、原生接入与薄任务的具体装配入口。"""

from .assembly import Settings, check_environment, main
from .process import ProbeError, run_probe_process
from .agent import AgentSettings, agent_main, assemble_agent, read_association, run_agent, session_directory
from .task import task_main
from .generation import assemble_generation, generation_main

__all__ = [
    "Settings", "check_environment", "main", "ProbeError", "run_probe_process",
    "AgentSettings", "agent_main", "assemble_agent", "read_association", "run_agent", "session_directory",
    "task_main",
    "assemble_generation", "generation_main",
]
