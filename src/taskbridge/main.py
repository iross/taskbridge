"""Main CLI entry point for TaskBridge."""

import re
import subprocess
import urllib.parse
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import requests
import typer
from typer.core import TyperCommand

from . import backlog, backlog_archive, inbox
from .bartib_integration import BartibIntegration
from .cleanup import DEFAULT_THRESHOLD as DEFAULT_SIMILARITY_THRESHOLD
from .cleanup import cluster_similar_names
from .config import TEMPLATE_KINDS
from .config import config as config_manager
from .database import TaskTimeTracking, TodoistNoteMapping, db, is_real_todoist_task_id
from .project_archive import SOURCES as ARCHIVE_SOURCES
from .project_archive import (
    ArchiveCandidate,
    ProjectArchiveError,
    archive_candidate,
    find_candidates,
    obsidian_folders,
    plan_archive,
    select_by_name,
)
from .project_setup import (
    ProjectSetupError,
    SetupPlan,
    apply_setup,
    plan_setup,
    unmapped_projects,
)
from .provenance import RepoHistory
from .task_notes import ensure_day_heading, resolve_project_info
from .todoist_api import TodoistAPI, TodoistProject, TodoistTask

# Main app
app = typer.Typer(
    name="taskbridge",
    help="TaskBridge - Todoist and Obsidian integration",
    add_completion=False,
)

# Command groups
config_app = typer.Typer(help="Configuration commands")
task_app = typer.Typer(help="Task management commands")
project_app = typer.Typer(help="Project management commands")
map_app = typer.Typer(help="Task-to-note mapping commands")
sync_app = typer.Typer(help="Synchronization commands")
time_app = typer.Typer(help="Time tracking commands")
meeting_app = typer.Typer(help="Meeting time tracking commands")
ongoing_app = typer.Typer(help="Ongoing work (email, catchup, ...) time tracking commands")
export_app = typer.Typer(help="Export commands")
inbox_app = typer.Typer(help="Unified inbox commands")
backlog_app = typer.Typer(help="backlog.md task commands")

app.add_typer(config_app, name="config")
app.add_typer(task_app, name="task")
app.add_typer(project_app, name="project")
app.add_typer(map_app, name="map")
app.add_typer(sync_app, name="sync")
app.add_typer(time_app, name="time")
app.add_typer(meeting_app, name="meeting")
app.add_typer(ongoing_app, name="ongoing")
app.add_typer(export_app, name="export")
app.add_typer(inbox_app, name="inbox")
app.add_typer(backlog_app, name="backlog")


# ============================================================================
# CONFIG COMMANDS
# ============================================================================


@config_app.command("todoist")
def config_todoist():
    """Configure Todoist integration settings."""
    typer.echo("Todoist Configuration")
    typer.echo("=" * 30)

    # 1. Get and validate API token
    current_token = config_manager.get_todoist_token()
    if current_token:
        typer.echo(f"Current token: {current_token[:8]}...")
        if not typer.confirm("Update Todoist token?"):
            token = current_token
        else:
            token = typer.prompt("Enter Todoist API token")
    else:
        typer.echo("Get your token from: https://todoist.com/app/settings/integrations/developer")
        token = typer.prompt("Enter Todoist API token")

    # Validate token
    if not config_manager.validate_todoist_token(token):
        typer.echo("❌ Invalid token")
        raise typer.Exit(1) from None

    config_manager.set("todoist_token", token)
    typer.echo("✅ Token validated and saved")

    # 2. Configure sync label
    current_label = config_manager.get_todoist_sync_label()
    typer.echo(f"\nCurrent sync label: {current_label}")
    typer.echo("Tasks with this label will trigger Obsidian note creation")

    if typer.confirm("Update sync label?"):
        label = typer.prompt("Enter sync label", default="@obsidian")
        config_manager.set("todoist_sync_label", label)

    # 3. Configure project mappings
    if typer.confirm("\nConfigure project → folder mappings?"):
        try:
            api = TodoistAPI(token)
            projects = api.get_projects()

            typer.echo(f"\nFound {len(projects)} Todoist projects:")
            for i, proj in enumerate(projects, 1):
                typer.echo(f"{i}. {proj.name} (ID: {proj.id})")

            while typer.confirm("\nAdd project mapping?"):
                project_num = typer.prompt("Select project number", type=int)
                if 1 <= project_num <= len(projects):
                    project = projects[project_num - 1]

                    client_name = typer.prompt(f"Client name for '{project.name}'", default="")
                    folder_name = typer.prompt("Obsidian folder name", default=project.name)

                    config_manager.set_todoist_project_mapping(project.id, client_name, folder_name)
                    typer.echo(f"✅ Mapped {project.name} → {folder_name}")
                else:
                    typer.echo("Invalid selection")
        except Exception as e:
            typer.echo(f"⚠️  Error fetching projects: {e}")

    typer.echo("\n✅ Todoist configuration complete!")


@config_app.command("obsidian")
def config_obsidian():
    """Configure Obsidian vault settings."""
    typer.echo("Obsidian Vault Configuration")
    typer.echo("=" * 30)

    current_vault_path = config_manager.get_obsidian_vault_path()
    current_vault_name = config_manager.get_obsidian_vault_name()

    if current_vault_path:
        typer.echo(f"Current vault path: {current_vault_path}")
        typer.echo(f"Current vault name: {current_vault_name}")
        if not typer.confirm("Update Obsidian configuration?"):
            return

    vault_path = typer.prompt("Enter Obsidian vault path", default="/Users/iross/obsidian/obsidian")
    vault_name = typer.prompt("Enter Obsidian vault name", default="obsidian")

    try:
        config_manager.set_obsidian_config(vault_path, vault_name)
        typer.echo("✅ Obsidian configuration saved")
    except ValueError as e:
        typer.echo(f"❌ {e}")
        raise typer.Exit(1) from None


@config_app.command("gcal")
def config_gcal():
    """Configure Google Calendar integration for time-gap filling."""
    typer.echo("Google Calendar Configuration")
    typer.echo("=" * 30)
    typer.echo(
        "You need a credentials.json file from Google Cloud Console.\n"
        "  1. Go to console.cloud.google.com → APIs & Services → Credentials\n"
        "  2. Create an OAuth 2.0 Client ID (Desktop app)\n"
        "  3. Download the JSON and note its path\n"
        "  4. Enable the Google Calendar API in your project\n"
    )

    current_path = config_manager.get_gcal_credentials_path()
    if current_path:
        typer.echo(f"Current credentials: {current_path}")
        if not typer.confirm("Update credentials path?"):
            credentials_path = current_path
        else:
            credentials_path = typer.prompt("Path to credentials.json")
    else:
        credentials_path = typer.prompt("Path to credentials.json")

    current_cal = config_manager.get_gcal_calendar_id()
    calendar_id = typer.prompt("Calendar ID", default=current_cal)

    try:
        config_manager.set_gcal_config(credentials_path, calendar_id)
    except ValueError as e:
        typer.echo(f"❌ {e}")
        raise typer.Exit(1) from None

    typer.echo("\nTesting authentication (browser will open for first-time auth)...")
    try:
        from taskbridge.gcal_integration import GoogleCalendarClient

        creds_path = config_manager.get_gcal_credentials_path()
        assert creds_path is not None  # set just above
        client = GoogleCalendarClient(
            credentials_path=creds_path,
            token_path=config_manager.get_gcal_token_path(),
        )
        client.authenticate()
        typer.echo("✅ Google Calendar configured and authenticated")
    except Exception as e:
        typer.echo(f"❌ Authentication failed: {e}")
        raise typer.Exit(1) from None


@config_app.command("jira")
def config_jira():
    """Configure Jira Cloud integration settings."""
    typer.echo("Jira Configuration")
    typer.echo("=" * 30)
    typer.echo(
        "You need a Jira API token.\n"
        "  1. Go to https://id.atlassian.com/manage-profile/security/api-tokens\n"
        "  2. Create a token and copy it\n"
    )

    current_url = config_manager.get_jira_base_url()
    if current_url:
        typer.echo(f"Current base URL: {current_url}")
        if not typer.confirm("Update Jira configuration?"):
            return

    base_url = typer.prompt(
        "Jira base URL (e.g. https://company.atlassian.net)",
        default=current_url or "",
    )
    email = typer.prompt(
        "Atlassian account email",
        default=config_manager.get_jira_email() or "",
    )
    api_token = typer.prompt("Jira API token", hide_input=True)

    typer.echo("\nValidating credentials...")
    if not config_manager.validate_jira_credentials(base_url, email, api_token):
        typer.echo("❌ Could not authenticate. Check the URL, email, and token.")
        raise typer.Exit(1) from None

    current_filter = config_manager.get_jira_project_filter()
    filter_str = typer.prompt(
        "Project key filter (comma-separated, e.g. PROJ,OPS) — leave blank for all",
        default=",".join(current_filter) if current_filter else "",
    )
    project_filter = [k.strip().upper() for k in filter_str.split(",") if k.strip()]

    config_manager.set_jira_config(base_url, email, api_token, project_filter)
    typer.echo("✅ Jira configuration saved")
    if project_filter:
        typer.echo(f"   Project filter: {', '.join(project_filter)}")
    else:
        typer.echo("   No project filter — all assigned issues will be synced")


@config_app.command("todo-txt")
def config_todo_txt():
    """Configure the todo.txt file path for automatic sync."""
    current = config_manager.get_todo_txt_path()
    if current:
        typer.echo(f"Current todo.txt path: {current}")
        if not typer.confirm("Update path?"):
            return
    path = typer.prompt("Path for todo.txt file (leave empty to disable)", default="")
    if not path:
        config_manager.set_todo_txt_path(None)
        typer.echo("✅ todo.txt sync disabled")
        return
    resolved = str(Path(path).expanduser())
    if not Path(resolved).parent.exists():
        typer.echo(f"❌ Directory does not exist: {Path(resolved).parent}")
        raise typer.Exit(1) from None
    config_manager.set_todo_txt_path(resolved)
    typer.echo(f"✅ todo.txt path set to: {resolved}")


@config_app.command("client-alias")
def config_client_alias(
    variant: str | None = typer.Argument(None, help="Variant name to alias (e.g. 'path')"),
    canonical: str | None = typer.Argument(None, help="Canonical display name (e.g. 'PATh')"),
):
    """Set or list client name aliases for report normalization."""
    if variant is None:
        aliases = config_manager.get_client_aliases()
        if not aliases:
            typer.echo("No client aliases configured.")
            typer.echo("  Usage: taskbridge config client-alias <variant> <canonical>")
            return
        typer.echo("Client aliases:")
        for v, c in sorted(aliases.items()):
            typer.echo(f"  {v} → {c}")
        return

    if canonical is None:
        typer.echo("❌ Provide both variant and canonical name.")
        raise typer.Exit(1) from None

    config_manager.set_client_alias(variant, canonical)
    typer.echo(f"✅ {variant.lower()} → {canonical}")


@config_app.command("project-alias")
def config_project_alias(
    variant: str | None = typer.Argument(None, help="Variant name to alias (e.g. 'nairr-pilot')"),
    canonical: str | None = typer.Argument(None, help="Canonical form (e.g. 'NAIRR-Pilot')"),
):
    """Set or list project name aliases for report normalization."""
    if variant is None:
        aliases = config_manager.get_project_aliases()
        if not aliases:
            typer.echo("No project aliases configured.")
            typer.echo("  Usage: taskbridge config project-alias <variant> <canonical>")
            return
        typer.echo("Project aliases:")
        for v, c in sorted(aliases.items()):
            typer.echo(f"  {v} → {c}")
        return

    if canonical is None:
        typer.echo("❌ Provide both variant and canonical name.")
        raise typer.Exit(1) from None

    config_manager.set_project_alias(variant, canonical)
    typer.echo(f"✅ {variant.lower()} → {canonical}")


@config_app.command("tag-color")
def config_tag_color(
    tag: str | None = typer.Argument(None, help="Tag name (e.g. 'meeting')"),
    color: str | None = typer.Argument(None, help="Hex color (e.g. '#5c7cfa')"),
    remove: bool = typer.Option(False, "--remove", help="Remove the override for TAG"),
):
    """Set, list, or remove tag pill color overrides (auto-assigned when unset)."""
    if tag is None:
        overrides = config_manager.get_tag_colors()
        if not overrides:
            typer.echo("No tag colors configured — pill colors are auto-assigned.")
            typer.echo("  Usage: taskbridge config tag-color <tag> '#rrggbb'")
            return
        typer.echo("Tag colors:")
        for t in sorted(overrides):
            typer.echo(f"  {format_tag_pill(t)}  {overrides[t]}")
        return

    if remove:
        if config_manager.remove_tag_color(tag):
            typer.echo(f"✅ Removed override for '{tag.lower()}' — color is auto-assigned again")
        else:
            typer.echo(f"❌ No color override for '{tag.lower()}'")
            raise typer.Exit(1) from None
        return

    if color is None:
        typer.echo("❌ Provide a hex color, e.g.: taskbridge config tag-color meeting '#5c7cfa'")
        raise typer.Exit(1) from None

    if not HEX_COLOR_RE.match(color):
        typer.echo(f"❌ Invalid color {color!r} — expected #rrggbb (e.g. '#5c7cfa')")
        raise typer.Exit(1) from None

    config_manager.set_tag_color(tag, color)
    typer.echo(f"✅ {format_tag_pill(tag.lower())} → {color}")


# ============================================================================
# INBOX COMMANDS
# ============================================================================


@inbox_app.command("report")
def inbox_report(
    profile: str | None = typer.Option(
        None, "--profile", help="Preview a specific profile instead of the machine default"
    ),
):
    """Report outstanding items across every inbox source enabled for the active profile."""
    if not inbox.enabled_modules(config_manager, profile):
        typer.echo("No inbox sources configured or enabled for this profile.")
        return

    items = inbox.scan_all(config_manager, profile)
    if not items:
        typer.echo("📥 Inbox zero — nothing outstanding.")
        return

    typer.echo("📥 Inbox Report")
    typer.echo("=" * 60)
    for label, count, oldest_age_days in inbox.group_by_label(items):
        typer.echo(f"{label}: {count} item(s), oldest {oldest_age_days:.1f}d")

    typer.echo()
    for i, item in enumerate(items, 1):
        typer.echo(f"{i}. [{item.label}] {item.description} ({item.age_days:.1f}d)")


@inbox_app.command("open")
def inbox_open(
    index: int = typer.Argument(..., help="1-based index from `inbox report`"),
    profile: str | None = typer.Option(
        None, "--profile", help="Preview a specific profile instead of the machine default"
    ),
):
    """Launch a specific inbox report item in its native app."""
    items = inbox.scan_all(config_manager, profile)
    if not items:
        typer.echo("❌ No inbox items currently reported.")
        raise typer.Exit(1) from None

    if index < 1 or index > len(items):
        typer.echo(f"❌ Index {index} out of range (1-{len(items)}).")
        raise typer.Exit(1) from None

    item = items[index - 1]
    try:
        subprocess.run(["open", item.uri], check=True)
        typer.echo(f"Opened: {item.description}")
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        typer.echo(f"❌ Failed to open item: {e}")
        raise typer.Exit(1) from None


# ============================================================================
# TASK COMMANDS
# ============================================================================


@task_app.command("list")
def task_list(
    project: str | None = typer.Option(
        None, "--project", "-p", help="Filter by project ID or name"
    ),
    label: str | None = typer.Option(None, "--label", "-l", help="Filter by label"),
    filter_query: str | None = typer.Option(None, "--filter", "-f", help="Todoist filter query"),
    limit: int = typer.Option(20, "--limit", help="Maximum tasks to display"),
    include_done: bool = typer.Option(False, "--include-done", help="Include completed tasks"),
    without_notes: bool = typer.Option(
        False, "--without-notes", help="Only show tasks without notes"
    ),
):
    """List Todoist tasks with their IDs and details."""
    if not config_manager.get_todoist_token():
        typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.")
        raise typer.Exit(1) from None

    try:
        api = TodoistAPI()

        # If project is provided as name, try to find ID
        actual_project_id = project
        if project and not project.isdigit():
            projects = api.get_projects()
            matching = [p for p in projects if p.name.lower() == project.lower()]
            if matching:
                actual_project_id = matching[0].id
                typer.echo(f"📁 Using project: {matching[0].name} (ID: {actual_project_id})")
            else:
                typer.echo(f"⚠️  Project '{project}' not found, searching all projects...")
                actual_project_id = None

        # Fetch tasks
        typer.echo("🔍 Fetching Todoist tasks...")
        all_tasks = api.get_tasks(
            project_id=actual_project_id, label=label, filter_query=filter_query
        )

        # Filter by completion status
        tasks = [t for t in all_tasks if not t.is_completed] if not include_done else all_tasks

        # Filter by notes if requested
        if without_notes:
            tasks_with_notes = []
            for task in tasks:
                existing_note = db.get_todoist_note_by_task_id(task.id)
                if existing_note is None:
                    tasks_with_notes.append(task)
            tasks = tasks_with_notes

        # Apply limit
        tasks = tasks[:limit]

        if not tasks:
            typer.echo("No tasks found.")
            return

        typer.echo(f"\nFound {len(tasks)} task(s):")
        typer.echo("=" * 80)

        # Cache projects to avoid repeated API calls
        project_cache = {}

        # Get mappings to show note status
        mappings = db.get_all_todoist_mappings()
        mappings_dict = {m.todoist_task_id: m for m in mappings}

        for i, task in enumerate(tasks, 1):
            typer.echo(f"\n{i}. {task.content}")
            typer.echo(f"   ID: {task.id}")

            # Show description if available
            if task.description:
                desc = (
                    task.description[:80] + "..."
                    if len(task.description) > 80
                    else task.description
                )
                typer.echo(f"   Description: {desc}")

            # Show project
            if task.project_id:
                if task.project_id not in project_cache:
                    project_obj = api.get_project(task.project_id)
                    project_cache[task.project_id] = project_obj.name if project_obj else "Unknown"
                typer.echo(f"   📁 Project: {project_cache[task.project_id]}")

            # Show labels
            if task.labels:
                typer.echo(f"   🏷️  Labels: {format_tag_pills(task.labels)}")

            # Show priority
            if task.priority > 1:
                priority_map = {4: "High", 3: "Medium", 2: "Low"}
                typer.echo(f"   ⚡ Priority: {priority_map.get(task.priority, 'Normal')}")

            # Show due date
            if task.due:
                due_date = task.due.get("date", "")
                if due_date:
                    typer.echo(f"   📅 Due: {due_date}")

            # Show completion status
            if task.is_completed:
                typer.echo("   ✅ Status: Completed")

            # Show mapping status
            if task.id in mappings_dict:
                note_name = Path(mappings_dict[task.id].note_path).name
                typer.echo(f"   📝 Note: {note_name}")
            else:
                typer.echo("   📝 Note: (none)")

            typer.echo(f"   🔗 URL: {task.url}")

        if len(all_tasks) > limit:
            typer.echo(
                f"\n... showing {limit} of {len(all_tasks)} tasks. Use --limit to show more."
            )

    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


