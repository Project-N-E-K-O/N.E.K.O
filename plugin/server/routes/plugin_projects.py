"""Plugin workbench: create and register the external source projects of the runtime."""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from plugin.neko_plugin_cli.core.project import PLUGIN_ID_PATTERN
from plugin.server.application import plugin_projects as service
from plugin.server.application import plugin_project_python_packages as python_packages
from plugin.server.application import plugin_publish_status as publish_status
from plugin.server.application import plugin_publish_tasks as publish_tasks
from plugin.server.application import plugin_repo_tasks as repo_tasks
from plugin.server.application import plugin_tool_environment as tool_environment
from plugin.server.application import plugin_toolchain as toolchain
from plugin.server.application.plugin_projects import (
    AuthoringProject,
    CreatedProject,
    ProjectIdentity,
    ProjectMetadata,
    ProjectPreview,
)
from plugin.server.application.plugins._env_budgets import env_seconds
from plugin.server.application.plugins.operation_lock import PluginOperationBusy, bounded_operation_wait
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.auth import require_admin
from plugin.server.infrastructure.mutation_auth import (
    PluginMutationGuardedRoute,
    PluginTokenMutationGuardedRoute,
)

router = APIRouter(prefix="/plugin-projects", dependencies=[require_admin])
mutation_router = APIRouter(route_class=PluginMutationGuardedRoute)
# Routes that set the development state, write and install the project's Python
# packages or remove a project: every caller must send the token.
token_router = APIRouter(route_class=PluginTokenMutationGuardedRoute)


class ProjectIdentityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    plugin_id: str = Field(pattern=PLUGIN_ID_PATTERN, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=250)
    author: str = Field(default="", max_length=80)
    plugin_type: Literal["plugin", "adapter"] = "plugin"

    def identity(self) -> ProjectIdentity:
        return ProjectIdentity(
            plugin_id=self.plugin_id,
            name=self.name,
            description=self.description,
            author=self.author,
            plugin_type=self.plugin_type,
        )


class FamiliarSettingsRequest(BaseModel):
    """Workbench settings a project starts with; the familiar space sets them.

    ``in_development`` left out means on for a project with a familiar
    project and off for one without.
    """

    # Validated by the service (INVALID_FAMILIAR_PROJECT): set together or not at all.
    familiar_project: str | None = None
    familiar_workdir: str | None = None
    in_development: StrictBool | None = None


class ProjectRequest(ProjectIdentityRequest, FamiliarSettingsRequest):
    parent_dir: str = Field(min_length=1, max_length=4096)


class RegisterRequest(FamiliarSettingsRequest):
    source_dir: str = Field(min_length=1, max_length=4096)


class DevelopmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    in_development: StrictBool


class FamiliarProjectRequest(BaseModel):
    """Name and directory of the familiar project, both or neither; ``null`` clears it."""

    model_config = ConfigDict(extra="forbid")
    # Both default to null so a one-sided body reaches the service (400); an
    # empty body is refused here, it must not clear the setting by accident.
    familiar_project: str | None = None
    familiar_workdir: str | None = None

    @model_validator(mode="after")
    def _not_empty(self) -> "FamiliarProjectRequest":
        if not self.model_fields_set:
            raise ValueError("familiar_project and familiar_workdir are required")
        # Clearing takes both nulls: a lone null must not clear the other field.
        if self.familiar_project is None and self.familiar_workdir is None and len(
            self.model_fields_set
        ) < 2:
            raise ValueError("clearing needs familiar_project and familiar_workdir both null")
        return self


class ProjectMetadataRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)
    version: str = Field(min_length=1, max_length=64)
    author: str = Field(max_length=80)
    description: str = Field(max_length=250)


class DirectoryRequest(BaseModel):
    path: str = Field(default="", max_length=4096)


class PickDirectoryRequest(BaseModel):
    start_path: str = Field(default="", max_length=4096)
    title: str = Field(default="", max_length=200)


class PickDirectoryResponse(BaseModel):
    ok: bool = True
    cancelled: bool
    selected_root: str


class OkResponse(BaseModel):
    ok: bool = True


class PublishRequest(BaseModel):
    """Destination of one background publish run; the server enforces readiness."""

    mode: publish_tasks.PublishMode


class CreateRepoRequest(BaseModel):
    """Options for creating the project's GitHub repository through the CLI."""

    model_config = ConfigDict(extra="forbid")
    private: bool = False


class PythonRequirementsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requirements: list[str] = Field(max_length=512)
    revision: str = Field(min_length=1, max_length=128)


class PythonPackageTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["sync", "check"]
    revision: str = Field(min_length=1, max_length=128)


async def _call(awaitable):
    # The UI localizes by ``code``; ``message`` is an English diagnostic.
    try:
        with bounded_operation_wait(
            env_seconds("NEKO_PLUGIN_OPERATION_WAIT_BUDGET", 20.0)
        ):
            return await awaitable
    except ServerDomainError as exc:
        raise HTTPException(
            exc.status_code, {"code": exc.code, "message": exc.message}
        ) from exc
    except PluginOperationBusy as exc:
        raise HTTPException(409, {"code": "PLUGIN_OPERATION_BUSY", "message": str(exc)}) from exc


@router.get("", response_model=list[AuthoringProject])
async def list_plugin_projects():
    return await _call(asyncio.to_thread(service.list_projects_sync))


@mutation_router.post("/preview", response_model=ProjectPreview)
async def preview_project(body: ProjectRequest):
    return await _call(
        asyncio.to_thread(service.preview_project, body.parent_dir, body.identity())
    )


@token_router.post("/create", status_code=201, response_model=CreatedProject)
async def create_plugin_project(body: ProjectRequest):
    return await _call(
        service.create_and_register_project(
            body.parent_dir,
            body.identity(),
            familiar_project=body.familiar_project,
            familiar_workdir=body.familiar_workdir,
            in_development=body.in_development,
        )
    )


@token_router.post("/register", status_code=201, response_model=AuthoringProject)
async def register_plugin_project(body: RegisterRequest):
    return await _call(
        service.register_project(
            body.source_dir,
            familiar_project=body.familiar_project,
            familiar_workdir=body.familiar_workdir,
            in_development=body.in_development,
        )
    )


@mutation_router.put("/{project_id}/metadata", response_model=AuthoringProject)
async def update_project_metadata(project_id: str, body: ProjectMetadataRequest):
    return await _call(service.update_project_metadata(project_id, ProjectMetadata(**body.model_dump())))


@token_router.put("/{project_id}/in-development", response_model=AuthoringProject)
async def set_project_development(project_id: str, body: DevelopmentRequest):
    # A running plugin is reloaded once so the change applies at once.
    return await _call(service.set_project_development(project_id, body.in_development))


@mutation_router.put("/{project_id}/familiar-project", response_model=AuthoringProject)
async def set_project_familiar_project(project_id: str, body: FamiliarProjectRequest):
    return await _call(
        service.set_project_familiar_project(
            project_id, body.familiar_project, body.familiar_workdir
        )
    )


@mutation_router.post("/pick-directory", response_model=PickDirectoryResponse)
async def pick_project_directory(body: PickDirectoryRequest):
    # The dialog opens on the desktop of the machine running this server.
    selected = await _call(
        asyncio.to_thread(service.pick_project_directory, body.start_path, body.title)
    )
    return PickDirectoryResponse(cancelled=selected is None, selected_root=selected or "")


@mutation_router.post("/open-directory", response_model=OkResponse)
async def open_project_directory(body: DirectoryRequest):
    await _call(asyncio.to_thread(service.open_project_directory, body.path))
    return OkResponse()


@mutation_router.post("/{project_id}/precheck")
async def precheck_plugin_project(project_id: str):
    # The CLI runs the Market CI gates; the report passes through verbatim.
    return await _call(service.precheck_project(project_id))


@router.get("/{project_id}/workflows")
async def preview_project_workflows(project_id: str):
    return await _call(service.update_project_workflows(project_id, apply=False))


@mutation_router.post("/{project_id}/workflows")
async def apply_project_workflows(project_id: str):
    return await _call(service.update_project_workflows(project_id, apply=True))


@router.get("/{project_id}/toolchain")
async def plugin_project_toolchain(project_id: str):
    # Read-only and local: which of git, uv, gh are installed, the git identity
    # a commit in this project gets, and whether gh is signed in. Never returns
    # a token, only whether one is stored.
    return await _call(asyncio.to_thread(toolchain.read_project_toolchain, project_id))


@mutation_router.post("/tool-environment")
async def prepare_tool_environment():
    # Idempotent: starts the one-time packaged tool-environment build.
    status = await _call(tool_environment.start_tool_environment_preparation())
    return status.as_dict()


@router.get("/{project_id}/publish-status")
async def plugin_project_publish_status(project_id: str, fresh: bool = False):
    # Read-only: local git facts plus public GitHub reads; nothing is pushed.
    # `fresh=1` skips the cached GitHub answer (an explicit Refresh).
    return await _call(publish_status.get_publish_status(project_id, fresh=fresh))


