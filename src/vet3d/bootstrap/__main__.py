# 文件信息：Python 模块启动入口。
# 用途：将命令行显式交给 Bootstrap 装配。
# 边界：退出结果仅描述本地检查，不代表业务任务验收。
"""支持 python -m vet3d.bootstrap。"""

from . import main

if __name__ == "__main__":
    raise SystemExit(main())