@task_app.command("labels")
def task_labels():
    """List all Todoist labels."""
    if not config_manager.get_todoist_token():
        typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.")
        raise typer.Exit(1) from None

    try:
        api = TodoistAPI()
        labels = api.get_labels()

        if not labels:
            typer.echo("No labels found.")
            return

        labels.sort(key=lambda label: label.name.lower())

        typer.echo(f"Found {len(labels)} label(s):")
        for label in labels:
            star = " ⭐" if label.is_favorite else ""
            typer.echo(f"  {format_tag_pill(label.name)}{star}")

    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


@task_app.command("show")
def task_show(task_id: str):
    """Show task details and mapping information."""
    if not config_manager.get_todoist_token():
        typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.")
        raise typer.Exit(1) from None

    try:
        api = TodoistAPI()

        # Get mapping from database
        mapping = db.get_todoist_note_by_task_id(task_id)
        if not mapping:
            typer.echo(f"❌ No mapping found for task ID: {task_id}")
            typer.echo("   This task may not have an Obsidian note yet.")
            typer.echo(f"   Use 'taskbridge task note {task_id}' to create one.")
            raise typer.Exit(1) from None

        # Get current task info from Todoist
        task = api.get_task(task_id)

        typer.echo("\n" + "=" * 70)
        typer.echo("📋 Task Mapping Details")
        typer.echo("=" * 70)

        if task:
            typer.echo("\n📝 Todoist Task:")
            typer.echo(f"   Title: {task.content}")
            typer.echo(f"   Task ID: {task.id}")

            project = api.get_project(task.project_id)
            project_name = project.name if project else "Unknown"
            typer.echo(f"   Current Project: {project_name} (ID: {task.project_id})")

            if task.labels:
                typer.echo(f"   Labels: {format_tag_pills(task.labels)}")
        else:
            typer.echo("\n⚠️  Task not found in Todoist (may be deleted)")
            typer.echo(f"   Task ID: {task_id}")

        typer.echo("\n📖 Obsidian Note:")
        typer.echo(f"   Path: {mapping.note_path}")
        typer.echo(f"   URL: {mapping.obsidian_url}")

        # Check if file exists
        note_exists = Path(mapping.note_path).exists()
        typer.echo(f"   Exists: {'✅ Yes' if note_exists else '❌ No (deleted)'}")

        typer.echo("\n🗄️  Database Mapping:")
        typer.echo(f"   Mapped Project ID: {mapping.todoist_project_id}")
        typer.echo(f"   Created: {mapping.created_at}")
        typer.echo(f"   Updated: {mapping.updated_at}")

        # Show if there's a mismatch
        if task and task.project_id != mapping.todoist_project_id:
            typer.echo("\n⚠️  WARNING: Project mismatch detected!")
            typer.echo(f"   Todoist project: {task.project_id}")
            typer.echo(f"   Mapped project: {mapping.todoist_project_id}")
            typer.echo(f"   Use 'taskbridge map update {task_id}' to sync")

        if not note_exists:
            typer.echo("\n⚠️  WARNING: Note file doesn't exist!")
            typer.echo(f"   Use 'taskbridge task note {task_id}' to recreate it")

        typer.echo()

    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


@task_app.command("done")
def task_done(
    task_id: str,
    archive_note: bool = typer.Option(
        True, "--archive-note/--no-archive-note", help="Move note to archive"
    ),
):
    """Mark a task as complete in Todoist and update the Obsidian note."""
    if not config_manager.get_todoist_token():
        typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.")
        raise typer.Exit(1) from None

    try:
        api = TodoistAPI()

        # Get task details before completing
        task = api.get_task(task_id)
        if not task:
            typer.echo(f"❌ Task {task_id} not found in Todoist")
            raise typer.Exit(1) from None

        typer.echo(f"Task: {task.content}")

        # Check if already completed
        if task.is_completed:
            typer.echo("⚠️  Task is already completed in Todoist")
        else:
            # Mark task as complete in Todoist
            typer.echo("\n✓ Marking task as complete in Todoist...")
            if api.close_task(task_id):
                typer.echo("✅ Task marked as complete in Todoist")
            else:
                typer.echo("❌ Failed to mark task as complete in Todoist")
                raise typer.Exit(1) from None

        # Stop time tracking if active for this task
        try:
            tracking = db.get_tracking_by_task_id(task_id)
            if tracking and not tracking.stopped_at:
                typer.echo("\n⏱️  Stopping time tracking...")
                success, duration = stop_tracking_internal(tracking)
                if success and duration > 0:
                    typer.echo(f"✅ Tracked {format_duration(duration)}")
        except Exception as e:
            typer.echo(f"⚠️  Warning: Could not stop time tracking: {e}")

        # Update Obsidian note if it exists
        mapping = db.get_todoist_note_by_task_id(task_id)
        if mapping:
            note_path = Path(mapping.note_path)

            if note_path.exists():
                typer.echo("\n📝 Updating Obsidian note...")

                # Read the note
                content = note_path.read_text()

                # Update status in frontmatter
                if "status: " in content:
                    content = re.sub(r'status: "[^"]*"', 'status: "done"', content)
                    content = re.sub(r"status: '[^']*'", "status: 'done'", content)
                    content = re.sub(r"status: \S+", 'status: "done"', content)
                else:
                    # Add status if not present (after fileClass line)
                    content = content.replace(
                        'fileClass: "task"', 'fileClass: "task"\nstatus: "done"'
                    )

                # Write back
                note_path.write_text(content)
                typer.echo(f"✅ Updated note status to 'done': {note_path.name}")

                # Archive note if requested
                if archive_note:
                    vault_path = config_manager.get_obsidian_vault_path()
                    if vault_path:
                        archive_dir = Path(vault_path) / "40 Archive"
                        archive_dir.mkdir(exist_ok=True)

                        archive_path = archive_dir / note_path.name
                        note_path.rename(archive_path)

                        # Update database mapping
                        mapping.note_path = str(archive_path)
                        mapping.obsidian_url = config_manager.generate_obsidian_url(
                            "40 Archive", archive_path.name
                        )
                        db.update_todoist_note_mapping(mapping)

                        typer.echo(f"📦 Archived note to: {archive_path}")
            else:
                typer.echo(f"\n⚠️  Note file doesn't exist: {note_path}")
        else:
            typer.echo("\nℹ️  No Obsidian note found for this task")

        typer.echo("\n✅ Task completed!")
        _sync_todo_txt(newly_completed=task)

    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


# Esc leaves search mode while the input is shown, and cancels the picker otherwise
_FZF_ESC = (
    'esc:transform:[ "$FZF_INPUT_STATE" = hidden ] && echo abort '
    '|| echo "hide-input+rebind({keys})"'
)


def fzf_args(
    *,
    prompt: str,
    header: str | None = None,
    multi: bool = False,
    browse_keys: bool = False,
    extra_args: tuple[str, ...] = (),
) -> list[str]:
    """The fzf command line for a picker.

    With `browse_keys` the picker opens with the search input hidden: j/k move,
    x marks (when `multi`), / shows the input, and Esc hides it again or cancels.
    """
    args = ["fzf", "--ansi", "--height", "50%", "--layout=reverse", "--border", "--prompt", prompt]
    if multi:
        args.append("--multi")
    if browse_keys:
        keys = "j,k,x,/" if multi else "j,k,/"
        binds = ["j:down", "k:up", f"/:show-input+unbind({keys})"]
        if multi:
            binds.append("x:toggle")
        args += ["--no-input", "--bind", ",".join(binds), "--bind", _FZF_ESC.format(keys=keys)]
        mark = " · x mark" if multi else ""
        hint = f"j/k move{mark} · / search · enter select · esc back/cancel"
        header = f"{header}\n{hint}" if header else hint
    if header:
        args += ["--header", header]
    return [*args, *extra_args]


def _run_fzf(lines: list[str], args: list[str]) -> list[str] | None:
    """Show `lines` in fzf; returns the chosen lines, or None if the user cancelled."""
    if subprocess.run(["which", "fzf"], capture_output=True).returncode != 0:
        typer.echo("❌ fzf not found. Install it with: brew install fzf", err=True)
        raise typer.Exit(1) from None
    # stdin gets the data, stdout captures selection, stderr shows UI
    result = subprocess.run(args, input="\n".join(lines), text=True, stdout=subprocess.PIPE)
    if result.returncode != 0:
        return None
    return [line for line in result.stdout.splitlines() if line]


def pick_task_with_fzf(
    api: TodoistAPI,
    tasks: list[TodoistTask],
    prompt: str = "Select task: ",
    header: str | None = None,
    browse_keys: bool = False,
) -> str | None:
    """Let the user pick one of `tasks` with fzf, with an optional header above the list.

    Returns:
        The chosen task's ID, or None if the user cancelled.
    """
    # Format tasks for fzf: ID | Title | Project | Labels | Due
    fzf_lines = []
    project_cache = {}

    for task in tasks:
        # Get project name
        project_name = ""
        if task.project_id:
            if task.project_id not in project_cache:
                project_obj = api.get_project(task.project_id)
                project_cache[task.project_id] = project_obj.name if project_obj else "Unknown"
            project_name = project_cache[task.project_id]

        # Get labels
        labels_str = ", ".join(task.labels) if task.labels else ""

        # Get due date
        due_str = ""
        if task.due:
            due_str = task.due.get("date", "")

        # Format line with all requested info (using simple separators, no emojis)
        parts = [task.id, format_task_priority(task.content, task.priority)]
        if project_name:
            parts.append(f"[{project_name}]")
        if labels_str:
            parts.append(f"({labels_str})")
        if due_str:
            parts.append(f"due:{due_str}")

        line = " | ".join(parts)
        fzf_lines.append(line)

    chosen = _run_fzf(fzf_lines, fzf_args(prompt=prompt, header=header, browse_keys=browse_keys))
    # Task ID is the first field before |
    return chosen[0].split("|")[0].strip() if chosen else None


@task_app.command("select")
def task_select(
    project: str | None = typer.Option(
        None, "--project", "-p", help="Filter by project ID or name"
    ),
    label: str | None = typer.Option(None, "--label", "-l", help="Filter by label"),
    filter_query: str | None = typer.Option(None, "--filter", "-f", help="Todoist filter query"),
    limit: int = typer.Option(100, "--limit", help="Maximum tasks to display"),
    without_notes: bool = typer.Option(
        False, "--without-notes", help="Only show tasks without notes"
    ),
):
    """Select a task using fzf and output its ID."""
    if not config_manager.get_todoist_token():
        typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.", err=True)
        raise typer.Exit(1) from None

    try:
        api = TodoistAPI()

        # If project is provided as name, try to find ID
        actual_project_id = project
        if project and not project.isdigit():
            projects = api.get_projects()
            matching = [p for p in projects if p.name.lower() == project.lower()]
            actual_project_id = matching[0].id if matching else None

        # Fetch tasks
        all_tasks = api.get_tasks(
            project_id=actual_project_id, label=label, filter_query=filter_query
        )

        # Filter out completed tasks
        tasks = [t for t in all_tasks if not t.is_completed]

        # Filter by notes if requested
        if without_notes:
            tasks_without_notes = []
            for task in tasks:
                existing_note = db.get_todoist_note_by_task_id(task.id)
                if existing_note is None:
                    tasks_without_notes.append(task)
            tasks = tasks_without_notes

        # Apply limit
        tasks = tasks[:limit]

        if not tasks:
            typer.echo("No tasks found.", err=True)
            raise typer.Exit(1) from None

        task_id = pick_task_with_fzf(api, tasks)
        if task_id is None:
            raise typer.Exit(1) from None

        # Output just the task ID
        typer.echo(task_id)

    except typer.Exit:
        raise
    except Exception as e:
        typer.echo(f"❌ Error: {e}", err=True)
        raise typer.Exit(1) from None


@task_app.command("note")
def task_note(
    task_id: str | None = typer.Argument(
        None, help="Todoist task ID. Defaults to the currently active (time-tracked) task."
    ),
    open_note: bool = typer.Option(True, "--open/--no-open", help="Open note after creation"),
):
    """Create or open an Obsidian note for a Todoist task."""
    if not config_manager.get_todoist_token():
        typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.")
        raise typer.Exit(1) from None

    if not config_manager.get_obsidian_vault_path():
        typer.echo("❌ Obsidian not configured. Run 'taskbridge config obsidian' first.")
        raise typer.Exit(1) from None

    if task_id is None:
        active = db.get_active_tracking()
        if not active or not active.todoist_task_id:
            typer.echo("❌ No active task. Pass a task ID or start tracking one first.")
            raise typer.Exit(1) from None
        task_id = active.todoist_task_id

    try:
        api = TodoistAPI()

        # Get task details
        task = api.get_task(task_id)
        if not task:
            typer.echo(f"❌ Task {task_id} not found in Todoist")
            raise typer.Exit(1) from None

        typer.echo(f"Task: {task.content}")

        # Get project info (manual mapping → hierarchy inference)
        project_name, client_name = resolve_project_info(task.project_id, api)
        suffix = f" (client: {client_name})" if client_name else ""
        typer.echo(f"Project: {project_name}{suffix}")

        # Create the note
        typer.echo(f"\n📝 Creating note in {project_name}...")
        note_path = config_manager.create_task_note(
            project_name=project_name,
            task_title=task.content,
            client=client_name,
            status="backlog",
            tags=task.labels,
        )

        typer.echo(f"✅ Created note: {note_path}")

        # Generate Obsidian URL
        obsidian_url = config_manager.generate_obsidian_url(project_name, note_path.name)
        typer.echo(f"🔗 Obsidian URL: {obsidian_url}")

        # Update or create database mapping
        existing_mapping = db.get_todoist_note_by_task_id(task_id)
        if existing_mapping:
            typer.echo("\n📝 Updating existing mapping...")
            existing_mapping.note_path = str(note_path)
            existing_mapping.obsidian_url = obsidian_url
            existing_mapping.todoist_project_id = task.project_id

            if db.update_todoist_note_mapping(existing_mapping):
                typer.echo("✅ Updated database mapping")
            else:
                typer.echo("❌ Failed to update database")
        else:
            typer.echo("\n📝 Creating new mapping...")
            mapping = TodoistNoteMapping(
                todoist_task_id=task_id,
                todoist_project_id=task.project_id,
                note_path=str(note_path),
                obsidian_url=obsidian_url,
            )

            if db.create_todoist_note_mapping(mapping):
                typer.echo("✅ Created database mapping")
            else:
                typer.echo("❌ Failed to create database mapping")

        # Add comment to Todoist
        try:
            typer.echo("\n💬 Adding Obsidian URL to Todoist task...")
            comment_text = f"📝 Obsidian note: [Open Note]({obsidian_url})"
            if api.create_comment(task_id, comment_text):
                typer.echo("✅ Added Obsidian URL as comment")
            else:
                typer.echo("⚠️  Failed to add comment (note still created)")
        except Exception as e:
            typer.echo(f"⚠️  Warning: Could not add comment: {e}")

        # Auto-start time tracking (unless already tracking this task)
        active = db.get_active_tracking()
        if active and active.todoist_task_id == task_id:
            typer.echo("\n⏱️  Time tracking already active for this task")
        else:
            try:
                typer.echo("\n⏱️  Starting time tracking...")

                if active:
                    stop_tracking_internal(active)
                    typer.echo("   ⏹️  Stopped previous tracking")

                bartib = BartibIntegration()
                bartib_project = build_bartib_project(project_name, client_name)
                description = append_tags_to_description(task.content, task.labels)

                bartib.start_tracking(description=description, project=bartib_project)

                db.create_tracking_record(
                    todoist_task_id=task_id,
                    project_name=bartib_project,
                    task_name=description,
                    started_at=datetime.now(),
                )

                typer.echo("✅ Time tracking started")

            except Exception as e:
                typer.echo(f"⚠️  Warning: Could not start time tracking: {e}")

        if open_note:
            ensure_day_heading(note_path)
            if config_manager.open_obsidian_note(project_name, note_path.name):
                typer.echo("📖 Opened note in Obsidian")

    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


# ============================================================================
# PROJECT COMMANDS
# ============================================================================


@project_app.command("list")
def project_list(
    source: str = typer.Option("all", "--source", "-s", help="Source: todoist, obsidian, or all"),
):
    """List projects from Todoist and/or Obsidian."""
    has_todoist = bool(config_manager.get_todoist_token())
    has_obsidian = bool(config_manager.get_obsidian_vault_path())

    if source == "todoist" and not has_todoist:
        typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.")
        raise typer.Exit(1) from None

    if source == "obsidian" and not has_obsidian:
        typer.echo("❌ Obsidian not configured. Run 'taskbridge config obsidian' first.")
        raise typer.Exit(1) from None

    try:
        # Todoist projects
        if source in ("all", "todoist") and has_todoist:
            api = TodoistAPI()
            projects = api.get_projects()

            if projects:
                typer.echo(f"\n📝 Todoist Projects ({len(projects)}):")
                typer.echo("=" * 70)

                for project in projects:
                    typer.echo(f"📁 {project.name}")
                    typer.echo(f"   ID: {project.id}")
                    if project.parent_id:
                        typer.echo(f"   Parent: {project.parent_id}")
                    typer.echo(f"   Color: {project.color}")
                    if project.is_favorite:
                        typer.echo("   ⭐ Favorite")
                    typer.echo(f"   URL: {project.url}")
                    typer.echo()

        # Obsidian projects
        if source in ("all", "obsidian") and has_obsidian:
            projects = config_manager.get_obsidian_projects()

            if projects:
                typer.echo(f"\n📖 Obsidian Projects ({len(projects)}):")
                typer.echo("=" * 70)

                vault_path = config_manager.get_obsidian_vault_path()
                for project in projects:
                    project_path = Path(vault_path) / "10 Projects" / project
                    md_files = list(project_path.glob("*.md"))

                    typer.echo(f"📁 {project}")
                    typer.echo(f"   Path: {project_path}")
                    typer.echo(f"   Notes: {len(md_files)}")
                    typer.echo()

    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


