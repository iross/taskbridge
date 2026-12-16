"""Archive projects in Todoist and Obsidian, matched up so one pick covers both sides."""

from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from .config import EVERGREEN, EVERGREEN_DIR
from .config import config as config_manager
from .project_setup import existing_folder
from .todoist_api import TodoistAPI, TodoistProject

ATTACHMENTS_DIR = "static"
"""Name of the per-project attachment folders, which are not projects themselves."""

PROTECTED_RULE = (
    f"Top-level Todoist projects and anything named with {EVERGREEN} are never archived."
)

SOURCES = ("all", "todoist", "obsidian")


class ProjectArchiveError(ValueError):
    """The projects cannot be archived as asked; nothing has been changed."""


@dataclass(frozen=True)
class ArchiveCandidate:
    """A project that can be archived: its Todoist project, its Obsidian folder, or both."""

    label: str
    project: TodoistProject | None = None
    folder: str | None = None
    subprojects: tuple[str, ...] = ()

    @property
    def where(self) -> str:
        sides = (("todoist", self.project), ("obsidian", self.folder))
        return "+".join(name for name, present in sides if present is not None)

    def matches(self, name: str) -> bool:
        names = {self.label, self.folder or self.label}
        if self.project:
            if self.project.id == name:
                return True
            names.add(self.project.name)
        return name.casefold() in {n.casefold() for n in names}


def _projects_root() -> Path:
    return Path(config_manager.get_obsidian_vault_path()) / "10 Projects"


def obsidian_folders() -> list[str]:
    """Folders under '10 Projects': every top-level one, and nested ones that hold notes."""
    root = _projects_root()
    folders = []
    for path in sorted(root.rglob("*/")):
        relative = path.relative_to(root)
        if not path.is_dir() or any(
            part.startswith(".") or part == ATTACHMENTS_DIR for part in relative.parts
        ):
            continue
        if len(relative.parts) == 1 or any(path.glob("*.md")):
            folders.append(relative.as_posix())
    return folders


def _project_folder(project: TodoistProject, projects: list[TodoistProject]) -> str | None:
    mapping = config_manager.get_todoist_project_mappings().get(project.id)
    if mapping:
        folder = config_manager.project_folder(mapping["folder"])
        if (_projects_root() / folder).is_dir():
            return folder
    return existing_folder(project, projects)


def _is_archived_leftover(folder: str) -> bool:
    """Whether a folder holds no files and '40 Archive' already has it (e.g. re-made by a sync)."""
    if not (_projects_root().parent / "40 Archive" / folder).is_dir():
        return False
    contents = (_projects_root() / folder).rglob("*")
    return all(path.is_dir() or path.name == ".DS_Store" for path in contents)


def _ancestors(project: TodoistProject, by_id: dict[str, TodoistProject]) -> list[TodoistProject]:
    chain: list[TodoistProject] = []
    parent = by_id.get(project.parent_id or "")
    while parent and parent not in chain:
        chain.append(parent)
        parent = by_id.get(parent.parent_id or "")
    return chain


def find_candidates(projects: list[TodoistProject], source: str = "all") -> list[ArchiveCandidate]:
    """Everything that can be archived: Todoist projects first, then Obsidian-only folders.

    Top-level Todoist projects and their folders are left out, and so is anything with 🌲
    in its own name or in something inside it that would be archived along with it. Things
    nested under a 🌲 project can be archived, but the folders directly in '11 🌲' are those
    projects themselves. Empty folders already in '40 Archive' are skipped.

    Args:
        projects: The active Todoist projects, needed for every source to know what is top level.
        source: "all", or "todoist" / "obsidian" to leave the other side alone.
    """
    by_id = {p.id: p for p in projects}
    candidates = []
    for project in projects:
        if project.is_inbox_project or project.is_team_inbox:
            continue
        path = [project, *_ancestors(project, by_id)]
        candidates.append(
            ArchiveCandidate(
                label="/".join(p.name for p in reversed(path)),
                project=project,
                folder=_project_folder(project, projects) if source != "todoist" else None,
                subprojects=tuple(p.name for p in projects if project in _ancestors(p, by_id)),
            )
        )
    folders = obsidian_folders() if source != "todoist" else []
    top_level = {c.folder for c in candidates if c.project and not c.project.parent_id}
    if source == "obsidian":
        candidates = []
    claimed = {c.folder for c in candidates}
    candidates += [ArchiveCandidate(label=f, folder=f) for f in folders if f not in claimed]
    allowed = [c for c in candidates if not _is_protected(c, top_level, folders)]
    current = [
        replace(c, folder=None) if c.folder and _is_archived_leftover(c.folder) else c
        for c in allowed
    ]
    return [c for c in current if c.project or c.folder]


