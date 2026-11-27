"""W8-B2：设置页那一组接口（目前只有「工作目录」）。

为什么单独一个模块、而且是 `register_settings_routes(app)`：照
`register_rag_routes` / `register_provider_routes` 的既定模式，`create_app()` 里
只加一行。

三条设计约束：

1. **读写分开、清空单独一个动作**。`PUT` 只接受一个非空 `path`，清空走 `DELETE`。
   如果让 `PUT` 也接受 `null`，前端「输入框清空后误点保存」就会把用户配好的目录
   静默抹掉 —— 而抹掉之后文件工具直接消失，用户不会联想到是刚才那次保存。
2. **GET 永远带 `state`**，而不只是路径。路径存在不等于目录还在：用户可能把
   `E:\\learn` 改名成 `E:\\learn-old`，或者那块移动硬盘没插。前端靠 `state`
   决定显示「未设置」/正常路径/「这个目录找不到了」，不需要自己 `os.path.exists`
   —— 浏览器也做不到。
3. **错误码用专门的 `AppError` 子类**，不是 `raise HTTPException`：后者会绕开统一
   错误体（`{"error": {"code", "message", "request_id"}}`），前端就得为这个接口
   写第二套错误解析。`InvalidWorkingDirectory` → 422、`WorkingDirectoryNotFound`
   → 404，映射在 `api/errors.py` 的 `_STATUS_BY_CODE` 里。

为什么不顺便做「浏览服务器目录」的接口：那等于给浏览器开一个任意目录列表功能，
和「沙箱根」这件事的威胁模型直接冲突。用户在输入框里粘贴一个绝对路径就够了，
我们自己不需要能列任何目录。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, FastAPI, status
from pydantic import BaseModel, Field

from lab import audit, native_dialog, workspace
from lab.api.auth import require_token


class WorkingDirectoryBody(BaseModel):
    """`PUT` 的请求体。`min_length=1` 让空串在 pydantic 那层就被拦下（422）。"""

    path: Annotated[str, Field(min_length=1, max_length=4096)]


class WorkingDirectoryResponse(BaseModel):
    """GET / PUT / DELETE 的响应体。"""

    working_directory: str | None = None
    state: workspace.WorkingDirectoryState = "unset"
    #: 设置文件本身有问题时的说明（例如被手改成了非法 JSON）。
    #: 只在 GET 里可能出现：写入路径成功之后不会有问题。
    problem: str | None = None


class WorkspaceBody(BaseModel):
    """`POST /admin/settings/workspaces` 的请求体。

    `max_length` 与 `lab.workspace.MAX_WORKSPACE_NAME` 重复了，但这一层是必要的：
    超长字符串应该在 JSON 解析阶段就被 422 挡掉，不该让它进到业务函数里再判断。
    """

    name: Annotated[str, Field(min_length=1, max_length=workspace.MAX_WORKSPACE_NAME)]


def _to_response(
    value: workspace.WorkingDirectory, problem: str | None = None
) -> dict[str, object]:
    payload = value.to_public()
    payload["problem"] = problem
    return payload


def register_settings_routes(app: FastAPI) -> None:
    """把 `/admin/settings` 挂到应用上。"""

    @app.get(
        "/admin/settings",
        response_model=WorkingDirectoryResponse,
        tags=["settings"],
        summary="读取设置（工作目录及其状态）",
        dependencies=[Depends(require_token)],
    )
    def read_settings() -> dict[str, object]:
        """设置页打开时调一次。

        刻意不返回「能不能用」之外的东西：这里不回传当前工作目录里有哪些文件，
        那是 `list_directory` 工具的事，只在用户明确让模型做的时候才发生。
        """
        value, problem = workspace.load_with_problem()
        return _to_response(value, problem)

    @app.put(
        "/admin/settings/working-directory",
        response_model=WorkingDirectoryResponse,
        tags=["settings"],
        summary="设置工作目录（必须是已存在的绝对路径）",
        dependencies=[Depends(require_token)],
    )
    def set_working_directory(body: WorkingDirectoryBody) -> dict[str, object]:
        """保存工作目录。

        校验与保存都在 `lab.workspace` 里：路由层不重复判断「是不是绝对路径」，
        否则两处的规则迟早会分叉（一个允许、一个拒绝），而症状是"界面上说保存
        成功了，工具却说路径非法"。
        """
        value = workspace.set_working_directory(body.path)
        audit.record(
            "config.change",
            outcome="ok",
            target="working-directory",
            detail=f"工作目录设为 {value.path}",
            data={"path": str(value.path)},
        )
        return _to_response(value)

    @app.post(
        "/admin/settings/workspaces",
        response_model=WorkingDirectoryResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["settings"],
        summary="新建一个工作区并切过去",
        dependencies=[Depends(require_token)],
    )
    def create_workspace(body: WorkspaceBody) -> dict[str, object]:
        """在程序数据目录的 `workspaces/` 下建目录，并设为当前工作目录。

        为什么不让用户选位置：这个入口存在的意义就是"不用打路径"。要选位置的话
        用户点「打开本地文件夹」就好了 —— 那条路走原生对话框，选哪都行。
        """
        value = workspace.create_workspace(body.name)
        audit.record(
            "config.change",
            outcome="ok",
            target="workspace",
            detail=f"新建工作区 {value.path}",
            data={"path": str(value.path)},
        )
        return _to_response(value)

    @app.post(
        "/admin/settings/working-directory/pick",
        response_model=WorkingDirectoryResponse | None,
        tags=["settings"],
        summary="弹系统原生的「选择文件夹」对话框并设为工作目录",
        dependencies=[Depends(require_token)],
    )
    def pick_working_directory() -> dict[str, object] | None:
        """弹原生对话框；用户取消时返回 `null`（不是错误，也不改设置）。

        **这个端点会阻塞到用户关掉对话框**（上限 600 秒）。这是有意的：它模拟的
        就是"应用调了一下系统对话框"这件事，同步返回最符合直觉，也省掉了轮询
        状态机。代价是它占住一个 worker 线程 —— uvicorn 默认 40 个线程池，
        同时开 40 个选择窗口才会排到队，而 `_DIALOG_LOCK` 会让第二个之后的
        直接报 `directory_picker_busy`，实际上到不了那一步。

        前端拿 `null` 与拿对象要分开处理：`null` 是"用户取消了，什么都别动"，
        拿到对象才是"设置变了"。
        """
        chosen = native_dialog.pick_directory()
        if chosen is None:
            # 用户取消不是"什么都没发生"：审计要能区分"没试过"与"试了但放弃了"。
            audit.record(
                "config.change",
                outcome="denied",
                target="working-directory",
                detail="用户在原生对话框里取消了选择",
            )
            return None
        value = workspace.set_working_directory(chosen)
        audit.record(
            "config.change",
            outcome="ok",
            target="working-directory",
            detail=f"通过原生对话框设置工作目录 {value.path}",
            data={"path": str(value.path), "source": "native-dialog"},
        )
        return _to_response(value)

    @app.delete(
        "/admin/settings/working-directory",
        response_model=WorkingDirectoryResponse,
        status_code=status.HTTP_200_OK,
        tags=["settings"],
        summary="清空工作目录（清空后文件工具不再注册）",
        dependencies=[Depends(require_token)],
    )
    def clear_working_directory() -> dict[str, object]:
        """清空工作目录。用 DELETE 而不是 `PUT {"path": null}`，避免误清。"""
        value = workspace.clear_working_directory()
        audit.record(
            "config.change",
            outcome="ok",
            target="working-directory",
            detail="清空工作目录（文件工具不再注册）",
        )
        return _to_response(value)


__all__ = [
    "WorkingDirectoryBody",
    "WorkingDirectoryResponse",
    "WorkspaceBody",
    "register_settings_routes",
]