@project_app.command("create")
def project_create(
    name: str | None = typer.Option(None, "--name", "-n", help="Project name"),
    client: str | None = typer.Option(None, "--client", "-c", help="Client name"),
):
    """Create a project in both Todoist and Obsidian."""
    if not config_manager.get_todoist_token():
        typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.")
        raise typer.Exit(1) from None

    if not config_manager.get_obsidian_vault_path():
        typer.echo("❌ Obsidian not configured. Run 'taskbridge config obsidian' first.")
        raise typer.Exit(1) from None

    try:
        api = TodoistAPI()

        # Get project details interactively if not provided
        if not name:
            name = typer.prompt("Enter project name")

        if not client:
            client = typer.prompt("Enter client name (optional, press Enter to skip)", default="")

        # Create in Todoist
        typer.echo(f"\n📝 Creating project '{name}' in Todoist...")
        todoist_project = api.create_project(name=name)
        typer.echo(f"✅ Created Todoist project (ID: {todoist_project.id})")

        # Create Obsidian folder
        typer.echo("\n📁 Creating folder in Obsidian...")
        project_dir = config_manager.create_project_directory(name)
        typer.echo(f"✅ Created folder: {project_dir}")

        # Open project in Obsidian
        vault_name = config_manager.get_obsidian_vault_name()
        encoded_project = urllib.parse.quote(config_manager.project_folder(name))
        obsidian_url = (
            f"obsidian://open?vault={vault_name}&file=10%20Projects%2F{encoded_project}%2F"
        )

        typer.echo("\n📖 Opening project in Obsidian...")
        typer.echo("💡 Use your Obsidian template to create the project overview note")
        subprocess.run(["open", obsidian_url])

        # Save mapping
        config_manager.set_todoist_project_mapping(todoist_project.id, client, name)
        typer.echo("✅ Saved project mapping")

        # Display summary
        typer.echo("\n" + "=" * 60)
        typer.echo("🎉 Project created successfully!")
        typer.echo(f"   📝 Name: {name}")
        if client:
            typer.echo(f"   👤 Client: {client}")
        typer.echo(f"   🔗 Todoist: {todoist_project.url}")
        typer.echo(f"   📁 Obsidian: {project_dir}")
        typer.echo("=" * 60)

    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


def _show_setup_plan(plan: SetupPlan) -> None:
    typer.echo(f"📝 Todoist project: {plan.project.name} (ID: {plan.project.id})")
    typer.echo(f"👤 Client: {plan.client or '(none)'}")
    state = "exists" if plan.overview_path.parent.exists() else "new"
    typer.echo(f"📁 Folder: 10 Projects/{config_manager.project_folder(plan.folder)} ({state})")
    state = "exists, left as is" if plan.overview_path.exists() else "new"
    typer.echo(f"📄 Overview note: {plan.overview_path.name} ({state})")
    typer.echo(f"🗒️  Task notes to create and link: {len(plan.tasks)}")
    seen: set[Path] = set()
    for task in plan.tasks:
        path = config_manager.task_note_path(plan.folder, task.content)
        shared = " (links to the note of the same name)" if path in seen or path.exists() else ""
        seen.add(path)
        typer.echo(f"   - {task.content}{shared}")


def _pick_unmapped_projects(api: TodoistAPI) -> list[str]:
    """Let the user pick Todoist projects without a saved mapping; returns their IDs."""
    projects = api.get_projects()
    unmapped = unmapped_projects(projects)
    if not unmapped:
        typer.echo("✅ Every Todoist project is already mapped")
        return []
    by_id = {p.id: p for p in projects}
    rows = [
        f"{'📁' if folder else '  '} {_build_project_path(p.id, by_id)}" for p, folder in unmapped
    ]
    picked = _pick_indexed(
        rows,
        prompt="Set up projects: ",
        header="Unmapped Todoist projects · 📁 = folder exists",
        multi=True,
    )
    if picked is None:
        typer.echo("Cancelled")
        return []
    return [unmapped[i][0].id for i in picked]


def _apply_setup_and_report(plan: SetupPlan, api: TodoistAPI) -> bool:
    """Set up one project and print the outcome; False if anything failed."""
    try:
        failures = apply_setup(plan, api)
    except OSError as e:
        typer.echo(f"❌ {plan.project.name}: {e}", err=True)
        return False
    folder = config_manager.project_folder(plan.folder)
    typer.echo(f"\n✅ {plan.project.name} is set up in 10 Projects/{folder}")
    typer.echo(f"   Task notes linked: {len(plan.tasks) - len(failures)}")
    for task, error in failures:
        typer.echo(f"❌ No note for '{task.content}': {error}", err=True)
    return not failures


def _confirm_setup(plans: list[SetupPlan]) -> bool:
    question = "this project" if len(plans) == 1 else f"these {len(plans)} projects"
    if typer.confirm(f"Set up {question}?"):
        return True
    typer.echo("Cancelled")
    return False


def _apply_setups(plans: list[SetupPlan], api: TodoistAPI) -> None:
    """Set up every project, then exit with an error naming any that failed."""
    failed = [plan for plan in plans if not _apply_setup_and_report(plan, api)]
    _sync_todo_txt()
    if failed:
        names = ", ".join(f'"{plan.project.name}"' for plan in failed)
        typer.echo(f"Run 'taskbridge project setup' again by name to retry: {names}", err=True)
        raise typer.Exit(1)


def _require_configured(*, todoist: bool = True, obsidian: bool = True) -> None:
    if todoist and not config_manager.get_todoist_token():
        typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.", err=True)
        raise typer.Exit(1)
    if obsidian and not config_manager.get_obsidian_vault_path():
        typer.echo("❌ Obsidian not configured. Run 'taskbridge config obsidian' first.", err=True)
        raise typer.Exit(1)


@project_app.command("setup")
def project_setup(
    project: str | None = typer.Argument(
        None, help="Existing Todoist project name or ID. Pick unmapped ones when omitted."
    ),
    client: str | None = typer.Option(
        None, "--client", "-c", help="Client name (default: saved mapping or top-level parent)"
    ),
    folder: str | None = typer.Option(
        None, "--folder", help="Folder in '10 Projects' (default: saved mapping or project name)"
    ),
    tasks: bool = typer.Option(
        True, "--tasks/--no-tasks", help="Create a note for each open task without one"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Preview without making changes"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask for confirmation"),
):
    """Set up the Obsidian folder, overview and task notes for existing Todoist projects."""
    _require_configured()
    try:
        api = TodoistAPI()
        chosen = [project] if project else _pick_unmapped_projects(api)
        if folder is not None and len(chosen) > 1:
            raise ProjectSetupError("--folder only works with one project; pick just one.")
        plans = [
            plan_setup(p, api, client=client, folder=folder, include_tasks=tasks) for p in chosen
        ]
        for plan in plans:
            _show_setup_plan(plan)
            typer.echo()
    except (ProjectSetupError, requests.RequestException, OSError) as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(1) from None

    if dry_run:
        typer.echo("[DRY RUN] No changes made")
    elif plans and (yes or _confirm_setup(plans)):
        _apply_setups(plans, api)


def _archive_rows(candidates: list[ArchiveCandidate]) -> list[str]:
    return [
        f"{c.where:<16} {c.label}" + (f"  → {c.folder}" if c.folder and c.folder != c.label else "")
        for c in candidates
    ]


def _pick_archive_candidates(candidates: list[ArchiveCandidate]) -> list[ArchiveCandidate]:
    if not candidates:
        typer.echo("No projects to archive")
        return []
    picked = _pick_indexed(
        _archive_rows(candidates),
        prompt="Archive projects: ",
        header="Where each project exists · project · → Obsidian folder",
        multi=True,
    )
    if picked is None:
        typer.echo("Cancelled")
        return []
    return [candidates[i] for i in picked]


def _show_archive_plan(plan: list[ArchiveCandidate]) -> None:
    archiving = {c.project.name for c in plan if c.project}
    for candidate in plan:
        typer.echo(f"📦 {candidate.label}")
        if candidate.project:
            typer.echo("   Todoist: archive project")
            others = [name for name in candidate.subprojects if name not in archiving]
            if others:
                typer.echo(f"   ⚠️  Todoist may also archive sub-projects: {', '.join(others)}")
        if candidate.folder:
            typer.echo(f"   Obsidian: 10 Projects/{candidate.folder} → 40 Archive/")
            nested = [f for f in obsidian_folders() if f.startswith(f"{candidate.folder}/")]
            if nested:
                typer.echo(f"   ⚠️  Moves the folders inside it too: {', '.join(nested)}")
    typer.echo()


def _apply_archive(plan: list[ArchiveCandidate], api: TodoistAPI) -> None:
    """Archive every project, then exit with an error if any failed."""
    failed = False
    for candidate in plan:
        try:
            archive_candidate(candidate, api)
            typer.echo(f"✅ Archived {candidate.label} ({candidate.where})")
        except (requests.RequestException, OSError, ValueError) as e:
            failed = True
            typer.echo(f"❌ {candidate.label}: {e}", err=True)
    _sync_todo_txt()
    if failed:
        raise typer.Exit(1)


@project_app.command("archive")
def project_archive(
    names: list[str] | None = typer.Argument(  # noqa: B008
        None, help="Project names, paths or Todoist IDs. Pick several with fzf when omitted."
    ),
    source: str = typer.Option(
        "all", "--source", "-s", help="Where to archive: all, todoist or obsidian"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Preview without making changes"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask for confirmation"),
):
    """Archive projects in Todoist and move their Obsidian folders to '40 Archive'."""
    if source not in ARCHIVE_SOURCES:
        typer.echo(f"❌ --source must be one of: {', '.join(ARCHIVE_SOURCES)}", err=True)
        raise typer.Exit(1)
    _require_configured(obsidian=source != "todoist")
    try:
        api = TodoistAPI()
        candidates = find_candidates(api.get_projects(), source)
        selected = (
            select_by_name(names, candidates) if names else _pick_archive_candidates(candidates)
        )
        plan = plan_archive(selected)
    except (ProjectArchiveError, requests.RequestException, OSError) as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(1) from None
    if not plan:
        return

    _show_archive_plan(plan)
    if dry_run:
        typer.echo("[DRY RUN] No changes made")
    elif yes or typer.confirm(f"Archive {len(plan)} project(s)?"):
        _apply_archive(plan, api)
    else:
        typer.echo("Cancelled")


# ============================================================================
# MAPPING COMMANDS
# ============================================================================


@map_app.command("list")
def map_list(
    limit: int = typer.Option(20, "--limit", "-l", help="Maximum mappings to display"),
    check_files: bool = typer.Option(
        False, "--check-files", "-c", help="Check if note files exist"
    ),
):
    """List all task-to-note mappings."""
    try:
        mappings = db.get_all_todoist_mappings()

        if not mappings:
            typer.echo("No task mappings found.")
            return

        # Limit results
        display_mappings = mappings[:limit]

        typer.echo(f"\n📋 Task Mappings ({len(display_mappings)} of {len(mappings)} total):")
        typer.echo("=" * 80)

        # Optionally get task names from Todoist
        api = None
        if config_manager.get_todoist_token():
            api = TodoistAPI()

        for i, mapping in enumerate(display_mappings, 1):
            typer.echo(f"\n{i}. Task ID: {mapping.todoist_task_id}")

            # Try to get task name
            if api:
                try:
                    task = api.get_task(mapping.todoist_task_id)
                    if task:
                        typer.echo(f"   Title: {task.content}")
                        project = api.get_project(task.project_id)
                        typer.echo(f"   Current Project: {project.name if project else 'Unknown'}")
                except Exception:
                    typer.echo("   Title: (could not fetch)")

            typer.echo(f"   Mapped Project ID: {mapping.todoist_project_id}")
            typer.echo(f"   Note: {Path(mapping.note_path).name}")

            if check_files:
                exists = Path(mapping.note_path).exists()
                typer.echo(f"   File exists: {'✅' if exists else '❌'}")

            typer.echo(f"   Created: {mapping.created_at}")

        if len(mappings) > limit:
            typer.echo(f"\n... and {len(mappings) - limit} more. Use --limit to show more.")

    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


@map_app.command("show")
def map_show(task_id: str):
    """Show mapping details for a task (alias for 'task show')."""
    # Just call task_show
    task_show(task_id)


@map_app.command("update")
def map_update(
    task_id: str,
    sync_project: bool = typer.Option(
        True, "--sync-project/--no-sync-project", help="Update project ID from Todoist"
    ),
):
    """Update the database mapping for a task (useful when project changes)."""
    if not config_manager.get_todoist_token():
        typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.")
        raise typer.Exit(1) from None

    try:
        api = TodoistAPI()

        # Get current mapping
        mapping = db.get_todoist_note_by_task_id(task_id)
        if not mapping:
            typer.echo(f"❌ No mapping found for task ID: {task_id}")
            raise typer.Exit(1) from None

        task = api.get_task(task_id)
        if not task:
            typer.echo(f"❌ Task {task_id} not found in Todoist")
            raise typer.Exit(1) from None

        typer.echo(f"Task: {task.content}")
        typer.echo(f"Current mapping project ID: {mapping.todoist_project_id}")

        current_project = api.get_project(task.project_id)
        current_project_name = current_project.name if current_project else "Unknown"
        typer.echo(f"Current Todoist project: {current_project_name} (ID: {task.project_id})")

        if sync_project:
            if task.project_id == mapping.todoist_project_id:
                typer.echo("✅ Project IDs already match, nothing to update")
                return

            mapping.todoist_project_id = task.project_id

            if db.update_todoist_note_mapping(mapping):
                typer.echo(f"✅ Updated project ID to: {task.project_id}")

                # Verify
                updated = db.get_todoist_note_by_task_id(task_id)
                if updated:
                    typer.echo(f"✅ Verified new project ID: {updated.todoist_project_id}")
            else:
                typer.echo("❌ Failed to update mapping")
                raise typer.Exit(1) from None

    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


@map_app.command("jira")
def map_jira(
    issue_key: str = typer.Argument(..., help="Jira issue key, e.g. HTML-37"),
):
    """Map a Jira issue to a Todoist project."""
    if not config_manager.get_todoist_token():
        typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.")
        raise typer.Exit(1) from None

    issue_key = issue_key.upper()

    try:
        todoist = TodoistAPI()
        projects = todoist.get_projects()
    except Exception as e:
        typer.echo(f"❌ Failed to fetch Todoist projects: {e}")
        raise typer.Exit(1) from None

    current = db.get_jira_issue_project(issue_key)
    if current:
        typer.echo(f"Current mapping: {issue_key} → {current[1]} (ID: {current[0]})")

    active = [p for p in projects if not p.is_inbox_project and not p.is_team_inbox]
    active.sort(key=lambda p: p.name)

    typer.echo(f"\nSelect a Todoist project for {issue_key}:")
    typer.echo("-" * 50)
    for i, proj in enumerate(active, 1):
        marker = " ◀ current" if current and proj.id == current[0] else ""
        typer.echo(f"  {i:2}. {proj.name}{marker}")
    typer.echo(f"  {'N':>2}. Create new project")
    typer.echo(f"  {'X':>2}. Remove mapping")

    choice = typer.prompt("\nChoice").strip()

    if choice.upper() == "X":
        if db.delete_jira_issue_project(issue_key):
            typer.echo(f"✅ Mapping for {issue_key} removed.")
        else:
            typer.echo("No mapping found to remove.")
        return

    if choice.upper() == "N":
        new_name = typer.prompt("New project name")
        try:
            project_data = todoist._make_request("POST", "/projects", json={"name": new_name})
            project_id = project_data["id"]
            project_name = project_data["name"]
        except Exception as e:
            typer.echo(f"❌ Failed to create project: {e}")
            raise typer.Exit(1) from None
    else:
        try:
            idx = int(choice) - 1
        except ValueError:
            typer.echo("❌ Invalid choice.")
            raise typer.Exit(1) from None
        if idx < 0 or idx >= len(active):
            typer.echo("❌ Out of range.")
            raise typer.Exit(1) from None
        project_id = active[idx].id
        project_name = active[idx].name

    db.set_jira_issue_project(issue_key, project_id, project_name)
    typer.echo(f"✅ {issue_key} → {project_name}")


# ============================================================================
# SYNC COMMANDS
# ============================================================================


@sync_app.command("notes")
def sync_notes(
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Preview without creating notes"),
    label: str | None = typer.Option(None, "--label", "-l", help="Override sync label from config"),
):
    """Sync Todoist tasks with sync label to Obsidian notes."""
    if not config_manager.get_todoist_token():
        typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.")
        raise typer.Exit(1) from None

    if not config_manager.get_obsidian_vault_path():
        typer.echo("❌ Obsidian not configured. Run 'taskbridge config obsidian' first.")
        raise typer.Exit(1) from None

    try:
        api = TodoistAPI()

        # Get sync label
        sync_label = label or config_manager.get_todoist_sync_label()
        typer.echo(f"🔍 Searching for tasks with label: {sync_label}")

        # Fetch tasks with the label
        tasks = api.get_tasks(label=sync_label)
        typer.echo(f"Found {len(tasks)} task(s)")

        if not tasks:
            typer.echo("No tasks found to sync")
            return

        # Get existing mappings to avoid duplicates
        existing_mappings = {m.todoist_task_id for m in db.get_all_todoist_mappings()}

        # Filter out already synced tasks
        new_tasks = [t for t in tasks if t.id not in existing_mappings]
        typer.echo(f"New tasks to sync: {len(new_tasks)}")
        typer.echo(f"Already synced: {len(tasks) - len(new_tasks)}")

        if not new_tasks:
            typer.echo("✅ All tasks already have notes")
            return

        if dry_run:
            typer.echo("\n[DRY RUN] Would create notes for:")
            typer.echo("-" * 60)
            for task in new_tasks:
                project = api.get_project(task.project_id)
                typer.echo(f"✅ {task.content}")
                typer.echo(f"   Project: {project.name if project else 'Unknown'}")
                typer.echo(f"   Labels: {format_tag_pills(task.labels)}")
                typer.echo()
            return

        # Confirm before proceeding
        if not typer.confirm(f"\nCreate notes for {len(new_tasks)} tasks?"):
            typer.echo("Cancelled")
            return

        created_count = 0
        failed_count = 0

        for task in new_tasks:
            try:
                # Get project mapping
                project_mapping = config_manager.get_todoist_project_mappings().get(task.project_id)
                if not project_mapping:
                    project = api.get_project(task.project_id)
                    project_name = project.name if project else "Todoist"
                    client_name = ""
                else:
                    project_name = project_mapping["folder"]
                    client_name = project_mapping.get("client", "")

                # Create note
                note_path = config_manager.create_task_note(
                    project_name=project_name,
                    task_title=task.content,
                    client=client_name,
                    status="backlog",
                    tags=task.labels,
                )

                # Generate URL
                obsidian_url = config_manager.generate_obsidian_url(project_name, note_path.name)

                # Save mapping
                mapping = TodoistNoteMapping(
                    todoist_task_id=task.id,
                    todoist_project_id=task.project_id,
                    note_path=str(note_path),
                    obsidian_url=obsidian_url,
                )
                db.create_todoist_note_mapping(mapping)

                # Add comment
                comment_text = f"📝 Obsidian note: [Open Note]({obsidian_url})"
                api.create_comment(task.id, comment_text)

                created_count += 1
                typer.echo(f"✅ {task.content}")

            except Exception as e:
                failed_count += 1
                typer.echo(f"❌ Failed: {task.content} - {e}")

        # Summary
        typer.echo("\n" + "=" * 60)
        typer.echo(f"✅ Created: {created_count}")
        typer.echo(f"❌ Failed: {failed_count}")
        typer.echo(f"📋 Total: {len(new_tasks)}")
        _sync_todo_txt()

    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