@mutation_router.post("/{project_id}/create-repo")
async def create_plugin_project_repo(project_id: str, body: CreateRepoRequest, response: Response):
    # Runs `neko-plugin create-repo` (gh); on no gh the result carries manual steps.
    # 201 only when a repository was actually created; a `manual` or `failed`
    # outcome stays 200 so its structured body (status + log) still reaches the
    # UI instead of being turned into an error with no detail.
    result = await _call(repo_tasks.create_repository(project_id, private=body.private))
    if isinstance(result, dict) and result.get("status") == "created":
        response.status_code = 201
    return result


@mutation_router.post("/{project_id}/publish", status_code=202)
async def start_plugin_project_publish(project_id: str, body: PublishRequest):
    # Background task running `neko-plugin publish`; poll publish-task for progress.
    return await _call(publish_tasks.start_publish(project_id, body.mode))


@router.get("/{project_id}/publish-task")
async def latest_plugin_project_publish_task(project_id: str):
    return await _call(asyncio.to_thread(publish_tasks.latest_publish_task, project_id))


@mutation_router.post("/{project_id}/publish-task/{task_id}/cancel")
async def cancel_plugin_project_publish_task(project_id: str, task_id: str):
    return await _call(publish_tasks.cancel_publish(project_id, task_id))


class RemoveResponse(OkResponse):
    """What came of removing a project; for one a familiar project owns, what became of that project."""

    familiar_project: str | None = None
    # Archived when the last plugin bound to it is removed; else why not (``project_busy``, ...).
    familiar_project_archived: bool = False
    familiar_project_kept: str | None = None


def _familiar_owner(record: object) -> str | None:
    owner = getattr(record, "familiar_project", None)
    return owner.strip() if isinstance(owner, str) and owner.strip() else None


def _same_familiar(one: str, other: str) -> bool:
    # Compared as the task agent space compares project names: case folded, white space removed.
    return "".join(one.split()).casefold() == "".join(other.split()).casefold()


@token_router.delete("/{project_id}", response_model=RemoveResponse)
async def remove_plugin_project(project_id: str):
    # The familiar project it belongs to is archived with its last plugin (its experience is
    # kept; a commission that names it brings it back), through the console's own route.
    from plugin.server.infrastructure import authoring_project_store as store

    # Read as every other route here reads (``_call``): a store that cannot be read answers with its code.
    removed = next((item for item in await _call(asyncio.to_thread(store.list_records)) if item.project_id == project_id), None)
    owner = _familiar_owner(removed)
    await _call(service.remove_project(project_id))
    if owner is None:
        return RemoveResponse()
    # What is left once it is gone, read again: another removal may have come in meanwhile.
    try:
        left = await _call(asyncio.to_thread(store.list_records))
    except HTTPException:
        # Removed all the same: what is left cannot be told now, so the project is left as it is.
        return RemoveResponse(familiar_project=owner, familiar_project_kept="store_unreadable")
    if any((other := _familiar_owner(item)) is not None and _same_familiar(other, owner) for item in left):
        return RemoveResponse(familiar_project=owner, familiar_project_kept="other_plugins")
    from plugin.server.routes.console_proxy import archive_familiar_project

    archived, why = await archive_familiar_project(owner)
    return RemoveResponse(
        familiar_project=owner, familiar_project_archived=archived, familiar_project_kept=None if archived else why
    )


@router.get("/{project_id}/python-packages")
async def read_project_python_packages(project_id: str):
    return await _call(asyncio.to_thread(python_packages.read_packages, project_id))


@token_router.put("/{project_id}/python-packages/requirements")
async def save_project_python_requirements(project_id: str, body: PythonRequirementsRequest):
    return await _call(python_packages.save_project_requirements(
        project_id, body.requirements, body.revision
    ))


@token_router.post("/{project_id}/python-packages/tasks", status_code=202)
async def start_project_python_package_task(project_id: str, body: PythonPackageTaskRequest):
    return await _call(python_packages.start_task(project_id, body.operation, body.revision))


@router.get("/{project_id}/python-packages/tasks/{task_id}")
async def read_project_python_package_task(project_id: str, task_id: str):
    return await _call(asyncio.to_thread(python_packages.read_task, project_id, task_id))


@token_router.post("/{project_id}/python-packages/tasks/{task_id}/cancel")
async def cancel_project_python_package_task(project_id: str, task_id: str):
    return await _call(python_packages.cancel_task(project_id, task_id))


router.include_router(token_router)
router.include_router(mutation_router)