def _is_protected(
    candidate: ArchiveCandidate, top_level: set[str | None], folders: list[str]
) -> bool:
    if candidate.project and not candidate.project.parent_id:
        return True
    names = list(candidate.subprojects)
    if candidate.project:
        names.append(candidate.project.name)
    if candidate.folder:
        path = PurePosixPath(candidate.folder)
        if candidate.folder in top_level or path.parent.name == EVERGREEN_DIR:
            return True
        names.append(PurePosixPath(candidate.folder).name)
        inside = f"{candidate.folder}/"
        names += [f.removeprefix(inside) for f in folders if f.startswith(inside)]
    return any(EVERGREEN in name for name in names)


def select_by_name(names: list[str], candidates: list[ArchiveCandidate]) -> list[ArchiveCandidate]:
    """Find candidates by Todoist ID, name or path, or by folder.

    Raises:
        ProjectArchiveError: a name matches nothing, or more than one project.
    """
    selected: list[ArchiveCandidate] = []
    for name in names:
        matches = [c for c in candidates if c.matches(name)]
        if not matches:
            raise ProjectArchiveError(
                f"No project to archive named '{name}'. {PROTECTED_RULE} "
                "Empty folders already in '40 Archive' are skipped."
            )
        if len(matches) > 1:
            options = "\n".join(
                f"   - {c.label} ({c.where}{f', ID: {c.project.id}' if c.project else ''})"
                for c in matches
            )
            raise ProjectArchiveError(
                f"'{name}' matches several projects. Pass a full path or ID instead:\n{options}"
            )
        if matches[0] not in selected:
            selected.append(matches[0])
    return selected


def plan_archive(selected: list[ArchiveCandidate]) -> list[ArchiveCandidate]:
    """Order the work and check it can be done, without changing anything.

    Sub-projects come before their parents. A folder inside (or the same as) another
    selected folder is dropped, because it moves along with that one.

    Raises:
        ProjectArchiveError: a folder of the same name is already in '40 Archive'.
    """
    folders = {c.folder for c in selected if c.folder}
    archive = Path(config_manager.get_obsidian_vault_path() or "") / "40 Archive"
    conflicts = []
    seen: set[str] = set()
    plan = []
    for candidate in sorted(selected, key=lambda c: -c.label.count("/")):
        folder = candidate.folder
        if folder:
            moves_with_parent = any(p.as_posix() in folders for p in PurePosixPath(folder).parents)
            if moves_with_parent or folder in seen:
                candidate = replace(candidate, folder=None)
            elif (archive / folder).exists():
                conflicts.append(folder)
            seen.add(folder)
        plan.append(candidate)
    if conflicts:
        raise ProjectArchiveError(
            f"Already in '40 Archive': {', '.join(conflicts)}. Rename or move those folders, "
            "or use --source todoist to leave Obsidian alone."
        )
    return [c for c in plan if c.project or c.folder]


def archive_candidate(candidate: ArchiveCandidate, api: TodoistAPI) -> None:
    """Archive one project, folder first so a failed move leaves Todoist untouched."""
    if candidate.folder:
        config_manager.archive_obsidian_project(candidate.folder)
    if candidate.project:
        api.archive_project(candidate.project.id)