@sync_app.command("projects")
def sync_projects(
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Preview without making changes"),
):
    """Sync projects across Todoist and Obsidian."""
    has_todoist = bool(config_manager.get_todoist_token())
    has_obsidian = bool(config_manager.get_obsidian_vault_path())

    if not (has_todoist or has_obsidian):
        typer.echo("❌ Neither Todoist nor Obsidian is configured.")
        typer.echo("   Run 'taskbridge config todoist' or 'taskbridge config obsidian'")
        raise typer.Exit(1) from None

    try:
        # Collect projects from all sources
        all_projects = {}

        # Get Todoist projects
        if has_todoist:
            api = TodoistAPI()
            todoist_projects = api.get_projects()
            typer.echo(f"📥 Found {len(todoist_projects)} Todoist projects")

            for proj in todoist_projects:
                # Skip inbox and team projects
                if proj.is_inbox_project or proj.is_team_inbox:
                    continue

                all_projects[proj.name] = {
                    "todoist": True,
                    "obsidian": False,
                    "todoist_obj": proj,
                }

        # Get Obsidian projects
        if has_obsidian:
            obsidian_projects = config_manager.get_obsidian_projects()
            typer.echo(f"📥 Found {len(obsidian_projects)} Obsidian projects")

            for proj_name in obsidian_projects:
                if proj_name in all_projects:
                    all_projects[proj_name]["obsidian"] = True
                else:
                    all_projects[proj_name] = {
                        "todoist": False,
                        "obsidian": True,
                    }

        if has_obsidian:
            projects_dir = Path(config_manager.get_obsidian_vault_path()) / "10 Projects"
            for name, sources in all_projects.items():
                if (projects_dir / config_manager.project_folder(name)).is_dir():
                    sources["obsidian"] = True

        # Find projects that need syncing
        projects_to_sync = []
        for name, sources in all_projects.items():
            needs_sync = False
            if has_todoist and not sources["todoist"]:
                needs_sync = True
            if has_obsidian and not sources["obsidian"]:
                needs_sync = True

            if needs_sync:
                projects_to_sync.append((name, sources))

        if not projects_to_sync:
            typer.echo("\n✅ All projects are synced across all systems")
            return

        # Display sync plan
        typer.echo(f"\n🔄 Found {len(projects_to_sync)} project(s) to sync:")
        typer.echo("=" * 70)

        for name, sources in projects_to_sync:
            typer.echo(f"📁 {name}")
            status_parts = []
            if sources["todoist"]:
                status_parts.append("✓ Todoist")
            else:
                status_parts.append("✗ Todoist")

            if sources["obsidian"]:
                status_parts.append("✓ Obsidian")
            else:
                status_parts.append("✗ Obsidian")

            typer.echo(f"   {' | '.join(status_parts)}")
            typer.echo()

        if dry_run:
            typer.echo("[DRY RUN] No changes made")
            return

        if not typer.confirm(f"\nSync {len(projects_to_sync)} projects?"):
            typer.echo("Cancelled")
            return

        # Perform sync
        synced_count = 0
        failed_count = 0

        for name, sources in projects_to_sync:
            try:
                # Create in Todoist if needed
                if has_todoist and not sources["todoist"]:
                    api = TodoistAPI()
                    new_proj = api.create_project(name=name)
                    sources["todoist_obj"] = new_proj
                    typer.echo(f"✅ Created in Todoist: {name}")

                # Create in Obsidian if needed
                if has_obsidian and not sources["obsidian"]:
                    config_manager.create_project_directory(name)
                    typer.echo(f"✅ Created in Obsidian: {name}")

                synced_count += 1

            except Exception as e:
                failed_count += 1
                typer.echo(f"❌ Failed: {name} - {e}")

        # Summary
        typer.echo("\n" + "=" * 70)
        typer.echo("📊 Sync Summary:")
        typer.echo(f"   ✅ Synced: {synced_count}")
        typer.echo(f"   ❌ Failed: {failed_count}")
        typer.echo(f"   📋 Total: {len(projects_to_sync)}")
        _sync_todo_txt()

    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


@sync_app.command("jira")
def sync_jira(
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Preview without creating tasks"),
    project: list[str] | None = typer.Option(  # noqa: B008
        None, "--project", "-p", help="Jira project key(s) to sync (overrides config filter)"
    ),
    todoist_project_id: str | None = typer.Option(
        None, "--todoist-project", help="Todoist project ID to add tasks to"
    ),
):
    """Pull open Jira issues assigned to you and create/close Todoist tasks."""
    from taskbridge.jira_api import JiraAPI

    base_url = config_manager.get_jira_base_url()
    email = config_manager.get_jira_email()
    api_token = config_manager.get_jira_api_token()

    if not (base_url and email and api_token):
        typer.echo("❌ Jira not configured. Run 'taskbridge config jira' first.")
        raise typer.Exit(1) from None

    if not config_manager.get_todoist_token():
        typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.")
        raise typer.Exit(1) from None

    project_keys = project or config_manager.get_jira_project_filter() or None

    try:
        jira = JiraAPI(base_url, email, api_token)
        typer.echo("🔍 Fetching assigned Jira issues...")
        issues = jira.get_assigned_issues(project_keys=project_keys)
    except Exception as e:
        typer.echo(f"❌ Jira error: {e}")
        raise typer.Exit(1) from None

    open_keys = {i.key for i in issues}
    all_syncs = db.get_all_jira_syncs()

    # Only check for closures within the filtered project scope.
    # Issue keys are prefixed with the project key (e.g. PROJ-123 → PROJ).
    if project_keys:
        scoped_syncs = [r for r in all_syncs if r.jira_issue_key.split("-")[0] in project_keys]
    else:
        scoped_syncs = all_syncs

    to_close = [r for r in scoped_syncs if r.jira_issue_key not in open_keys]
    synced_keys = {r.jira_issue_key for r in all_syncs}
    new_issues = [i for i in issues if i.key not in synced_keys]
    already_count = len(issues) - len(new_issues)

    # Already-synced issues that have a per-issue project mapping — move them.
    to_move = [
        r
        for r in all_syncs
        if r.jira_issue_key in open_keys and db.get_jira_issue_project(r.jira_issue_key)
    ]

    typer.echo(
        f"Found {len(issues)} open issue(s)  |  "
        f"New: {len(new_issues)}  |  Already synced: {already_count}  |  "
        f"To move: {len(to_move)}  |  To close: {len(to_close)}"
    )

    def _resolve_project_id(issue_key: str) -> str | None:
        mapping = db.get_jira_issue_project(issue_key)
        if mapping:
            return mapping[0]
        return todoist_project_id

    if dry_run:
        if new_issues:
            typer.echo("\n[DRY RUN] Would create tasks for:")
            typer.echo("-" * 60)
            for issue in new_issues:
                mapping = db.get_jira_issue_project(issue.key)
                dest = mapping[1] if mapping else (todoist_project_id or "default inbox")
                typer.echo(f"  [{issue.key}] {issue.summary}")
                typer.echo(f"    Status: {issue.status}  |  Todoist project: {dest}")
        if to_move:
            typer.echo("\n[DRY RUN] Would move tasks to mapped projects:")
            typer.echo("-" * 60)
            for rec in to_move:
                mapping = db.get_jira_issue_project(rec.jira_issue_key)
                if mapping:
                    typer.echo(f"  [{rec.jira_issue_key}] {rec.jira_summary} → {mapping[1]}")
        if to_close:
            typer.echo("\n[DRY RUN] Would close Todoist tasks for:")
            typer.echo("-" * 60)
            for rec in to_close:
                typer.echo(f"  [{rec.jira_issue_key}] {rec.jira_summary}")
        return

    todoist = TodoistAPI()
    created = 0
    create_failed = 0
    moved = 0
    move_failed = 0
    closed = 0
    close_failed = 0

    if new_issues:
        if not typer.confirm(f"\nCreate {len(new_issues)} Todoist task(s)?"):
            typer.echo("Skipping task creation.")
        else:
            for issue in new_issues:
                try:
                    content = f"[{issue.key}] {issue.summary}"
                    description = (
                        f"Jira: {issue.url}\n\n"
                        f"Status: {issue.status}\nProject: {issue.project_name}"
                    )
                    payload: dict = {"content": content, "description": description}
                    pid = _resolve_project_id(issue.key)
                    if pid:
                        payload["project_id"] = pid

                    task_data = todoist._make_request("POST", "/tasks", json=payload)
                    db.create_jira_sync(issue.key, task_data["id"], issue.summary)
                    typer.echo(f"  ✅ Created: {content}")
                    created += 1
                except Exception as e:
                    typer.echo(f"  ❌ [{issue.key}] {issue.summary} — {e}")
                    create_failed += 1

    if to_move:
        typer.echo(f"\nMoving {len(to_move)} task(s) to mapped projects...")
        for rec in to_move:
            mapping = db.get_jira_issue_project(rec.jira_issue_key)
            if not mapping:
                continue
            pid, pname = mapping
            try:
                todoist.move_task(rec.todoist_task_id, pid)
                typer.echo(f"  ✅ Moved: [{rec.jira_issue_key}] {rec.jira_summary} → {pname}")
                moved += 1
            except Exception as e:
                typer.echo(f"  ❌ [{rec.jira_issue_key}] {rec.jira_summary} — {e}")
                move_failed += 1

    if to_close:
        typer.echo(f"\nClosing {len(to_close)} Todoist task(s) for resolved Jira issues...")
        for rec in to_close:
            try:
                todoist.close_task(rec.todoist_task_id)
                db.delete_jira_sync(rec.jira_issue_key)
                typer.echo(f"  ✅ Closed: [{rec.jira_issue_key}] {rec.jira_summary}")
                closed += 1
            except Exception as e:
                typer.echo(f"  ❌ [{rec.jira_issue_key}] {rec.jira_summary} — {e}")
                close_failed += 1

    if created or create_failed or moved or move_failed or closed or close_failed:
        typer.echo(
            f"\nCreated: {created}  Failed: {create_failed}  "
            f"Moved: {moved}  Move failed: {move_failed}  "
            f"Closed: {closed}  Close failed: {close_failed}"
        )
    else:
        typer.echo("✅ Nothing to do.")
    _sync_todo_txt()


# ============================================================================
# TODO.TXT HELPERS AND EXPORT COMMAND
# ============================================================================

_PRIORITY_LETTER: dict[int, str] = {4: "A", 3: "B", 2: "C"}


def format_task_as_todo_txt(
    task: TodoistTask, project_name: str, client: str = "", note_url: str = ""
) -> str:
    """Format a Todoist task as a single todo.txt line."""
    parts: list[str] = []

    if task.is_completed:
        completion_date = (task.completed_at or "")[:10] or datetime.now().strftime("%Y-%m-%d")
        parts.append(f"x {completion_date}")

    letter = _PRIORITY_LETTER.get(task.priority)
    if letter:
        parts.append(f"({letter})")

    if task.created_at:
        parts.append(task.created_at[:10])

    parts.append(task.content)

    if project_name:
        parts.append(f"+{project_name.replace(' ', '_')}")

    for label in task.labels:
        parts.append(f"@{label}")

    if task.due:
        due_date = task.due.get("date", "")[:10]
        if due_date:
            parts.append(f"due:{due_date}")

    if client:
        parts.append(f"client:{client}")

    if note_url:
        parts.append(f"note:{note_url}")

    parts.append(f"id:{task.id}")

    return " ".join(parts)


def _build_project_path(project_id: str, projects_by_id: dict[str, TodoistProject]) -> str:
    """Build a slash-separated project path by walking the Todoist parent chain."""
    segments: list[str] = []
    current_id: str | None = project_id
    seen: set[str] = set()
    while current_id and current_id not in seen:
        seen.add(current_id)
        project = projects_by_id.get(current_id)
        if not project:
            break
        segments.append(project.name)
        current_id = project.parent_id
    return "/".join(reversed(segments))


def _fetch_todo_txt_lines() -> list[str]:
    """Fetch active tasks from Todoist and return as todo.txt lines."""
    api = TodoistAPI()
    project_mappings = config_manager.get_todoist_project_mappings()
    projects_by_id = {p.id: p for p in api.get_projects()}
    lines = []
    for t in api.get_tasks():
        project_name = _build_project_path(t.project_id, projects_by_id)
        client = project_mappings.get(t.project_id, {}).get("client", "")
        mapping = db.get_todoist_note_by_task_id(t.id)
        note_url = mapping.obsidian_url if mapping else ""
        lines.append(format_task_as_todo_txt(t, project_name, client, note_url))
    return lines


def _extract_content(todo_line: str) -> str:
    """Extract bare task content from a todo.txt line for comparison."""
    line = todo_line
    if line.startswith("x "):
        line = line[2:].lstrip()
        if len(line) > 10 and line[10] == " ":
            line = line[11:]
    if len(line) > 3 and line[0] == "(" and line[2] == ")":
        line = line[4:]
    if len(line) > 10 and line[10] == " " and line[:10].replace("-", "").isdigit():
        line = line[11:]
    content_parts = []
    for part in line.split():
        if part.startswith("+") or part.startswith("@") or ":" in part:
            break
        content_parts.append(part)
    return " ".join(content_parts)


def _extract_task_id(todo_line: str) -> str | None:
    """Extract the id: extension value from a todo.txt line, if present."""
    for part in todo_line.split():
        if part.startswith("id:"):
            return part[3:]
    return None


def write_todo_txt(path: str, extra_completed: list[str] | None = None) -> None:
    """Atomically regenerate the todo.txt file from current Todoist state.

    Preserves completed lines (x ...) already in the file. For active lines
    in the file that are no longer in Todoist's active task list, looks up the
    task by id: extension to check whether it was completed (marks it x) or is
    genuinely orphaned (warns and keeps it).
    """
    output = Path(path)
    preserved: list[str] = []
    existing_active: list[str] = []
    if output.exists():
        for ln in output.read_text().splitlines():
            if ln.startswith("x "):
                preserved.append(ln)
            elif ln.strip():
                existing_active.append(ln)
    if extra_completed:
        preserved.extend(extra_completed)

    active_lines = _fetch_todo_txt_lines()
    active_contents = {_extract_content(ln) for ln in active_lines}

    orphaned: list[str] = []
    for ln in existing_active:
        if _extract_content(ln) in active_contents:
            continue  # covered by fresh active_lines
        task_id = _extract_task_id(ln)
        if task_id:
            # Had a Todoist ID but is no longer active — assume completed.
            # REST API v1 returns 404 for completed tasks so we can't verify.
            today = datetime.now().strftime("%Y-%m-%d")
            preserved.append(f"x {today} {ln}")
            typer.echo(f"✓ Marked complete (no longer in Todoist): {_extract_content(ln)}")
        else:
            orphaned.append(ln)

    all_lines = active_lines + preserved + orphaned
    tmp = output.parent / f".{output.name}.tmp"
    tmp.write_text("\n".join(all_lines) + ("\n" if all_lines else ""))
    tmp.replace(output)


def _sync_todo_txt(newly_completed: TodoistTask | None = None) -> None:
    """Regenerate the configured todo.txt file; silent no-op if unconfigured.

    Pass newly_completed when a task was just marked done so it gets written
    as an x-prefixed line before the active-task regeneration runs.
    """
    path = config_manager.get_todo_txt_path()
    if not path:
        return
    try:
        extra: list[str] = []
        if newly_completed is not None:
            api = TodoistAPI()
            projects_by_id = {p.id: p for p in api.get_projects()}
            project_name = _build_project_path(newly_completed.project_id, projects_by_id)
            client = (
                config_manager.get_todoist_project_mappings()
                .get(newly_completed.project_id, {})
                .get("client", "")
            )
            newly_completed.is_completed = True
            if not newly_completed.completed_at:
                newly_completed.completed_at = datetime.now().strftime("%Y-%m-%d")
            extra.append(format_task_as_todo_txt(newly_completed, project_name, client))
        write_todo_txt(path, extra_completed=extra)
    except Exception as e:
        typer.echo(f"⚠️  todo.txt sync failed: {e}")


@export_app.command("todo-txt")
def export_todo_txt(
    output_file: str | None = typer.Argument(None, help="Output file path (stdout if omitted)"),
):
    """Export all Todoist tasks to todo.txt format."""
    if not config_manager.get_todoist_token():
        typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.")
        raise typer.Exit(1) from None
    try:
        path = output_file or config_manager.get_todo_txt_path()
        if path:
            write_todo_txt(path)
            typer.echo(f"✅ Exported to {path}")
        else:
            for line in _fetch_todo_txt_lines():
                typer.echo(line)
    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


# ============================================================================
# TIME TRACKING HELPER FUNCTIONS
# ============================================================================


def sanitize_project_name(name: str) -> str:
    """Sanitize project name (remove emojis, special chars, normalize)."""
    # Remove emojis and special characters, keep alphanumeric and spaces
    cleaned = re.sub(r"[^\w\s-]", "", name)
    # Replace spaces with hyphens, strip
    cleaned = cleaned.strip().replace(" ", "-")
    # Remove multiple consecutive hyphens
    cleaned = re.sub(r"-+", "-", cleaned)
    # Remove leading/trailing hyphens
    cleaned = cleaned.strip("-")

    # If empty after cleaning, use a default
    return cleaned if cleaned else "general"


def build_bartib_project(project: str, client: str = "") -> str:
    """Build bartib project name encoding client and project.

    Format: "client::project" (client is optional). Tags belong in the entry
    description as #tag tokens — see append_tags_to_description().

    Args:
        project: Project name
        client: Client name (optional)

    Returns:
        Bartib project string, e.g. "acme-corp::my-project"
    """
    parts = []
    if client:
        parts.append(sanitize_project_name(client))
    parts.append(sanitize_project_name(project))
    return "::".join(parts)


