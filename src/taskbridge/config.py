"""Configuration management for TaskBridge."""

import os
import subprocess
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
import typer
import yaml

from taskbridge import frontmatter


@dataclass(frozen=True)
class TemplateKind:
    """A kind of saved tracking template (e.g. recurring meetings, ongoing items)."""

    config_key: str
    usage_key: str
    default_project: str
    tag: str
    noun: str


TASK_TEMPLATE = "templates/task.md"
"""Vault-relative Obsidian template whose frontmatter seeds new task notes."""

EVERGREEN = "🌲"
"""Prefix of ongoing projects, which never finish."""

EVERGREEN_DIR = "11 🌲"
"""Folder in '10 Projects' holding the evergreen projects, named there without the prefix."""

TEMPLATE_KINDS = {
    "meeting": TemplateKind(
        config_key="meetings",
        usage_key="meeting_usage",
        default_project="meetings",
        tag="meeting",
        noun="meeting",
    ),
    "ongoing": TemplateKind(
        config_key="ongoing",
        usage_key="ongoing_usage",
        default_project="ongoing",
        tag="ongoing",
        noun="ongoing item",
    ),
}


class Config:
    """Configuration management for TaskBridge."""

    def __init__(self, config_dir: Path | None = None):
        self.config_dir = config_dir or Path.home() / ".taskbridge"
        self.config_file = self.config_dir / "config.yaml"
        self._config_data: dict[str, Any] = {}
        self._loaded_mtime_ns: int | None = None
        self._load_config()

    def _file_mtime_ns(self) -> int | None:
        try:
            return self.config_file.stat().st_mtime_ns
        except FileNotFoundError:
            return None

    def _reload_if_changed(self) -> None:
        """Re-read the config file if another process (e.g. the CLI) wrote it since our last load.

        Long-running processes like the web UI would otherwise serve stale values and, on their
        next write, overwrite changes made elsewhere.
        """
        if self._file_mtime_ns() != self._loaded_mtime_ns:
            self._load_config()

    def _load_config(self) -> None:
        """Load configuration from file."""
        self._loaded_mtime_ns = self._file_mtime_ns()
        if self.config_file.exists():
            try:
                with open(self.config_file) as f:
                    self._config_data = yaml.safe_load(f) or {}
            except Exception as e:
                typer.echo(f"Error loading config: {e}")
                self._config_data = {}
        else:
            self._config_data = {}

    def _save_config(self) -> None:
        """Save configuration to file."""
        # Create config directory if it doesn't exist
        self.config_dir.mkdir(exist_ok=True)

        try:
            with open(self.config_file, "w") as f:
                yaml.safe_dump(self._config_data, f, default_flow_style=False)
        except Exception as e:
            typer.echo(f"Error saving config: {e}")

    def get(self, key: str, default: Any = None) -> Any:
        """Get configuration value."""
        self._reload_if_changed()
        return self._config_data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        """Set configuration value."""
        self._reload_if_changed()
        self._config_data[key] = value
        self._save_config()
        self._loaded_mtime_ns = self._file_mtime_ns()

    def get_todoist_token(self) -> str | None:
        """Get Todoist API token."""
        return self.get("todoist_token")

    def get_todoist_sync_label(self) -> str:
        """Get Todoist sync label for automatic note creation."""
        return self.get("todoist_sync_label", "@obsidian")

    def get_profiles(self) -> dict[str, dict]:
        """Get named profiles mapping profile name to {enabled_modules: [...]}."""
        return self.get("profiles", {})

    def get_default_profile(self) -> str | None:
        """Get the machine's default profile name, if configured."""
        return self.get("default_profile")

    def is_module_enabled(self, module_name: str, profile: str | None = None) -> bool:
        """Check whether a module is enabled for the given (or default) profile.

        Resolves the active profile as: explicit `profile` arg, else
        `default_profile`. If no profile resolves, or the resolved profile
        isn't defined, or the module isn't listed under it, the module is
        disabled - an unconfigured module never silently appears.
        """
        active_profile = profile or self.get_default_profile()
        if not active_profile:
            return False

        profile_config = self.get_profiles().get(active_profile)
        if not profile_config:
            return False

        return module_name in profile_config.get("enabled_modules", [])

    def _template_keys(self, kind: str) -> tuple[str, str]:
        if kind not in TEMPLATE_KINDS:
            raise ValueError(
                f"Unknown template kind '{kind}'; expected one of {sorted(TEMPLATE_KINDS)}"
            )
        spec = TEMPLATE_KINDS[kind]
        return spec.config_key, spec.usage_key

    def get_templates(self, kind: str) -> dict[str, dict]:
        """Get saved tracking templates (meetings or ongoing items) of one kind.

        Args:
            kind: "meeting" or "ongoing".

        Returns:
            Dict mapping alias to {description, project, client, tags}
        """
        key, _ = self._template_keys(kind)
        return self.get(key, {})

    def set_template(
        self,
        kind: str,
        alias: str,
        description: str,
        project: str = "",
        client: str = "",
        tags: list[str] | None = None,
    ) -> None:
        """Define or update a saved tracking template."""
        key, _ = self._template_keys(kind)
        templates = self.get_templates(kind)
        templates[alias] = {
            "description": description,
            "project": project,
            "client": client,
            "tags": tags or [],
        }
        self.set(key, templates)

    def delete_template(self, kind: str, alias: str) -> bool:
        """Remove a saved tracking template. Returns False if alias not found."""
        key, usage_key = self._template_keys(kind)
        templates = self.get_templates(kind)
        if alias not in templates:
            return False
        del templates[alias]
        self.set(key, templates)
        usage = self.get(usage_key, {})
        usage.pop(alias, None)
        self.set(usage_key, usage)
        return True

    def get_template_usage(self, kind: str) -> dict[str, int]:
        """Get selection counts for each template alias of one kind."""
        _, usage_key = self._template_keys(kind)
        return self.get(usage_key, {})

    def increment_template_usage(self, kind: str, alias: str) -> None:
        """Increment the selection count for a template alias."""
        _, usage_key = self._template_keys(kind)
        usage = self.get(usage_key, {})
        usage[alias] = usage.get(alias, 0) + 1
        self.set(usage_key, usage)

    def get_client_aliases(self) -> dict[str, str]:
        """Get client name aliases mapping variant → canonical.

        Keys are stored lowercase for case-insensitive lookup.
        """
        return self.get("client_aliases", {})

    def set_client_alias(self, variant: str, canonical: str) -> None:
        """Map a variant client name to its canonical form."""
        aliases = self.get_client_aliases()
        aliases[variant.lower()] = canonical
        self.set("client_aliases", aliases)

    def resolve_client_name(self, name: str) -> str:
        """Return canonical client name, falling back to the original if no alias exists."""
        return self.get_client_aliases().get(name.lower(), name)

    def get_project_aliases(self) -> dict[str, str]:
        """Get project name aliases mapping variant → canonical.

        Keys are stored lowercase for case-insensitive lookup.
        """
        return self.get("project_aliases", {})

    def set_project_alias(self, variant: str, canonical: str) -> None:
        """Map a variant project name to its canonical form."""
        aliases = self.get_project_aliases()
        aliases[variant.lower()] = canonical
        self.set("project_aliases", aliases)

    def resolve_project_name(self, name: str) -> str:
        """Return canonical project name, falling back to the original if no alias exists."""
        return self.get_project_aliases().get(name.lower(), name)

    def get_tag_colors(self) -> dict[str, str]:
        """Get tag → hex color overrides for pill rendering (keys lowercase)."""
        return self.get("tag_colors", {})

    def set_tag_color(self, tag: str, color: str) -> None:
        """Override the pill color for a tag ("#rrggbb")."""
        colors = self.get_tag_colors()
        colors[tag.lower()] = color
        self.set("tag_colors", colors)

    def remove_tag_color(self, tag: str) -> bool:
        """Remove a tag color override. Returns False if none existed."""
        colors = self.get_tag_colors()
        if tag.lower() not in colors:
            return False
        del colors[tag.lower()]
        self.set("tag_colors", colors)
        return True

    def get_todoist_project_mappings(self) -> dict[str, dict[str, str]]:
        """Get Todoist project to Obsidian folder mappings.

        Returns:
            Dict mapping project IDs to {client: str, folder: str}
        """
        return self.get("todoist_project_mappings", {})

    def set_todoist_project_mapping(self, project_id: str, client: str, folder: str) -> None:
        """Set mapping for a Todoist project to Obsidian folder."""
        mappings = self.get_todoist_project_mappings()
        mappings[project_id] = {"client": client, "folder": folder}
        self.set("todoist_project_mappings", mappings)

    def validate_todoist_token(self, token: str) -> bool:
        """Validate Todoist API token."""
        try:
            headers = {"Authorization": f"Bearer {token}"}
            response = requests.get(
                "https://api.todoist.com/api/v1/projects", headers=headers, timeout=10
            )
            return response.status_code == 200
        except Exception:
            return False

    def get_gcal_credentials_path(self) -> str | None:
        """Get path to Google Calendar OAuth2 credentials JSON file."""
        return self.get("gcal_credentials_path")

    def get_gcal_token_path(self) -> str:
        """Get path where the cached Google OAuth2 token is stored."""
        return str(self.config_dir / "gcal_token.json")

    def get_gcal_calendar_id(self) -> str:
        """Get the Google Calendar ID to use (default: primary)."""
        return self.get("gcal_calendar_id", "primary")

    def set_gcal_config(self, credentials_path: str, calendar_id: str = "primary") -> None:
        """Save Google Calendar configuration."""
        creds_path = Path(credentials_path).expanduser()
        if not creds_path.exists():
            raise ValueError(f"Credentials file not found: {creds_path}")
        self.set("gcal_credentials_path", str(creds_path))
        self.set("gcal_calendar_id", calendar_id)

    def get_jira_base_url(self) -> str | None:
        """Get Jira Cloud base URL (e.g. https://company.atlassian.net)."""
        return self.get("jira_base_url")

    def get_jira_email(self) -> str | None:
        """Get Jira account email used for API auth."""
        return self.get("jira_email")

    def get_jira_api_token(self) -> str | None:
        """Get Jira API token."""
        return self.get("jira_api_token")

    def get_jira_project_filter(self) -> list[str]:
        """Get optional list of Jira project keys to restrict sync."""
        return self.get("jira_project_filter", [])

    def set_jira_config(
        self,
        base_url: str,
        email: str,
        api_token: str,
        project_filter: list[str] | None = None,
    ) -> None:
        """Save Jira connection configuration."""
        self.set("jira_base_url", base_url.rstrip("/"))
        self.set("jira_email", email)
        self.set("jira_api_token", api_token)
        self.set("jira_project_filter", project_filter or [])

    def validate_jira_credentials(self, base_url: str, email: str, api_token: str) -> bool:
        """Return True if the Jira credentials authenticate successfully."""
        try:
            response = requests.get(
                f"{base_url.rstrip('/')}/rest/api/3/myself",
                auth=(email, api_token),
                headers={"Accept": "application/json"},
                timeout=10,
            )
            return response.status_code == 200
        except Exception:
            return False

    def get_todo_txt_path(self) -> str | None:
        """Get path to the todo.txt file for automatic sync."""
        return self.get("todo_txt_path")

    def set_todo_txt_path(self, path: str | None) -> None:
        """Set path to the todo.txt file for automatic sync."""
        self.set("todo_txt_path", path)

    def get_obsidian_vault_path(self) -> str | os.PathLike[str]:
        """Get Obsidian vault path."""
        return self.get("obsidian_vault_path")

    def get_obsidian_vault_name(self) -> str | None:
        """Get Obsidian vault name."""
        return self.get("obsidian_vault_name", "obsidian")

    def set_obsidian_config(self, vault_path: str, vault_name: str = "obsidian") -> None:
        """Set Obsidian vault configuration."""
        # Validate the vault path exists
        vault_path_obj = Path(vault_path).expanduser()
        if not vault_path_obj.exists():
            raise ValueError(f"Vault path does not exist: {vault_path}")
        if not vault_path_obj.is_dir():
            raise ValueError(f"Vault path is not a directory: {vault_path}")

        self.set("obsidian_vault_path", str(vault_path_obj))
        self.set("obsidian_vault_name", vault_name)

    def get_obsidian_projects(self) -> list[str]:
        """Get list of existing Obsidian projects by scanning the vault."""
        vault_path = self.get_obsidian_vault_path()
        if not vault_path:
            return []

        projects_dir = Path(vault_path) / "10 Projects"
        if not projects_dir.exists():
            return []

        # Get all subdirectories (excluding hidden ones)
        projects = []
        for item in projects_dir.iterdir():
            if item.is_dir() and not item.name.startswith("."):
                projects.append(item.name)

        return sorted(projects)

    def archive_obsidian_project(self, project_name: str) -> bool:
        """Archive an Obsidian project by moving it to the Archive directory."""
        vault_path = self.get_obsidian_vault_path()
        if not vault_path:
            raise ValueError("Obsidian vault path not configured")

        projects_dir = Path(vault_path) / "10 Projects"
        archive_dir = Path(vault_path) / "40 Archive"

        source_path = projects_dir / project_name
        dest_path = archive_dir / project_name

        # Check if source exists
        if not source_path.exists():
            raise ValueError(f"Project '{project_name}' does not exist")

        if not source_path.is_dir():
            raise ValueError(f"'{project_name}' is not a directory")

        # Create archive directory if it doesn't exist
        dest_path.parent.mkdir(parents=True, exist_ok=True)

        # Check if destination already exists
        if dest_path.exists():
            raise ValueError(f"Project '{project_name}' already exists in archive")

        # Move the directory
        import shutil

        shutil.move(str(source_path), str(dest_path))

        return True

    def project_folder(self, project_name: str) -> str:
        """A project's folder relative to '10 Projects': '🌲 X' lives in '11 🌲/X'."""
        bare_name = project_name.removeprefix(EVERGREEN).strip()
        if project_name.startswith(EVERGREEN) and bare_name:
            return f"{EVERGREEN_DIR}/{bare_name}"
        return project_name

    def create_project_directory(self, project_name: str) -> Path:
        """Create a project directory in the Obsidian vault."""
        vault_path = self.get_obsidian_vault_path()
        if not vault_path:
            raise ValueError("Obsidian vault path not configured")

        projects_dir = Path(vault_path) / "10 Projects"
        project_dir = projects_dir / self.project_folder(project_name)

        # Create directories if they don't exist
        project_dir.mkdir(parents=True, exist_ok=True)

        return project_dir

    def task_note_path(self, project_name: str, task_title: str) -> Path:
        """Where create_task_note puts a task's note, without creating anything."""
        vault_path = self.get_obsidian_vault_path()
        if not vault_path:
            raise ValueError("Obsidian vault path not configured")
        safe_title = "".join(c for c in task_title if c.isalnum() or c in (" ", "-", "_")).rstrip()
        folder = self.project_folder(project_name)
        return Path(vault_path) / "10 Projects" / folder / f"{safe_title}.md"

    def create_task_note(
        self,
        project_name: str,
        task_title: str,
        client: str = "",
        status: str = "backlog",
        tags: list | None = None,
    ) -> Path:
        """Create a task note whose frontmatter builds on the vault's task template.

        Fixed keys (fileClass, obsidianEditingMode, ...) are copied verbatim from
        TASK_TEMPLATE's frontmatter; the Templater script body is not. An existing
        note is left untouched.

        Raises:
            ValueError: If the vault isn't configured or the template's frontmatter is malformed.
        """
        self.create_project_directory(project_name)
        note_path = self.task_note_path(project_name, task_title)
        if note_path.exists():
            return note_path

        lines = self._task_template_frontmatter()
        computed = {
            "project": f"[[{self.project_folder(project_name).split('/')[-1]}]]",
            "status": status,
            "client": client,
            "due": "",
        }
        for key, value in computed.items():
            lines = frontmatter.set_value(lines, key, value)
        lines = frontmatter.set_list(lines, "tags", list(tags or []))
        note_path.write_text(frontmatter.join(lines, "\n"))
        return note_path

    def _task_template_frontmatter(self) -> list[str]:
        template = Path(self.get_obsidian_vault_path()) / TASK_TEMPLATE
        if not template.exists():
            return ["fileClass: task"]
        try:
            lines, _ = frontmatter.split(template.read_text())
            if lines is not None:
                frontmatter.load(lines)
        except frontmatter.FrontmatterError as e:
            raise ValueError(f"Task template {template} has malformed frontmatter: {e}") from e
        return lines or ["fileClass: task"]

    def generate_obsidian_url(self, project_name: str, file_name: str) -> str:
        """Generate Obsidian URL for opening a specific file."""
        folder = self.project_folder(project_name)
        return self.generate_obsidian_file_url(f"10 Projects/{folder}/{file_name}")

    def generate_obsidian_file_url(self, vault_relative_path: str) -> str:
        """Generate Obsidian URL for a file given a path relative to the vault root."""
        vault_name = self.get_obsidian_vault_name()
        encoded_path = urllib.parse.quote(vault_relative_path)
        return f"obsidian://open?vault={vault_name}&file={encoded_path}"

    def get_inbox_folders(self) -> list[dict[str, str]]:
        """Get configured vault folders for the unified inbox report (ADR-002).

        Returns:
            List of {label, path} dicts; path is relative to the vault root.
        """
        return self.get("inbox_folders", [])

    def open_obsidian_note(self, project_name: str, file_name: str) -> bool:
        """Open an Obsidian note using the obsidian:// URL scheme."""
        url = self.generate_obsidian_url(project_name, file_name)

        try:
            # Use subprocess to open the URL with the default handler
            subprocess.run(["open", url], check=True)
            return True
        except subprocess.CalledProcessError:
            return False
        except FileNotFoundError:
            # 'open' command not available (not on macOS)
            try:
                # Try with xdg-open (Linux)
                subprocess.run(["xdg-open", url], check=True)
                return True
            except (subprocess.CalledProcessError, FileNotFoundError):
                return False


# Global config instance
config = Config()
