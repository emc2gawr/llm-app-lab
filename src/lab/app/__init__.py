"""应用层：把「一堆脚本」变成一个命令能用起来的应用。

三层分工，互不越界：

- `paths`（在 `lab/` 根下）：**唯一**的路径来源。所有模块都问它要路径，
  谁都不许自己拼 `parents[N]`。
- `lab.app.docker` / `lab.app.migrations`：**外部世界**的适配层。
  调 docker、调 alembic，把这些「会失败、会超时、输出是英文」的东西
  收敛成带中文说明的返回值。业务代码不直接碰 `subprocess`。
- `lab.app.serve` / `lab.app.init` / `lab.app.doctor`：**给用户看的界面**。
  只做编排 + 说话，不实现细节。

`__init__.py` 刻意保持空：`lab/__init__.py` 里的 `_COMMAND_MODULES` 用
`importlib.import_module("lab.app.serve")` 按需加载，这里若写了 `import`
就会让 `lab doctor`（不需要 uvicorn）也把整个 FastAPI 依赖树拖进来。
"""