def append_tags_to_description(description: str, tags: list[str] | None) -> str:
    """Append tags to a bartib description as #tag tokens.

    Tags already present in the description are not duplicated.
    """
    if not tags:
        return description
    _, existing = split_description_tags(description)
    new_tokens = [
        f"#{sanitize_project_name(t)}"
        for t in tags
        if t and sanitize_project_name(t) not in existing
    ]
    if not new_tokens:
        return description
    return f"{description} {' '.join(new_tokens)}".strip()


# Shared with the web UI's JS tagColor() — same colors, same hash.
TAG_PALETTE = [
    "#4fc3f7",
    "#81c784",
    "#ffb74d",
    "#f06292",
    "#ba68c8",
    "#4db6ac",
    "#ff8a65",
    "#a1887f",
    "#90a4ae",
    "#e6ee9c",
]

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def tag_color(tag: str) -> str:
    """Hex pill color for a tag: configured override, else a stable hash into TAG_PALETTE.

    Raises:
        ValueError: If a configured override is not a #rrggbb color.
    """
    override = config_manager.get_tag_colors().get(tag.lower())
    if override:
        if not HEX_COLOR_RE.match(override):
            raise ValueError(
                f"Invalid tag color {override!r} for tag {tag!r} in config; expected #rrggbb. "
                f"Fix it with: taskbridge config tag-color {tag} '#rrggbb'"
            )
        return override
    h = 0
    for ch in tag:
        h = (h * 31 + ord(ch)) & 0xFFFF
    return TAG_PALETTE[h % len(TAG_PALETTE)]


def format_tag_pill(tag: str) -> str:
    """Render a tag as a background-colored terminal pill.

    Styling is dropped automatically when output is not a TTY (typer.echo strips it).
    """
    hex_color = tag_color(tag).lstrip("#")
    r, g, b = (int(hex_color[i : i + 2], 16) for i in (0, 2, 4))
    luminance = 0.299 * r + 0.587 * g + 0.114 * b
    fg = (0, 0, 0) if luminance > 140 else (255, 255, 255)
    return typer.style(f" {tag} ", bg=(r, g, b), fg=fg)


def format_tag_pills(tags: list[str]) -> str:
    """Render a list of tags as space-separated pills."""
    return " ".join(format_tag_pill(t) for t in tags)


# Todoist priority (API int) -> flag color, matching Todoist's own p1/p2/p3 colors.
# Priority 1 (no flag) is left unstyled.
PRIORITY_COLOR: dict[int, tuple[int, int, int]] = {
    4: (235, 87, 87),  # p1 - red
    3: (242, 153, 74),  # p2 - orange
    2: (86, 156, 214),  # p3 - blue
}


def format_task_priority(text: str, priority: int) -> str:
    """Color text by Todoist priority; text passes through unstyled at priority 1."""
    color = PRIORITY_COLOR.get(priority)
    return typer.style(text, fg=color) if color else text


def split_description_tags(description: str) -> tuple[str, list[str]]:
    """Split a bartib description into (clean description, tags).

    Tags are whitespace-delimited #tag tokens anywhere in the description.
    """
    tags = []
    words = []
    for word in description.split():
        if len(word) > 1 and word.startswith("#"):
            tag = word[1:]
            if tag not in tags:
                tags.append(tag)
        else:
            words.append(word)
    return " ".join(words), tags


def format_duration(seconds: int) -> str:
    """Format seconds as human-readable duration."""
    if seconds == 0:
        return "0m"

    hours = seconds // 3600
    minutes = (seconds % 3600) // 60

    if hours > 0:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def parse_project_segments(
    project_name: str, known_clients: set[str] | None = None
) -> tuple[str, str, list[str]]:
    """Split a bartib project string into (client, project, tags).

    Format: "client::project::tag1,tag2"
    A bare project name with no '::' separator is ambiguous: it could be a flat,
    client-less bucket (e.g. "Inbox", "meetings") or a dropped "::project" suffix
    on an otherwise-known client. If it resolves to a name in known_clients, it is
    treated as the latter: ('client', '(other)', []). Otherwise it is treated as a
    flat bucket: ('(other)', project_name, []).
    Client names are normalized via configured aliases (case-insensitive).
    """
    parts = project_name.split("::")
    if len(parts) == 1:
        token = config_manager.resolve_client_name(parts[0])
        if known_clients and token in known_clients:
            return token, "(other)", []
        return "(other)", parts[0], []
    tags = [t for t in parts[2].split(",") if t] if len(parts) >= 3 else []
    client = config_manager.resolve_client_name(parts[0])
    project = config_manager.resolve_project_name(parts[1])
    return client, project, tags


@dataclass
class ReportEntry:
    """A single time-tracked entry for the report."""

    client: str
    project: str
    description: str
    seconds: int
    tags: list[str]


def build_report_entries(records: list[TaskTimeTracking], now: datetime) -> list[ReportEntry]:
    """Convert tracking records into flat report entries, crediting active sessions to now."""
    known_clients = {
        parse_project_segments(r.project_name)[0] for r in records if "::" in r.project_name
    }
    entries = []
    for record in records:
        start = record.started_at
        if start is None:
            continue
        end = record.stopped_at if record.stopped_at else now
        seconds = max(0, int((end - start).total_seconds()))
        if seconds == 0:
            continue
        client, project, tags = parse_project_segments(record.project_name, known_clients)
        description, desc_tags = split_description_tags(record.task_name)
        tags.extend(t for t in desc_tags if t not in tags)
        entries.append(
            ReportEntry(
                client=client,
                project=project,
                description=description,
                seconds=seconds,
                tags=tags,
            )
        )
    return entries


REPORT_WIDTH = 100
REPORT_DURATION_FIELD = 10


def _visible_len(text: str) -> int:
    """Return the display width of a string, ignoring ANSI escape sequences."""
    return len(re.sub(r"\x1b\[[0-9;]*m", "", text))


def _dotted_row(label: str, duration: str, *, bold: bool = False) -> str:
    """Render a bartib-style row: label, dot leaders, right-aligned duration."""
    label_area = REPORT_WIDTH - REPORT_DURATION_FIELD
    dots = "." * max(1, label_area - _visible_len(label))
    row = f"{label}{dots}{duration.rjust(REPORT_DURATION_FIELD)}"
    return typer.style(row, bold=True) if bold else row


def format_report(entries: list[ReportEntry]) -> str:
    """Format report entries into a bartib-style dotted, hierarchical text report."""
    if not entries:
        return "No tracked time found for this period."

    from collections import defaultdict

    total_seconds = sum(e.seconds for e in entries)

    client_seconds: dict[str, int] = defaultdict(int)
    project_seconds: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    desc_seconds: dict[str, dict[str, dict[str, int]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(int))
    )
    desc_tags: dict[str, dict[str, dict[str, list[str]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(list))
    )
    label_seconds: dict[str, int] = defaultdict(int)

    for entry in entries:
        client_seconds[entry.client] += entry.seconds
        project_seconds[entry.client][entry.project] += entry.seconds
        desc_seconds[entry.client][entry.project][entry.description] += entry.seconds
        entry_tags = desc_tags[entry.client][entry.project][entry.description]
        for tag in entry.tags:
            if tag not in entry_tags:
                entry_tags.append(tag)
            label_seconds[tag] += entry.seconds

    lines = []
    for client in sorted(client_seconds, key=lambda c: client_seconds[c], reverse=True):
        lines.append(_dotted_row(client, format_duration(client_seconds[client]), bold=True))

        projects = project_seconds[client]
        for project in sorted(projects, key=lambda p: projects[p], reverse=True):
            lines.append(_dotted_row(f"  {project}", format_duration(projects[project]), bold=True))
            descs = desc_seconds[client][project]
            for desc in sorted(descs, key=lambda d: descs[d], reverse=True):
                tags = desc_tags[client][project][desc]
                label = f"    {desc}"
                if tags:
                    label = f"{label}  {format_tag_pills(tags)}"
                lines.append(_dotted_row(label, format_duration(descs[desc])))
        lines.append("")

    if label_seconds:
        lines.append("Labels")
        for tag in sorted(label_seconds, key=lambda t: label_seconds[t], reverse=True):
            duration = format_duration(label_seconds[tag])
            lines.append(_dotted_row(f"  {format_tag_pill(tag)}", duration))
        lines.append("")

    lines.append(_dotted_row("Total", format_duration(total_seconds), bold=True))

    return "\n".join(lines)


def format_email_report(label: str, entries: list[ReportEntry]) -> str:
    """Format entries as a compact plain-text share-of-time summary for email.

    Clients show their fraction of total time and projects their fraction of the
    client's time, largest first; descriptions are listed without durations or tags.
    """
    if not entries:
        return "No tracked time found for this period."

    from collections import defaultdict

    total = sum(e.seconds for e in entries)
    clients: dict[str, int] = defaultdict(int)
    projects: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    descs: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for e in entries:
        clients[e.client] += e.seconds
        projects[e.client][e.project] += e.seconds
        descs[(e.client, e.project)][e.description] += e.seconds

    def largest_first(seconds: dict[str, int]) -> list[str]:
        return sorted(seconds, key=lambda k: seconds[k], reverse=True)

    lines = [f"{label} ({format_duration(total)})", ""]
    for client in largest_first(clients):
        lines.append(f"{client} {clients[client] / total:.2f}")
        for project in largest_first(projects[client]):
            lines.append(f"  - {project}: {projects[client][project] / clients[client]:.2f}")
            lines.extend(f"    - {d}" for d in largest_first(descs[(client, project)]))
    return "\n".join(lines)


def find_workday_gaps(
    records: list[TaskTimeTracking],
    work_start: datetime,
    work_end: datetime,
    now: datetime,
    min_minutes: int = 15,
) -> list[tuple[datetime, datetime]]:
    """Return untracked intervals within the work window.

    Args:
        records: Tracked sessions for the day (from parse_bartib_file).
        work_start: Beginning of the work window (naive datetime).
        work_end: End of the work window (naive datetime).
        now: Current time (used to cap active sessions without a stop time).
        min_minutes: Gaps shorter than this are ignored.

    Returns:
        List of (gap_start, gap_end) pairs sorted chronologically.
    """
    from datetime import timedelta

    intervals: list[tuple[datetime, datetime]] = []
    for r in records:
        if r.started_at is None:
            continue
        start = r.started_at
        end = r.stopped_at if r.stopped_at else now
        # Clamp to work window
        start = max(start, work_start)
        end = min(end, work_end)
        if start < end:
            intervals.append((start, end))

    intervals.sort(key=lambda x: x[0])

    # Merge overlapping intervals
    merged: list[list[datetime]] = []
    for s, e in intervals:
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])

    threshold = timedelta(minutes=min_minutes)
    gaps: list[tuple[datetime, datetime]] = []
    cursor = work_start
    for s, e in merged:
        if s - cursor >= threshold:
            gaps.append((cursor, s))
        cursor = max(cursor, e)
    if work_end - cursor >= threshold:
        gaps.append((cursor, work_end))

    return gaps


def split_gap_by_events(
    gap_start: datetime,
    gap_end: datetime,
    events: list,
) -> list[tuple[datetime, datetime, str | None]]:
    """Divide a gap into sub-blocks aligned with calendar event boundaries.

    Each returned tuple is (block_start, block_end, event_title_or_None).
    Blocks not covered by any event have title=None.

    Args:
        gap_start: Start of the untracked gap.
        gap_end: End of the untracked gap.
        events: List of CalendarEvent objects that may overlap the gap.
    """
    # Collect breakpoints from events that overlap the gap
    breakpoints: set[datetime] = {gap_start, gap_end}
    overlapping = []
    for ev in events:
        ev_s = max(ev.start, gap_start)
        ev_e = min(ev.end, gap_end)
        if ev_s < ev_e:
            breakpoints.add(ev_s)
            breakpoints.add(ev_e)
            overlapping.append(ev)

    sorted_pts = sorted(breakpoints)
    blocks: list[tuple[datetime, datetime, str | None]] = []
    for i in range(len(sorted_pts) - 1):
        b_start = sorted_pts[i]
        b_end = sorted_pts[i + 1]
        mid = b_start + (b_end - b_start) / 2
        title = None
        for ev in overlapping:
            if ev.start <= mid < ev.end:
                title = ev.title
                break
        blocks.append((b_start, b_end, title))

    return blocks


def get_recent_projects(bartib_file: str, limit: int = 20) -> list[str]:
    """Return the most recently used distinct bartib project names.

    Args:
        bartib_file: Path to the bartib activity file.
        limit: Maximum number of distinct project names to return.
    """
    projects: list[str] = []
    seen: set[str] = set()
    try:
        with open(bartib_file) as f:
            lines = f.readlines()
        for line in reversed(lines):
            line = line.strip()
            if not line:
                continue
            parts = line.split(" | ", 2)
            if len(parts) == 3:
                project = parts[1]
                if project not in seen:
                    seen.add(project)
                    projects.append(project)
                    if len(projects) >= limit:
                        break
    except OSError:
        pass
    return projects


def append_bartib_entry(project: str, description: str, start: datetime, end: datetime) -> None:
    """Append a completed time entry directly to the bartib file.

    Args:
        project: Bartib project string (e.g. "CHTC::htcondor").
        description: Activity description.
        start: Entry start time.
        end: Entry end time.

    Raises:
        RuntimeError: If BARTIB_FILE env var is not set.
    """
    import os

    bartib_file = os.environ.get("BARTIB_FILE")
    if not bartib_file:
        raise RuntimeError(
            "BARTIB_FILE environment variable is not set. "
            "Set it to the path of your bartib activity log."
        )
    start_str = start.strftime("%Y-%m-%d %H:%M")
    end_str = end.strftime("%Y-%m-%d %H:%M")
    line = f"{start_str} - {end_str} | {project} | {description}\n"
    with open(bartib_file, "a") as f:
        f.write(line)


def extend_bartib_entry(
    record: TaskTimeTracking,
    new_start: datetime | None = None,
    new_end: datetime | None = None,
) -> None:
    """Rewrite one bartib line to extend its start or end time.

    Matches the line by the record's original started_at, project_name, and task_name.
    Raises RuntimeError if BARTIB_FILE is not set or the line is not found.
    """
    import os

    bartib_file = os.environ.get("BARTIB_FILE")
    if not bartib_file:
        raise RuntimeError("BARTIB_FILE environment variable is not set.")

    assert record.started_at is not None
    old_start_str = record.started_at.strftime("%Y-%m-%d %H:%M")
    old_end_str = record.stopped_at.strftime("%Y-%m-%d %H:%M") if record.stopped_at else None

    # Build the original time prefix to match against
    old_time_prefix = f"{old_start_str} - {old_end_str}" if old_end_str else old_start_str

    start_str = (new_start or record.started_at).strftime("%Y-%m-%d %H:%M")
    end_dt = new_end or record.stopped_at
    end_str = end_dt.strftime("%Y-%m-%d %H:%M") if end_dt else None
    new_time = f"{start_str} - {end_str}" if end_str else start_str
    new_line = f"{new_time} | {record.project_name} | {record.task_name}\n"

    target = f"{old_time_prefix} | {record.project_name} | {record.task_name}"

    lines = Path(bartib_file).read_text().splitlines(keepends=True)
    replaced = False
    for i, line in enumerate(lines):
        if line.rstrip("\n") == target:
            lines[i] = new_line
            replaced = True
            break

    if not replaced:
        raise RuntimeError(f"Could not find bartib entry to extend: {target}")

    Path(bartib_file).write_text("".join(lines))


def parse_bartib_file(from_dt: datetime, to_dt: datetime) -> list[TaskTimeTracking]:
    """Parse the bartib activity file and return records whose start time is in [from_dt, to_dt).

    Reads the file path from the BARTIB_FILE environment variable.
    Raises RuntimeError if BARTIB_FILE is not set.
    """
    import os

    bartib_file = os.environ.get("BARTIB_FILE")
    if not bartib_file:
        raise RuntimeError(
            "BARTIB_FILE environment variable is not set. "
            "Set it to the path of your bartib activity log."
        )

    records: list[TaskTimeTracking] = []
    with open(bartib_file) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            parts = line.split(" | ", 2)
            if len(parts) != 3:
                continue
            time_part, project_name, task_name = parts[0], parts[1], parts[2]

            # Active session: "YYYY-MM-DD HH:MM"
            # Completed session: "YYYY-MM-DD HH:MM - YYYY-MM-DD HH:MM"
            if " - " in time_part:
                start_str, stop_str = time_part.split(" - ", 1)
                started_at = datetime.strptime(start_str.strip(), "%Y-%m-%d %H:%M")
                stopped_at = datetime.strptime(stop_str.strip(), "%Y-%m-%d %H:%M")
            else:
                started_at = datetime.strptime(time_part.strip(), "%Y-%m-%d %H:%M")
                stopped_at = None

            if started_at < from_dt or started_at >= to_dt:
                continue

            records.append(
                TaskTimeTracking(
                    project_name=project_name,
                    task_name=task_name,
                    started_at=started_at,
                    stopped_at=stopped_at,
                )
            )
    return records


# ----------------------------------------------------------------------------
# Task-name cleanup: merge near-duplicate descriptions in bartib history
# ----------------------------------------------------------------------------


@dataclass
class CleanupVariant:
    """One spelling of a task name within a project, with its tracked totals."""

    name: str
    count: int
    seconds: int
    last_used: datetime


@dataclass
class CleanupCluster:
    """Near-duplicate task names in one report group (client, project)."""

    client: str
    project: str
    variants: list[CleanupVariant]  # most tracked time first; [0] is the suggested canonical name

    @property
    def seconds(self) -> int:
        return sum(v.seconds for v in self.variants)


@dataclass
class _BartibEntry:
    line_no: int
    time_part: str
    project: str
    description: str
    seconds: int
    start: datetime


def bartib_file_path() -> Path:
    """Path of the bartib activity file from BARTIB_FILE; RuntimeError if unset."""
    import os

    bartib_file = os.environ.get("BARTIB_FILE")
    if not bartib_file:
        raise RuntimeError(
            "BARTIB_FILE environment variable is not set. "
            "Set it to the path of your bartib activity log."
        )
    return Path(bartib_file)


def _parse_bartib_entries(lines: list[str], now: datetime) -> list[_BartibEntry]:
    """Entry lines of a bartib file; comments, blanks and malformed lines are skipped.

    A running entry (no stop time) is credited up to `now`.
    """
    entries = []
    for line_no, line in enumerate(lines):
        parts = line.strip().split(" | ", 2)
        if len(parts) != 3:
            continue
        time_part, project, description = parts
        try:
            start_str, _, stop_str = time_part.partition(" - ")
            start = datetime.strptime(start_str.strip(), "%Y-%m-%d %H:%M")
            stop = datetime.strptime(stop_str.strip(), "%Y-%m-%d %H:%M") if stop_str else now
        except ValueError:
            continue
        seconds = max(0, int((stop - start).total_seconds()))
        entries.append(_BartibEntry(line_no, time_part, project, description, seconds, start))
    return entries


