"""设置页接口：工作目录与工作区（`/admin/settings`）。
不提供「浏览服务器目录」接口 —— 与「沙箱根」的威胁模型冲突。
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
    #: 设置文件本身有问题时的说明（例如被手改成了非法 JSON）；只在 GET 里可能出现。
    problem: str | None = None


class WorkspaceBody(BaseModel):
    """`POST /admin/settings/workspaces` 的请求体。"""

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
        """设置页打开时调一次；不回传目录内容（那是 `list_directory` 工具的事）。"""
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
        """保存工作目录；校验与保存都在 `lab.workspace` 里，路由层不重复判断。"""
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
        """在程序数据目录的 `workspaces/` 下建目录，并设为当前工作目录。"""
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
        """弹原生对话框；用户取消时返回 `null`。

        **会阻塞到用户关掉对话框**（上限 600 秒）：同时只允许一个，第二个直接报
        `directory_picker_busy`。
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
