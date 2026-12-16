"""Create the Obsidian side (folder, overview note, task notes) of a Todoist project."""

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath

from . import frontmatter
from .config import config as config_manager
from .database import db
from .task_notes import get_or_create_task_note, resolve_project_info
from .todoist_api import TodoistAPI, TodoistProject, TodoistTask

PROJECT_TEMPLATE = "templates/projects.md"
"""Vault-relative Obsidian template used for project overview notes."""

_FALLBACK_TEMPLATE = "---\ntags:\n  - Project\nfileClass: project\n---\n"
_TEMPLATER_TITLE = re.compile(r"<%\s*tp\.file\.title\s*%>")
_TEMPLATER_NOW = re.compile(r"""<%\s*tp\.date\.now\((["'])YYYY-MM-DD HH:mm:ss\1\)\s*%>""")


class ProjectSetupError(ValueError):
    """The project cannot be set up as asked; nothing has been changed."""


@dataclass(frozen=True)
class SetupPlan:
    """Everything a setup will do, worked out before anything is written."""

    project: TodoistProject
    folder: str
    client: str
    overview_path: Path
    overview_text: str
    tasks: list[TodoistTask]

    @property
    def mapping(self) -> dict[str, str]:
        return {"client": self.client, "folder": self.folder}


def find_project(name_or_id: str, projects: list[TodoistProject]) -> TodoistProject:
    """Find a project by exact ID, else by case-insensitive name.

    Raises:
        ProjectSetupError: no project matches, or several share the name.
    """
    for project in projects:
        if project.id == name_or_id:
            return project
    matches = [p for p in projects if p.name.casefold() == name_or_id.casefold()]
    if not matches:
        raise ProjectSetupError(
            f"No Todoist project named '{name_or_id}'. "
            "See 'taskbridge project list --source todoist'."
        )
    if len(matches) > 1:
        ids = "\n".join(f"   - {p.name} (ID: {p.id})" for p in matches)
        raise ProjectSetupError(
            f"Several Todoist projects are named '{name_or_id}'. Pass an ID instead:\n{ids}"
        )
    return matches[0]


def existing_folder(project: TodoistProject, projects: list[TodoistProject]) -> str | None:
    """The project's folder under '10 Projects': its own, else '<parent>/<name>', if present."""
    root = Path(config_manager.get_obsidian_vault_path()) / "10 Projects"
    parents = [p.name for p in projects if p.id == project.parent_id]
    for name in [project.name, *(f"{parent}/{project.name}" for parent in parents)]:
        folder = config_manager.project_folder(name)
        if (root / folder).is_dir():
            return folder
    return None


def unmapped_projects(projects: list[TodoistProject]) -> list[tuple[TodoistProject, str | None]]:
    """Projects with no saved mapping, each with its existing folder, if any.

    Inboxes are left out. Projects without a folder come first; otherwise order is kept.
    """
    mapped = config_manager.get_todoist_project_mappings()
    found = [
        (p, existing_folder(p, projects))
        for p in projects
        if p.id not in mapped and not p.is_inbox_project and not p.is_team_inbox
    ]
    return sorted(found, key=lambda item: item[1] is not None)


def render_overview(template: str, title: str, client: str, now: datetime) -> str:
    """Fill in a project template for a project called `title`.

    Only the Templater expressions for the file title and the current timestamp
    are supported, since Templater itself only runs inside Obsidian.

    Raises:
        ProjectSetupError: the template has other Templater code or bad frontmatter.
    """
    text = _TEMPLATER_TITLE.sub(lambda _: title, template)
    text = _TEMPLATER_NOW.sub(f"{now:%Y-%m-%d %H:%M:%S}", text)
    unsupported = re.search(r"<%.*", text)
    if unsupported:
        raise ProjectSetupError(
            f"{PROJECT_TEMPLATE} uses Templater code taskbridge can't run: {unsupported.group()}"
        )
    try:
        lines, body = frontmatter.split(text)
        lines = frontmatter.set_value(lines or [], "project", f"[[{title}]]")
        lines = frontmatter.set_value(lines, "client", client)
        frontmatter.load(lines)
    except frontmatter.FrontmatterError as e:
        raise ProjectSetupError(f"{PROJECT_TEMPLATE}: {e}") from e
    return frontmatter.join(lines, body)


def plan_setup(
    name_or_id: str,
    api: TodoistAPI,
    *,
    client: str | None = None,
    folder: str | None = None,
    include_tasks: bool = True,
) -> SetupPlan:
    """Work out what setting up a project involves, without changing anything.

    Args:
        name_or_id: Todoist project name or ID.
        api: Todoist client.
        client: Client name; defaults to the saved mapping, else the top-level parent project.
        folder: Folder under '10 Projects'; defaults to the saved mapping, else
            an existing folder for the project, else the project name.
        include_tasks: Whether open tasks without notes get one.

    Raises:
        ProjectSetupError: the project, folder or template can't be used.
    """
    projects = api.get_projects()
    project = find_project(name_or_id, projects)
    known_folder, known_client = resolve_project_info(project.id, api)
    is_evergreen = config_manager.project_folder(project.name) != project.name
    if project.id not in config_manager.get_todoist_project_mappings() and not is_evergreen:
        known_folder = existing_folder(project, projects) or known_folder
    folder = known_folder if folder is None else folder
    client = known_client if client is None else client

    folder_path = PurePosixPath(folder)
    if not folder_path.parts or folder_path.is_absolute() or ".." in folder_path.parts:
        raise ProjectSetupError(
            f"'{folder}' is not a folder inside '10 Projects'. Choose one with --folder."
        )

    vault = Path(config_manager.get_obsidian_vault_path())
    template = vault / PROJECT_TEMPLATE
    template_text = template.read_text() if template.exists() else _FALLBACK_TEMPLATE
    vault_folder = config_manager.project_folder(folder)
    title = PurePosixPath(vault_folder).name
    tasks = api.get_tasks(project_id=project.id) if include_tasks else []
    return SetupPlan(
        project=project,
        folder=folder,
        client=client,
        overview_path=vault / "10 Projects" / vault_folder / f"{title}.md",
        overview_text=render_overview(template_text, title, client, datetime.now()),
        tasks=[t for t in tasks if not db.get_todoist_note_by_task_id(t.id)],
    )


def apply_setup(plan: SetupPlan, api: TodoistAPI) -> list[tuple[TodoistTask, Exception]]:
    """Carry out a plan, leaving notes that already exist untouched.

    Returns:
        The tasks whose notes could not be created, with the reason. The others are done.
    """
    config_manager.create_project_directory(plan.folder)
    if not plan.overview_path.exists():
        plan.overview_path.write_text(plan.overview_text)
    if config_manager.get_todoist_project_mappings().get(plan.project.id) != plan.mapping:
        config_manager.set_todoist_project_mapping(plan.project.id, plan.client, plan.folder)

    failures: list[tuple[TodoistTask, Exception]] = []
    for task in plan.tasks:
        try:
            get_or_create_task_note(task.id, api)
        except Exception as e:  # one bad task must not stop the rest; the caller reports it
            failures.append((task, e))
    return failures