def _report_group_resolver(entries: list[_BartibEntry]):
    """Return a function mapping a raw bartib project to its report group (client, project).

    Mirrors build_report_entries so that two raw spellings the report shows as one
    project (client aliases, dropped suffixes) are treated as one here as well.
    """
    known_clients = {parse_project_segments(e.project)[0] for e in entries if "::" in e.project}

    def group_of(project: str) -> tuple[str, str]:
        client, name, _ = parse_project_segments(project, known_clients)
        return client, name

    return group_of


def _collect_cleanup_variants(
    lines: list[str], now: datetime
) -> dict[tuple[str, str], dict[str, CleanupVariant]]:
    """Task names per report group (client, project), compared without their #tags."""
    entries = _parse_bartib_entries(lines, now)
    group_of = _report_group_resolver(entries)

    stats: dict[tuple[str, str], dict[str, CleanupVariant]] = {}
    for entry in entries:
        name, _ = split_description_tags(entry.description)
        if not name:
            continue
        variants = stats.setdefault(group_of(entry.project), {})
        variant = variants.setdefault(name, CleanupVariant(name, 0, 0, entry.start))
        variant.count += 1
        variant.seconds += entry.seconds
        variant.last_used = max(variant.last_used, entry.start)
    return stats


def find_cleanup_clusters(
    lines: list[str], now: datetime, threshold: float = DEFAULT_SIMILARITY_THRESHOLD
) -> list[CleanupCluster]:
    """Clusters of near-duplicate task names, biggest tracked time first.

    Names are compared without their #tags and only within one report group.
    """
    clusters = []
    for (client, project), variants in _collect_cleanup_variants(lines, now).items():
        ordered = sorted(variants.values(), key=lambda v: (-v.seconds, -v.count, v.name))
        for group in cluster_similar_names([v.name for v in ordered], threshold):
            clusters.append(CleanupCluster(client, project, [variants[n] for n in group]))
    clusters.sort(key=lambda c: (-c.seconds, c.client, c.project, c.variants[0].name))
    return clusters


def apply_cleanup_mapping(
    lines: list[str], mapping: dict[tuple[str, str, str], str], now: datetime
) -> tuple[list[str], int]:
    """Rename task names in bartib lines; return (new lines, number of entries changed).

    `mapping` is {(client, project, old name): new name}, with the group as returned
    by the report. Each entry keeps its own #tags, time range and raw project string;
    every other line is returned untouched.
    """
    entries = _parse_bartib_entries(lines, now)
    group_of = _report_group_resolver(entries)

    new_lines = list(lines)
    changed = 0
    for entry in entries:
        name, tags = split_description_tags(entry.description)
        client, project = group_of(entry.project)
        new_name = mapping.get((client, project, name))
        if new_name is None or new_name == name:
            continue
        original = lines[entry.line_no]
        ending = original[len(original.rstrip("\r\n")) :]
        description = " ".join([new_name, *(f"#{t}" for t in tags)])
        new_lines[entry.line_no] = f"{entry.time_part} | {entry.project} | {description}{ending}"
        changed += 1
    return new_lines, changed


def rename_bartib_tasks(
    mapping: dict[tuple[str, str, str], str], now: datetime
) -> tuple[int, Path | None]:
    """Apply a task-name mapping to the bartib file, after backing it up.

    The file is re-read here, so entries added since the mapping was built are
    renamed too. Returns (entries changed, backup path); no backup when nothing changed.
    """
    import shutil

    path = bartib_file_path()
    lines = path.read_text().splitlines(keepends=True)
    new_lines, changed = apply_cleanup_mapping(lines, mapping, now)
    if not changed:
        return 0, None
    backup = path.with_name(f"{path.name}.bak-{now:%Y%m%d-%H%M%S}")
    shutil.copy2(path, backup)
    path.write_text("".join(new_lines))
    return changed, backup


def stop_tracking_internal(tracking: TaskTimeTracking) -> tuple[bool, int]:
    """Stop bartib tracking and update records.

    Returns:
        tuple[bool, int]: (success, duration_in_seconds)
    """
    try:
        bartib = BartibIntegration()
        bartib.stop_tracking()

        # Calculate duration from started_at stored in database
        stopped_at = datetime.now()
        duration = 0
        if tracking.started_at:
            duration = int((stopped_at - tracking.started_at).total_seconds())

        # Update database
        db.update_tracking_record(tracking, stopped_at=stopped_at)

        # Add comment to Todoist if linked to a real task
        if is_real_todoist_task_id(tracking.todoist_task_id) and duration > 0:
            try:
                api = TodoistAPI()
                formatted_time = format_duration(duration)
                api.create_comment(tracking.todoist_task_id, f"⏱️ Tracked {formatted_time}")
            except Exception:
                pass  # Don't fail if comment fails

        return True, duration

    except Exception:
        return False, 0


# ============================================================================
# TIME TRACKING COMMANDS
# ============================================================================


@time_app.command("start")
def time_start(
    task: str | None = typer.Option(None, "--task", "-t", help="Todoist task ID to link"),
    note: str | None = typer.Option(None, "--note", "-n", help="Note/description for tracking"),
):
    """Start time tracking, optionally linked to a Todoist task."""
    try:
        bartib = BartibIntegration()

        # Check for active tracking
        active = db.get_active_tracking()
        if active:
            # Auto-stop previous tracking
            if active.todoist_task_id != task:
                typer.echo(
                    f"⏹️  Stopping previous tracking: {active.task_name} ({active.project_name})"
                )
                success, duration = stop_tracking_internal(active)
                if success:
                    typer.echo(f"   ✅ Tracked {format_duration(duration)}")
            else:
                typer.echo("⚠️  Already tracking this task")
                return

        # If task ID provided, link to Todoist
        if task:
            if not config_manager.get_todoist_token():
                typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.")
                raise typer.Exit(1) from None

            api = TodoistAPI()
            todoist_task = api.get_task(task)

            if not todoist_task:
                typer.echo(f"❌ Task {task} not found in Todoist")
                raise typer.Exit(1) from None

            # Get project name (manual mapping → hierarchy inference)
            project_name, client_name = resolve_project_info(todoist_task.project_id, api)
            bartib_project = build_bartib_project(project_name, client_name)

            # Use task content as description if not provided
            if not note:
                note = todoist_task.content
            note = append_tags_to_description(note, todoist_task.labels)

            # Start bartib tracking
            bartib.start_tracking(description=note, project=bartib_project)

            # Save to database
            db.create_tracking_record(
                todoist_task_id=task,
                project_name=bartib_project,
                task_name=note,
                started_at=datetime.now(),
            )

            typer.echo(f"▶️  Started tracking: {todoist_task.content}")
            typer.echo(f"   📁 Project: {bartib_project}")
            typer.echo(f"   🔗 Task ID: {task}")

        else:
            # Generic tracking without Todoist link
            if not note:
                note = typer.prompt("What are you working on?")

            # Use a default project for generic tracking
            bartib.start_tracking(description=note, project="taskbridge")
            typer.echo(f"▶️  Started tracking: {note}")
            typer.echo("   ℹ️  Use --task to link to a Todoist task")

    except RuntimeError as e:
        typer.echo(f"❌ Bartib error: {e}")
        typer.echo("   Make sure bartib is installed: https://github.com/nikolassv/bartib")
        raise typer.Exit(1) from None
    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


@time_app.command("stop")
def time_stop():
    """Stop active time tracking."""
    try:
        # Check for active tracking
        active = db.get_active_tracking()

        if not active:
            typer.echo("⚠️  No active tracking session")
            return

        typer.echo(f"⏹️  Stopping: {active.task_name} ({active.project_name})")

        # Stop tracking
        success, duration = stop_tracking_internal(active)

        if success:
            typer.echo(f"✅ Tracked {format_duration(duration)}")
            if active.todoist_task_id:
                typer.echo(f"   🔗 Linked to task: {active.todoist_task_id}")
        else:
            typer.echo("⚠️  Warning: Could not stop bartib tracking")

    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


@time_app.command("current")
def time_current():
    """Show the active tracking session as a single line (for shell prompts).

    Prints "task · project · elapsed" and exits 0 when tracking is active.
    Prints nothing to stdout and exits 1 when idle, so prompt integrations
    (e.g. starship custom modules) can hide the segment.
    """
    active = db.get_active_tracking()

    if not active or not active.started_at:
        typer.echo("No active tracking session", err=True)
        raise typer.Exit(1)

    elapsed = max(0, int((datetime.now() - active.started_at).total_seconds()))
    typer.echo(f"▶ {active.task_name} · {active.project_name} · {format_duration(elapsed)}")


@time_app.command("list")
def time_list(
    project: str | None = typer.Option(None, "--project", "-p", help="Filter by project"),
    days: int = typer.Option(7, "--days", "-d", help="Number of days to show"),
):
    """List recent time tracking activities."""
    try:
        from datetime import timedelta

        bartib = BartibIntegration()

        if days == 1:
            output = bartib.list_activities(project=project, today=True)
        else:
            from_date = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
            output = bartib.list_activities(project=project, from_date=from_date)

        if not output.strip():
            typer.echo(f"No activities found in the last {days} days")
            return

        typer.echo(f"\n⏱️  Activities (last {days} days):")
        typer.echo(output)

    except RuntimeError as e:
        typer.echo(f"❌ Bartib error: {e}")
        raise typer.Exit(1) from None
    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


@time_app.command("tags")
def time_tags():
    """List all tags used across time-tracked entries, with total tracked time."""
    try:
        records = parse_bartib_file(datetime.min, datetime.max)
    except RuntimeError as e:
        typer.echo(f"❌ {e}")
        raise typer.Exit(1) from None

    entries = build_report_entries(records, now=datetime.now())

    tag_seconds: dict[str, int] = {}
    for entry in entries:
        for tag in entry.tags:
            tag_seconds[tag] = tag_seconds.get(tag, 0) + entry.seconds

    if not tag_seconds:
        typer.echo("No tags found.")
        return

    typer.echo(f"Found {len(tag_seconds)} tag(s):")
    for tag in sorted(tag_seconds, key=str.lower):
        typer.echo(f"  {format_tag_pill(tag)}  {format_duration(tag_seconds[tag])}")


def review_cleanup_cluster(cluster: CleanupCluster, position: str) -> dict[str, str] | None:
    """Ask the user what to do with one cluster of similar task names.

    Returns {old name: new name} for the merge the user accepted, {} to skip the
    cluster, or None to stop reviewing.
    """
    variants = cluster.variants
    canonical = variants[0].name
    selected = set(range(len(variants)))
    while True:
        typer.echo(f"\n[{position}] {cluster.client} / {cluster.project}")
        for i, v in enumerate(variants):
            box = "x" if i in selected else " "
            arrow = "→" if v.name == canonical else " "
            noun = "entry" if v.count == 1 else "entries"
            typer.echo(
                f"  {i + 1}. [{box}] {arrow} {v.name}  "
                f"({v.count} {noun}, {format_duration(v.seconds)})"
            )
        typer.echo(f"  Merge into: {canonical}")
        choice = (
            typer.prompt(
                f"  [y]es  [n]o  [1-{len(variants)}] use that name  "
                "[e]dit name  [s]elect variants  [q]uit",
                default="n",
                show_default=False,
            )
            .strip()
            .lower()
        )

        if choice in ("y", "yes"):
            mapping = {
                variants[i].name: canonical
                for i in sorted(selected)
                if variants[i].name != canonical
            }
            if mapping:
                return mapping
            typer.echo("  Nothing to merge: select a variant other than the new name.")
        elif choice in ("n", "no", "skip"):
            return {}
        elif choice in ("q", "quit"):
            return None
        elif choice.isdigit() and 1 <= int(choice) <= len(variants):
            canonical = variants[int(choice) - 1].name
            selected.add(int(choice) - 1)
        elif choice in ("e", "edit"):
            clean = _valid_task_name(typer.prompt("  New name"))
            if clean is None:
                typer.echo("  The name must be non-empty and contain no #tags.")
            else:
                canonical = clean
        elif choice in ("s", "select"):
            try:
                picks = {
                    int(x) - 1
                    for x in typer.prompt("  Merge which (e.g. 1,3)").replace(",", " ").split()
                }
            except ValueError:
                picks = set()
            if not picks or not all(0 <= p < len(variants) for p in picks):
                typer.echo(f"  Enter numbers between 1 and {len(variants)}.")
            else:
                selected = picks
                names = {v.name for v in variants}
                if canonical in names and canonical not in {variants[i].name for i in selected}:
                    canonical = variants[min(selected)].name
        else:
            typer.echo("  Unrecognized choice.")


def _valid_task_name(raw: str) -> str | None:
    """The cleaned task name, or None if it is empty or carries #tags (tags stay per entry)."""
    clean, tags = split_description_tags(raw)
    return clean if clean and not tags else None


def compose_cleanup_mappings(
    first: dict[tuple[str, str, str], str], second: dict[tuple[str, str, str], str]
) -> dict[tuple[str, str, str], str]:
    """One mapping equal to applying `first`, then `second` (keyed on post-`first` names)."""
    result = {
        (client, project, old): second.get((client, project, new), new)
        for (client, project, old), new in first.items()
    }
    for key, new in second.items():
        result.setdefault(key, new)
    return result


_FZF_INDEXED = ("--delimiter", "\t", "--with-nth", "2..")


def _pick_indexed(rows: list[str], **fzf_kwargs) -> list[int] | None:
    """Show rows in fzf and return the chosen row indexes; None if cancelled.

    Rows are shown without their index, so names containing any text map back safely.
    """
    lines = [f"{i}\t{row}" for i, row in enumerate(rows)]
    chosen = _run_fzf(lines, fzf_args(browse_keys=True, extra_args=_FZF_INDEXED, **fzf_kwargs))
    return [int(line.split("\t", 1)[0]) for line in chosen] if chosen else None


def _pick_manual_merge(
    client: str, project: str, variants: list[CleanupVariant]
) -> dict[tuple[str, str, str], str]:
    """Let the user mark names that are one task and choose the name to keep.

    Returns {(client, project, old name): kept name}; empty if cancelled or nothing to merge.
    """
    names = sorted(variants, key=lambda v: v.name.casefold())  # similar names sit together
    rows = [
        f"{v.name}  ({v.count} {'entry' if v.count == 1 else 'entries'}, "
        f"{format_duration(v.seconds)}, last {v.last_used:%Y-%m-%d})"
        for v in names
    ]
    picked = _pick_indexed(
        rows,
        prompt="Same task: ",
        header=f"{client} / {project}\nMark every name that is the same task",
        multi=True,
    )
    if picked is None:
        return {}
    if len(picked) < 2:
        typer.echo("  Mark at least two names (x), then press enter.")
        return {}

    chosen = sorted((names[i] for i in picked), key=lambda v: (-v.seconds, -v.count, v.name))
    choice = _pick_indexed(
        [v.name for v in chosen] + ["✏  Type a new name…"],
        prompt="Keep name: ",
        header="Which name should these entries use?",
    )
    if choice is None:
        return {}
    if choice[0] < len(chosen):
        keep = chosen[choice[0]].name
    else:
        keep = None
        while keep is None:
            raw = typer.prompt("  New name (empty to cancel)", default="", show_default=False)
            if not raw.strip():
                return {}
            keep = _valid_task_name(raw)
            if keep is None:
                typer.echo("  The name must contain no #tags.")
    merged = {(client, project, v.name): keep for v in chosen if v.name != keep}
    if merged:
        typer.echo(f"  Merging {len(chosen)} names into: {keep}")
    return merged


def browse_cleanup_merges(
    lines: list[str], mapping: dict[tuple[str, str, str], str], now: datetime
) -> dict[tuple[str, str, str], str]:
    """fzf loop: pick a project, mark names that are one task, pick the name to keep.

    Names are shown as they will be after `mapping`, so earlier decisions are visible.
    Returns `mapping` extended with the new merges; Esc at the project list ends the loop.
    """
    mapping = dict(mapping)
    while True:
        current, _ = apply_cleanup_mapping(lines, mapping, now)
        groups = {
            key: list(variants.values())
            for key, variants in _collect_cleanup_variants(current, now).items()
            if len(variants) > 1
        }
        if not groups:
            typer.echo("No project has more than one task name left to merge.")
            return mapping
        keys = sorted(groups, key=lambda k: (-sum(v.seconds for v in groups[k]), k))
        rows = [
            f"{client} / {project}  ·  {len(groups[(client, project)])} names, "
            f"{format_duration(sum(v.seconds for v in groups[(client, project)]))}"
            for client, project in keys
        ]
        picked = _pick_indexed(
            rows,
            prompt="Project: ",
            header="Pick a project to merge task names in; esc when done",
        )
        if picked is None:
            return mapping
        client, project = keys[picked[0]]
        step = _pick_manual_merge(client, project, groups[(client, project)])
        mapping = compose_cleanup_mappings(mapping, step)


@time_app.command("cleanup")
def time_cleanup(
    threshold: float = typer.Option(
        DEFAULT_SIMILARITY_THRESHOLD,
        "--threshold",
        min=0.5,
        max=1.0,
        help="Name similarity (0.5-1.0) needed to propose a merge; higher is stricter",
    ),
    manual: bool = typer.Option(
        False,
        "--manual",
        help="Skip the suggestions and go straight to picking names to merge by hand (fzf)",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Review and preview the changes, but never write the file"
    ),
):
    """Interactively merge duplicate task names in the bartib log.

    First proposes groups of similar names (compared within one client/project, ignoring
    case, punctuation and #tags; names that differ only in numbers are never proposed),
    then offers an fzf picker over every name in a project for duplicates no string
    matching can find. You decide each merge, then confirm a summary. Matching entries
    are rewritten to the chosen name (keeping their #tags and times), so reports show
    them as one task. The bartib file is backed up first.
    """
    now = datetime.now()
    try:
        lines = bartib_file_path().read_text().splitlines(keepends=True)
    except (RuntimeError, OSError) as e:
        typer.echo(f"❌ {e}")
        raise typer.Exit(1) from None

    mapping: dict[tuple[str, str, str], str] = {}
    browse = manual
    if not manual:
        clusters = find_cleanup_clusters(lines, now, threshold)
        stopped = False
        if clusters:
            typer.echo(f"Found {len(clusters)} group(s) of similar task names.")
        else:
            typer.echo("No similar task names found.")
        for i, cluster in enumerate(clusters, 1):
            decision = review_cleanup_cluster(cluster, f"{i}/{len(clusters)}")
            if decision is None:
                stopped = True
                break
            for old, new in decision.items():
                mapping[(cluster.client, cluster.project, old)] = new
        browse = not stopped and typer.confirm(
            "\nBrowse all task names to merge more by hand (fzf)?", default=False
        )
    if browse:
        mapping = browse_cleanup_merges(lines, mapping, now)

    if not mapping:
        typer.echo("\nNothing to merge.")
        return

    _, changed = apply_cleanup_mapping(lines, mapping, now)
    typer.echo("\nPlanned renames:")
    for (client, project, old), new in mapping.items():
        typer.echo(f"  {client} / {project}: {old} → {new}")
    typer.echo(f"{changed} bartib entr{'y' if changed == 1 else 'ies'} would be rewritten.")

    if dry_run:
        typer.echo("Dry run: nothing written.")
        return
    if not typer.confirm("Rewrite the bartib file?", default=False):
        typer.echo("Cancelled; nothing written.")
        return

    changed, backup = rename_bartib_tasks(mapping, now)
    typer.echo(f"✅ Rewrote {changed} entr{'y' if changed == 1 else 'ies'}.")
    if backup:
        typer.echo(f"   Backup: {backup}")


def month_range(spec: str, today: datetime) -> tuple[datetime, datetime]:
    """First and last day of the month named by `spec`, relative to `today`.

    `spec` is "current", a month number ("10"), or "YYYY-MM". A bare month number
    means its most recent occurrence that is not after the current month, so in
    November 2026 "10" is October 2026 and "12" is December 2025.

    Raises:
        ValueError: If `spec` is none of those forms or the month is not 1-12.
    """
    import calendar

    spec = spec.strip()
    if spec == "current":
        year, month = today.year, today.month
    elif re.fullmatch(r"\d{4}-\d{1,2}", spec):
        year, month = (int(part) for part in spec.split("-"))
    elif re.fullmatch(r"\d{1,2}", spec):
        month = int(spec)
        year = today.year if month <= today.month else today.year - 1
    else:
        raise ValueError(f"Invalid month {spec!r}: use a number 1-12 or YYYY-MM")
    if not 1 <= month <= 12:
        raise ValueError(f"Invalid month {spec!r}: month must be between 1 and 12")
    last_day = calendar.monthrange(year, month)[1]
    return datetime(year, month, 1), datetime(year, month, last_day)


class _BareMonthCommand(TyperCommand):
    """Lets `--month` stand alone: with no value (end of line or another option next) it means
    the current month. Typer has no optional-value options, so the value is filled in before
    parsing."""

    def parse_args(self, ctx, args):
        args = list(args)
        for i, arg in enumerate(args):
            if arg == "--month" and (i + 1 == len(args) or args[i + 1].startswith("-")):
                args.insert(i + 1, "current")
        return super().parse_args(ctx, args)


@time_app.command("report", cls=_BareMonthCommand)
def time_report(
    date: str | None = typer.Option(None, "--date", help="Report for a specific date (YYYY-MM-DD)"),
    from_date: str | None = typer.Option(None, "--from", help="Start date (YYYY-MM-DD)"),
    to_date: str | None = typer.Option(None, "--to", help="End date (YYYY-MM-DD, inclusive)"),
    week: bool = typer.Option(False, "--week", help="Report for the current Mon–Sun week"),
    month: str | None = typer.Option(
        None,
        "--month",
        metavar="[MONTH]",
        help=(
            "Report for a whole month: bare --month is the current month, --month 10 the most "
            "recent October (not in the future), --month 2025-10 an exact month"
        ),
    ),
    email: bool = typer.Option(
        False,
        "--email",
        help="Compact plain-text summary (shares of time, no durations) for pasting into email",
    ),
):
    """Daily summary report grouped by client and project."""
    from datetime import timedelta

    try:
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

        if month is not None and (week or date or from_date or to_date):
            raise ValueError("--month cannot be combined with --week, --date, --from or --to")

        if month is not None:
            start, end_day = month_range(month, today)
        elif week:
            start = today - timedelta(days=today.weekday())  # Monday
            end_day = start + timedelta(days=6)  # Sunday
        elif from_date or to_date:
            start = datetime.strptime(from_date, "%Y-%m-%d") if from_date else today
            end_day = datetime.strptime(to_date, "%Y-%m-%d") if to_date else today
        elif date:
            start = datetime.strptime(date, "%Y-%m-%d")
            end_day = start
        else:
            start = today
            end_day = today

        end = end_day + timedelta(days=1)  # exclusive upper bound
        label = (
            start.strftime("%Y-%m-%d")
            if start == end_day
            else (f"{start.strftime('%Y-%m-%d')} – {end_day.strftime('%Y-%m-%d')}")
        )

        records = parse_bartib_file(start, end)
        entries = build_report_entries(records, now=datetime.now())
        if email:
            typer.echo(format_email_report(label, entries))
            return
        report = format_report(entries)

        typer.echo(f"Report: {label}\n")

        if start != end_day:
            from collections import defaultdict

            day_seconds: dict[str, int] = defaultdict(int)
            for r in records:
                if r.started_at:
                    day_key = r.started_at.strftime("%Y-%m-%d")
                    r_end = r.stopped_at or datetime.now()
                    day_seconds[day_key] += max(0, int((r_end - r.started_at).total_seconds()))

            typer.echo("Daily")
            cursor = start
            while cursor <= end_day:
                day_key = cursor.strftime("%Y-%m-%d")
                secs = day_seconds.get(day_key, 0)
                hours = secs / 3600
                day_label = cursor.strftime("%a %Y-%m-%d")
                gap_marker = "  ← no time logged" if secs == 0 and cursor < today else ""
                typer.echo(f"  {day_label}  {hours:.1f}h{gap_marker}")
                cursor += timedelta(days=1)
            typer.echo("")

        typer.echo(report)

    except (ValueError, RuntimeError) as e:
        typer.echo(f"❌ {e}")
        raise typer.Exit(1) from None


@time_app.command("fill")
def time_fill(
    date: str | None = typer.Option(
        None, "--date", help="Date to fill gaps for (YYYY-MM-DD, default: today)"
    ),
    work_start: str = typer.Option("08:00", "--start", help="Start of workday (HH:MM)"),
    work_end: str = typer.Option("16:00", "--end", help="End of workday (HH:MM)"),
    no_gcal: bool = typer.Option(False, "--no-gcal", help="Skip Google Calendar lookup"),
    min_gap: int = typer.Option(15, "--min-gap", help="Minimum gap size in minutes to fill"),
):
    """Interactively fill time tracking gaps, optionally using Google Calendar events."""
    import os
    from datetime import timedelta

    bartib_file = os.environ.get("BARTIB_FILE")
    if not bartib_file:
        typer.echo("❌ BARTIB_FILE environment variable is not set.")
        raise typer.Exit(1) from None

    # Resolve target date
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    if date:
        try:
            target_date = datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            typer.echo(f"❌ Invalid date format: {date} (expected YYYY-MM-DD)")
            raise typer.Exit(1) from None
    else:
        target_date = today

    # Parse work window
    try:
        ws_h, ws_m = (int(x) for x in work_start.split(":"))
        we_h, we_m = (int(x) for x in work_end.split(":"))
    except (ValueError, TypeError):
        typer.echo("❌ Invalid time format (expected HH:MM)")
        raise typer.Exit(1) from None

    window_start = target_date.replace(hour=ws_h, minute=ws_m, second=0, microsecond=0)
    window_end = target_date.replace(hour=we_h, minute=we_m, second=0, microsecond=0)
    now = datetime.now()

    typer.echo(
        f"\nFilling time gaps for {target_date.strftime('%Y-%m-%d')}  ({work_start} – {work_end})"
    )

    # Load tracked sessions for the day
    try:
        records = parse_bartib_file(window_start, window_start + timedelta(days=1))
    except RuntimeError as e:
        typer.echo(f"❌ {e}")
        raise typer.Exit(1) from None

    gaps = find_workday_gaps(records, window_start, window_end, now=now, min_minutes=min_gap)

    if not gaps:
        typer.echo("✅ No gaps found — workday appears fully tracked.")
        return

    total_gap_mins = sum(int((e - s).total_seconds() / 60) for s, e in gaps)
    typer.echo(
        f"Found {len(gaps)} gap(s) totalling {total_gap_mins // 60}h {total_gap_mins % 60}m\n"
    )

    # Optionally fetch calendar events
    cal_events: list = []
    gcal_creds = config_manager.get_gcal_credentials_path()
    if not no_gcal and gcal_creds:
        typer.echo("Fetching calendar events...")
        try:
            from taskbridge.gcal_integration import GoogleCalendarClient

            gcal = GoogleCalendarClient(
                credentials_path=gcal_creds,
                token_path=config_manager.get_gcal_token_path(),
            )
            cal_events = gcal.get_events(target_date, config_manager.get_gcal_calendar_id())
            typer.echo(f"Found {len(cal_events)} calendar event(s)\n")
        except Exception as e:
            typer.echo(f"⚠️  Could not fetch calendar events: {e}")
            typer.echo("   Continuing without calendar suggestions.\n")
    elif not no_gcal and not config_manager.get_gcal_credentials_path():
        typer.echo(
            "ℹ️  Google Calendar not configured. Run 'taskbridge config gcal' to set up.\n"
            "   Continuing without calendar suggestions.\n"
        )

    recent_projects = get_recent_projects(bartib_file)
    last_project: str | None = recent_projects[0] if recent_projects else None

    # Pre-sort records for before/after lookup
    sorted_records = sorted(
        (r for r in records if r.started_at),
        key=lambda r: r.started_at,
    )

    def _fmt_record(r: TaskTimeTracking) -> str:
        start = r.started_at.strftime("%H:%M") if r.started_at else "?"
        end = r.stopped_at.strftime("%H:%M") if r.stopped_at else "now"
        return f"{r.project_name}  {r.task_name}  ({start} – {end})"

    filled_count = 0
    for gap_idx, (gap_start_dt, gap_end_dt) in enumerate(gaps, 1):
        gap_mins = int((gap_end_dt - gap_start_dt).total_seconds() / 60)
        typer.echo(
            f"── Gap {gap_idx} of {len(gaps)} "
            f"({gap_start_dt.strftime('%H:%M')} – {gap_end_dt.strftime('%H:%M')}, "
            f"{gap_mins // 60}h {gap_mins % 60}m) {'─' * 20}"
        )

        before = next(
            (r for r in reversed(sorted_records) if r.stopped_at and r.stopped_at <= gap_start_dt),
            None,
        )
        after = next(
            (r for r in sorted_records if r.started_at and r.started_at >= gap_end_dt),
            None,
        )
        if before:
            typer.echo(f"  Before: {_fmt_record(before)}")
        if after:
            typer.echo(f"  After:  {_fmt_record(after)}")
        if before or after:
            typer.echo("")

        # Find calendar events overlapping this gap
        overlapping = [ev for ev in cal_events if ev.start < gap_end_dt and ev.end > gap_start_dt]
        if overlapping:
            typer.echo("  Calendar events:")
            letters = "abcdefghijklmnopqrstuvwxyz"
            for i, ev in enumerate(overlapping):
                ev_s = max(ev.start, gap_start_dt)
                ev_e = min(ev.end, gap_end_dt)
                ev_mins = int((ev_e - ev_s).total_seconds() / 60)
                label = letters[i] if i < len(letters) else str(i + 1)
                typer.echo(
                    f"    {label}) {ev.title:<38} "
                    f"{ev.start.strftime('%H:%M')} – {ev.end.strftime('%H:%M')} "
                    f"({ev_mins}m)"
                )

        # Ask how to handle this gap
        options: list[str] = []
        if before:
            options.append("b) Extend before")
        if after:
            options.append("a) Extend after")
        if overlapping:
            options.append("s) Split by calendar events")
        options.extend(["f) Fill as one block", "k) Skip", "q) Quit"])
        default = "b" if before else ("a" if after else "f")
        typer.echo("\n  " + "   ".join(options))
        choice = typer.prompt("  Choice", default=default).strip().lower()

        if choice == "q":
            typer.echo("Quitting.")
            return
        if choice == "k":
            typer.echo("  Skipped.\n")
            continue
        if choice == "b" and before:
            try:
                extend_bartib_entry(before, new_end=gap_end_dt)
                typer.echo(f"  ✓ Extended '{before.task_name}' to {gap_end_dt.strftime('%H:%M')}\n")
                filled_count += 1
            except RuntimeError as e:
                typer.echo(f"  ❌ {e}\n")
            continue
        if choice == "a" and after:
            try:
                extend_bartib_entry(after, new_start=gap_start_dt)
                typer.echo(
                    f"  ✓ Extended '{after.task_name}' back to {gap_start_dt.strftime('%H:%M')}\n"
                )
                filled_count += 1
            except RuntimeError as e:
                typer.echo(f"  ❌ {e}\n")
            continue

        # Build list of sub-blocks to fill
        if choice == "s" and overlapping:
            # Let the user pick which events to include in the split
            letters = "abcdefghijklmnopqrstuvwxyz"
            all_labels = [
                letters[i] if i < len(letters) else str(i + 1) for i in range(len(overlapping))
            ]
            raw_sel = (
                typer.prompt(
                    f"  Use events ({', '.join(all_labels)}) — enter letters or 'all'",
                    default="all",
                )
                .strip()
                .lower()
            )
            if raw_sel == "all":
                selected_events = overlapping
            else:
                chosen = {c.strip() for c in raw_sel.replace(",", " ").split()}
                selected_events = [
                    ev
                    for i, ev in enumerate(overlapping)
                    if (letters[i] if i < len(letters) else str(i + 1)) in chosen
                ]
            blocks = split_gap_by_events(gap_start_dt, gap_end_dt, selected_events)
        else:
            blocks = [(gap_start_dt, gap_end_dt, None)]

        typer.echo("")
        for b_start, b_end, suggested_title in blocks:
            b_mins = int((b_end - b_start).total_seconds() / 60)
            label = f'"{suggested_title}"' if suggested_title else "(no calendar event)"
            typer.echo(
                f"  [{b_start.strftime('%H:%M')} – {b_end.strftime('%H:%M')}]  {label}  ({b_mins}m)"
            )

            # Project selection — event blocks require explicit choice; non-event blocks
            # default to last used project so you can press Enter to reuse it.
            is_event_block = suggested_title is not None
            if recent_projects:
                typer.echo("  Recent projects:")
                for i, p in enumerate(recent_projects, 1):
                    default_marker = (
                        "  ← default" if (not is_event_block and p == last_project) else ""
                    )
                    typer.echo(f"    {i}) {p}{default_marker}")
                typer.echo("    (or type a project name / client::project)")

                if is_event_block:
                    raw = typer.prompt("  Project").strip()
                else:
                    idx_hint = (
                        str(recent_projects.index(last_project) + 1)
                        if last_project in recent_projects
                        else ""
                    )
                    raw = typer.prompt("  Project", default=idx_hint).strip()

                if raw.isdigit():
                    idx = int(raw) - 1
                    if 0 <= idx < len(recent_projects):
                        project = recent_projects[idx]
                    else:
                        typer.echo("  Invalid selection, skipping block.")
                        continue
                elif raw:
                    project = raw
                else:
                    project = last_project or ""
            else:
                project = typer.prompt("  Project (client::project)").strip()

            if not project:
                typer.echo("  No project entered, skipping block.")
                continue

            # Description — default to calendar event title when available.
            description = typer.prompt("  Description", default=suggested_title or "").strip()
            if not description:
                typer.echo("  No description entered, skipping block.")
                continue

            # Write to bartib
            try:
                append_bartib_entry(project, description, b_start, b_end)
                typer.echo(
                    f"  ✓ Added {b_start.strftime('%H:%M')} – {b_end.strftime('%H:%M')}  "
                    f"{project}  {description}"
                )
                last_project = project
                filled_count += 1
            except RuntimeError as e:
                typer.echo(f"  ❌ {e}")

        typer.echo("")

    typer.echo(f"Done. Added {filled_count} entr{'y' if filled_count == 1 else 'ies'}.")


@time_app.command("calendar")
def time_calendar(
    date: str | None = typer.Option(
        None, "--date", help="Date to import from (YYYY-MM-DD, default: today)"
    ),
):
    """Guided import of Google Calendar events as time tracking entries."""
    import os
    from datetime import timedelta

    bartib_file = os.environ.get("BARTIB_FILE")
    if not bartib_file:
        typer.echo("❌ BARTIB_FILE environment variable is not set.")
        raise typer.Exit(1) from None

    gcal_creds = config_manager.get_gcal_credentials_path()
    if not gcal_creds:
        typer.echo("❌ Google Calendar not configured. Run: taskbridge config gcal")
        raise typer.Exit(1) from None

    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    if date:
        try:
            target_date = datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            typer.echo(f"❌ Invalid date format: {date} (expected YYYY-MM-DD)")
            raise typer.Exit(1) from None
    else:
        target_date = today

    typer.echo(f"\nFetching calendar events for {target_date.strftime('%Y-%m-%d')}...")
    try:
        from taskbridge.gcal_integration import GoogleCalendarClient

        gcal = GoogleCalendarClient(
            credentials_path=gcal_creds,
            token_path=config_manager.get_gcal_token_path(),
        )
        events = gcal.get_events(target_date, config_manager.get_gcal_calendar_id())
    except Exception as e:
        typer.echo(f"❌ Could not fetch calendar events: {e}")
        raise typer.Exit(1) from None

    timed_events = [e for e in events if (e.end - e.start).total_seconds() < 86400]
    skipped_allday = len(events) - len(timed_events)
    if skipped_allday:
        typer.echo(f"  (skipping {skipped_allday} all-day event(s))")

    if not timed_events:
        typer.echo("No timed calendar events found for this day.")
        return

    typer.echo(f"Found {len(timed_events)} timed event(s)\n")

    try:
        existing = parse_bartib_file(target_date, target_date + timedelta(days=1))
    except RuntimeError as e:
        typer.echo(f"❌ {e}")
        raise typer.Exit(1) from None

    recent_projects = get_recent_projects(bartib_file, limit=5)
    logged = 0
    skipped = 0

    for event in timed_events:
        duration_secs = int((event.end - event.start).total_seconds())
        start_fmt = event.start.strftime("%H:%M")
        end_fmt = event.end.strftime("%H:%M")
        typer.echo("─" * 52)
        typer.echo(f"📅  {event.title}")
        typer.echo(f"    {start_fmt} – {end_fmt}  ({format_duration(duration_secs)})")

        overlapping = [
            r
            for r in existing
            if r.started_at is not None
            and r.started_at < event.end
            and (r.stopped_at or datetime.now()) > event.start
        ]
        if overlapping:
            for r in overlapping:
                r_start = r.started_at.strftime("%H:%M") if r.started_at else "?"
                r_end = r.stopped_at.strftime("%H:%M") if r.stopped_at else "active"
                typer.echo(f"    ⚠️  Conflicts with: {r.task_name} ({r_start}–{r_end})")
            if not typer.confirm("    Log anyway?", default=False):
                skipped += 1
                typer.echo("")
                continue

        if not typer.confirm("    Log this event?", default=True):
            skipped += 1
            typer.echo("")
            continue

        description = typer.prompt("    Description", default=event.title)

        if recent_projects:
            typer.echo("    Recent projects:")
            for i, p in enumerate(recent_projects, 1):
                typer.echo(f"      {i}) {p}")
            typer.echo("      (or type a project / client::project)")
            raw_project = typer.prompt("    Project").strip()
            if raw_project.isdigit():
                idx = int(raw_project) - 1
                project = recent_projects[idx] if 0 <= idx < len(recent_projects) else raw_project
            else:
                project = raw_project
        else:
            project = typer.prompt("    Project (client::project)").strip()

        if not project:
            typer.echo("    No project entered, skipping.")
            skipped += 1
            typer.echo("")
            continue

        start_ongoing = typer.confirm("    Start as ongoing (current) task?", default=False)

        end_dt = event.end
        if not start_ongoing:
            end_time_str = typer.prompt(
                "    End time (HH:MM)", default=event.end.strftime("%H:%M")
            ).strip()
            try:
                end_h, end_m = (int(x) for x in end_time_str.split(":"))
                end_dt = event.start.replace(hour=end_h, minute=end_m, second=0, microsecond=0)
                if end_dt <= event.start:
                    typer.echo("    ⚠️  End not after start, using event end time.")
                    end_dt = event.end
            except (ValueError, TypeError):
                typer.echo("    Invalid time format, using event end time.")
                end_dt = event.end

        try:
            if start_ongoing:
                active = db.get_active_tracking()
                if active:
                    stop_tracking_internal(active)
                bartib = BartibIntegration()
                bartib.start_tracking(
                    description=description,
                    project=project,
                    start_time=event.start.strftime("%H:%M"),
                )
                db.create_tracking_record(
                    todoist_task_id=f"cal:{target_date.strftime('%Y%m%d')}{event.start.strftime('%H%M')}",
                    project_name=project,
                    task_name=description,
                    started_at=event.start,
                )
                typer.echo(f"    ✅ Started (ongoing) → {project}")
                logged += 1
                typer.echo("")
                break  # nothing else to log once something is active
            else:
                append_bartib_entry(project, description, event.start, end_dt)
                typer.echo(f"    ✅ Logged → {project}")
                logged += 1
                existing.append(
                    TaskTimeTracking(
                        todoist_task_id="",
                        project_name=project,
                        task_name=description,
                        started_at=event.start,
                        stopped_at=end_dt,
                    )
                )
        except RuntimeError as e:
            typer.echo(f"    ❌ {e}")

        typer.echo("")

    typer.echo("─" * 52)
    typer.echo(f"Done — {logged} logged, {skipped} skipped.")


@time_app.command("stats")
def time_stats(
    project: str | None = typer.Option(None, "--project", "-p", help="Filter by project"),
    period: str = typer.Option("week", "--period", help="Period: today, week, last_week"),
):
    """View time tracking report."""
    try:
        bartib = BartibIntegration()

        report = bartib.get_report(
            project=project,
            today=(period == "today"),
            current_week=(period == "week"),
            last_week=(period == "last_week"),
        )

        if not report.strip():
            typer.echo(f"No activities recorded for {period}")
            return

        typer.echo(f"\n📊 Time Report ({period}):")
        typer.echo(report)

    except RuntimeError as e:
        typer.echo(f"❌ Bartib error: {e}")
        raise typer.Exit(1) from None
    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


@time_app.command("serve")
def time_serve(
    port: int = typer.Option(7777, "--port", "-p", help="Port to listen on"),
    no_browser: bool = typer.Option(False, "--no-browser", help="Don't open browser automatically"),
):
    """Start the time tracking web UI."""
    from .web_ui import run_server

    run_server(port=port, open_browser=not no_browser)


# ============================================================================
# MEETING COMMANDS
# ============================================================================


def switch_tracking_to_synthetic(
    bartib: BartibIntegration, description: str, bartib_project: str, task_id: str
) -> None:
    """Stop any active tracking, then start bartib on an entry with no Todoist task.

    Args:
        bartib: Bartib wrapper used to start tracking.
        description: Bartib description, with tags already appended.
        bartib_project: Encoded bartib project (``client::project``).
        task_id: Synthetic ``<kind>:<name>`` ID; spaces become dashes and it is lowercased.
    """
    active = db.get_active_tracking()
    if active:
        typer.echo(f"⏹️  Stopping: {active.task_name} ({active.project_name})")
        success, duration = stop_tracking_internal(active)
        if success:
            typer.echo(f"   ✅ Tracked {format_duration(duration)}")

    bartib.start_tracking(description=description, project=bartib_project)

    # Synthetic task ID so stop/list work without a Todoist task
    db.create_tracking_record(
        todoist_task_id=task_id.lower().replace(" ", "-"),
        project_name=bartib_project,
        task_name=description,
        started_at=datetime.now(),
    )


@meeting_app.command("define")
def meeting_define(
    alias: str,
    description: str = typer.Option(..., "--description", "-d", help="Meeting description"),
    project: str = typer.Option("", "--project", "-p", help="Project context"),
    client: str = typer.Option("", "--client", "-c", help="Client context"),
    tags: str = typer.Option("", "--tags", "-t", help="Comma-separated tags"),
):
    """Define a recurring meeting template by alias."""
    tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else []

    config_manager.set_template(
        "meeting",
        alias=alias,
        description=description,
        project=project,
        client=client,
        tags=tag_list,
    )

    bartib_project = build_bartib_project(project or "meetings", client)
    typer.echo(f"✅ Defined meeting '{alias}'")
    typer.echo(f"   Description: {description}")
    typer.echo(f"   Bartib project: {bartib_project}")
    typer.echo(f"   Start with: taskbridge meeting start {alias}")


@meeting_app.command("list")
def meeting_list():
    """List all defined recurring meeting templates."""
    meetings = config_manager.get_templates("meeting")

    if not meetings:
        typer.echo("No recurring meetings defined.")
        typer.echo("   Use 'taskbridge meeting define <alias>' to add one.")
        return

    typer.echo(f"\n📅 Recurring Meetings ({len(meetings)}):")
    typer.echo("=" * 60)

    for alias, m in meetings.items():
        bartib_project = build_bartib_project(m.get("project") or "meetings", m.get("client", ""))
        typer.echo(f"\n  {alias}")
        typer.echo(f"    Description : {m['description']}")
        typer.echo(f"    Bartib      : {bartib_project}")
        if m.get("tags"):
            typer.echo(f"    Tags        : {format_tag_pills(m['tags'])}")

    typer.echo()


@meeting_app.command("undefine")
def meeting_undefine(alias: str):
    """Remove a recurring meeting definition."""
    if config_manager.delete_template("meeting", alias):
        typer.echo(f"✅ Removed meeting '{alias}'")
    else:
        typer.echo(f"❌ No meeting named '{alias}'")
        raise typer.Exit(1) from None


@meeting_app.command("start")
def meeting_start(
    name: str,
    project: str = typer.Option("", "--project", "-p", help="Project (overrides definition)"),
    client: str = typer.Option("", "--client", "-c", help="Client (overrides definition)"),
    tags: str = typer.Option("", "--tags", "-t", help="Comma-separated tags (overrides)"),
):
    """Start tracking a meeting. NAME is an alias or an ad-hoc description."""
    try:
        bartib = BartibIntegration()

        # Resolve alias or treat name as ad-hoc description
        definition = config_manager.get_templates("meeting").get(name)
        if definition:
            description = definition["description"]
            resolved_project = project or definition.get("project") or "meetings"
            resolved_client = client or definition.get("client", "")
            tag_str = tags or ",".join(definition.get("tags", []))
        else:
            description = name
            resolved_project = project or "meetings"
            resolved_client = client
            tag_str = tags

        tag_list = [t.strip() for t in tag_str.split(",") if t.strip()] if tag_str else []
        if "meeting" not in tag_list:
            tag_list.append("meeting")
        bartib_project = build_bartib_project(resolved_project, resolved_client)
        description = append_tags_to_description(description, tag_list)

        switch_tracking_to_synthetic(bartib, description, bartib_project, f"meeting:{name}")

        typer.echo(f"▶️  Meeting: {description}")
        typer.echo(f"   📁 {bartib_project}")
        if definition:
            typer.echo(f"   (recurring: {name})")

    except RuntimeError as e:
        typer.echo(f"❌ Bartib error: {e}")
        raise typer.Exit(1) from None
    except Exception as e:
        typer.echo(f"❌ Error: {e}")
        raise typer.Exit(1) from None


# ============================================================================
# ONGOING COMMANDS
# ============================================================================

ONGOING = TEMPLATE_KINDS["ongoing"]


@ongoing_app.command("define")
def ongoing_define(
    alias: str,
    description: str = typer.Option(..., "--description", "-d", help="Ongoing item description"),
    project: str = typer.Option("", "--project", "-p", help="Project context"),
    client: str = typer.Option("", "--client", "-c", help="Client context"),
    tags: str = typer.Option("", "--tags", "-t", help="Comma-separated tags"),
):
    """Define an ongoing item (never-closing work like email or catchup) by alias."""
    tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else []
    config_manager.set_template(
        "ongoing",
        alias=alias,
        description=description,
        project=project,
        client=client,
        tags=tag_list,
    )

    bartib_project = build_bartib_project(project or ONGOING.default_project, client)
    typer.echo(f"✅ Defined ongoing item '{alias}'")
    typer.echo(f"   Description: {description}")
    typer.echo(f"   Bartib project: {bartib_project}")
    typer.echo(f"   Start with: taskbridge ongoing start {alias}")


@ongoing_app.command("list")
def ongoing_list():
    """List all defined ongoing items."""
    items = config_manager.get_templates("ongoing")

    if not items:
        typer.echo("No ongoing items defined.")
        typer.echo("   Use 'taskbridge ongoing define <alias>' to add one.")
        return

    typer.echo(f"\n∞ Ongoing Items ({len(items)}):")
    typer.echo("=" * 60)

    for alias, item in items.items():
        bartib_project = build_bartib_project(
            item.get("project") or ONGOING.default_project, item.get("client", "")
        )
        typer.echo(f"\n  {alias}")
        typer.echo(f"    Description : {item['description']}")
        typer.echo(f"    Bartib      : {bartib_project}")
        if item.get("tags"):
            typer.echo(f"    Tags        : {format_tag_pills(item['tags'])}")

    typer.echo()


@ongoing_app.command("undefine")
def ongoing_undefine(alias: str):
    """Remove an ongoing item definition."""
    if config_manager.delete_template("ongoing", alias):
        typer.echo(f"✅ Removed ongoing item '{alias}'")
    else:
        typer.echo(f"❌ No ongoing item named '{alias}'")
        raise typer.Exit(1) from None


@ongoing_app.command("start")
def ongoing_start(alias: str):
    """Start tracking a defined ongoing item by alias."""
    definition = config_manager.get_templates("ongoing").get(alias)
    if not definition:
        typer.echo(f"❌ No ongoing item named '{alias}'")
        typer.echo("   Use 'taskbridge ongoing list' to see defined items.")
        raise typer.Exit(1) from None

    tags = list(definition.get("tags", []))
    if ONGOING.tag not in tags:
        tags.append(ONGOING.tag)
    bartib_project = build_bartib_project(
        definition.get("project") or ONGOING.default_project, definition.get("client", "")
    )
    description = append_tags_to_description(definition["description"], tags)

    try:
        switch_tracking_to_synthetic(
            BartibIntegration(), description, bartib_project, f"ongoing:{alias}"
        )
    except RuntimeError as e:
        typer.echo(f"❌ Bartib error: {e}")
        raise typer.Exit(1) from None

    config_manager.increment_template_usage("ongoing", alias)
    typer.echo(f"▶️  Ongoing: {description}")
    typer.echo(f"   📁 {bartib_project}")


def _pick_backlog_tasks(repo: Path) -> list[Path]:
    """Multi-select backlog tasks with fzf, newest first, previewing each task file."""
    summaries = [
        backlog.summarize(path)
        for path in sorted(backlog.task_files(repo), key=backlog.task_number, reverse=True)
    ]
    lines = [
        f"{t.id:<9} {t.status:<12} {'🔗' if t.parent else '  '} {t.title}\t{t.path}"
        for t in summaries
    ]
    args = fzf_args(
        prompt="Backlog tasks: ",
        header="🔗 = already linked",
        multi=True,
        browse_keys=True,
        extra_args=(
            "--height",
            "80%",
            "--delimiter",
            "\t",
            "--with-nth",
            "1",
            "--preview",
            "cat {2}",
            "--preview-window",
            "right,55%,wrap",
        ),
    )
    chosen = _run_fzf(lines, args)
    if not chosen:
        raise typer.Exit(1) from None
    return [Path(line.split("\t", 1)[1]) for line in chosen]


def _open_tasks_current_first(api: TodoistAPI) -> list[TodoistTask]:
    """Open Todoist tasks, with the currently time-tracked one (if any) first."""
    active = db.get_active_tracking()
    current = active.todoist_task_id if active else None
    tasks = [t for t in api.get_tasks() if not t.is_completed]
    return sorted(tasks, key=lambda t: t.id != current)


def _resolve_parent(api: TodoistAPI, parent: str) -> TodoistTask:
    """The Todoist task named by an ID or URL; exits with a message if it can't be found."""
    parent_id = backlog.todoist_task_id(parent) or parent.strip()
    try:
        parent_task = api.get_task(parent_id)
    except requests.exceptions.RequestException as e:
        typer.echo(f"❌ Could not look up Todoist task {parent_id}: {e}", err=True)
        raise typer.Exit(1) from None
    if parent_task is None:
        typer.echo(f"❌ Todoist task {parent_id} not found.", err=True)
        raise typer.Exit(1) from None
    return parent_task


@backlog_app.command("link")
def backlog_link(
    task_ids: list[str] | None = typer.Argument(  # noqa: B008
        None, help="Backlog task IDs, e.g. TASK-49 50. Pick several with fzf when omitted."
    ),
    to: str | None = typer.Option(
        None, "--to", help="Parent Todoist task ID or URL. Pick one with fzf when omitted."
    ),
    repo: Path | None = typer.Option(  # noqa: B008
        None, "--repo", help="Repository containing backlog/ (default: current directory)"
    ),
):
    """Set the parent Todoist task of one or more backlog tasks (a URL in their references)."""
    if not config_manager.get_todoist_token():
        typer.echo("❌ Todoist not configured. Run 'taskbridge config todoist' first.", err=True)
        raise typer.Exit(1) from None
    repo = repo or Path.cwd()
    try:
        if task_ids:
            paths = [backlog.find_task_file(repo, task_id) for task_id in task_ids]
        else:
            paths = _pick_backlog_tasks(repo)
        tasks = [backlog.summarize(path) for path in dict.fromkeys(paths)]
    except backlog.BacklogError as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(1) from None

    api = TodoistAPI()
    if to is None:
        header = "Parent for:\n" + "\n".join(f"  {t.id}  {t.title}" for t in tasks)
        to = pick_task_with_fzf(
            api, _open_tasks_current_first(api), "Parent: ", header, browse_keys=True
        )
        if to is None:
            raise typer.Exit(1) from None
    parent_task = _resolve_parent(api, to)

    for task in tasks:
        try:
            backlog.set_parent_task(task.path, parent_task.id)
        except backlog.BacklogError as e:
            typer.echo(f"❌ {e}", err=True)
            raise typer.Exit(1) from None
        typer.echo(f"🔗 {task.id}  {task.title}")
    typer.echo(f"   → {parent_task.content}")
    typer.echo(f"   {backlog.todoist_task_url(parent_task.id)}")


def _vault_relative(note: Path) -> str:
    vault = Path(config_manager.get_obsidian_vault_path()).expanduser()
    return str(note.relative_to(vault)) if note.is_relative_to(vault) else str(note)


@backlog_app.command("archive")
def backlog_archive_cmd(
    task_ids: list[str] | None = typer.Argument(  # noqa: B008
        None, help="Backlog task IDs to archive, e.g. TASK-45 46"
    ),
    done: bool = typer.Option(False, "--done", help="Archive every task with status Done"),
    repo: Path | None = typer.Option(  # noqa: B008
        None, "--repo", help="Repository containing backlog/ (default: current directory)"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would happen; write nothing"),
    force: bool = typer.Option(False, "--force", help="Replace sections already archived"),
):
    """Append backlog tasks to their parent Todoist task's Obsidian note (ADR-004)."""
    if bool(task_ids) == done:
        typer.echo("❌ Name the tasks to archive or pass --done (not both).", err=True)
        raise typer.Exit(1) from None
    if not config_manager.get_todoist_token() or not config_manager.get_obsidian_vault_path():
        typer.echo("❌ Configure Todoist and Obsidian first (taskbridge config ...).", err=True)
        raise typer.Exit(1) from None
    repo = (repo or Path.cwd()).resolve()
    try:
        paths = backlog_archive.select_tasks(repo, task_ids or [], done)
    except backlog.BacklogError as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(1) from None
    if not paths:
        typer.echo("No Done tasks to archive.")
        return

    api = TodoistAPI()
    history = None if dry_run else RepoHistory(repo)
    unlinked: list[str] = []
    failed = 0
    for path in paths:
        label = path.name.split(" ", 1)[0].upper()
        try:
            outcome = backlog_archive.archive_task(
                path, repo.name, api, dry_run=dry_run, force=force, history=history
            )
        except (backlog_archive.ArchiveError, backlog.BacklogError) as e:
            typer.echo(f"❌ {label}: {e}", err=True)
            failed += 1
            continue
        if outcome.action == "unlinked":
            unlinked.append(label)
        elif outcome.action == "exists":
            note = _vault_relative(outcome.note) if outcome.note else ""
            typer.echo(f"⏭️  {label} already in {note} (--force replaces it)")
        else:
            note = _vault_relative(outcome.note) if outcome.note else ""
            typer.echo(f"📦 {label} → {note} ({outcome.action})")

    for warning in history.warnings if history else []:
        typer.echo(f"⚠️  {warning}")
    if unlinked:
        typer.echo(
            f"⚠️  Not linked to a Todoist task, skipped: {', '.join(unlinked)}\n"
            "   Link them with: taskbridge backlog link <TASK-ID>"
        )
    if failed:
        raise typer.Exit(1) from None


if __name__ == "__main__":
    app()
