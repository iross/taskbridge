"""Tests for `taskbridge project setup`, against a real temp vault, config and database."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests
from typer.testing import CliRunner

from taskbridge import config as config_module
from taskbridge import frontmatter, main, project_setup, task_notes
from taskbridge.database import Database, TodoistNoteMapping
from taskbridge.project_setup import ProjectSetupError, find_project, render_overview
from taskbridge.todoist_api import TodoistProject, TodoistTask

NOW = datetime(2026, 12, 16, 9, 5, 0)
TEMPLATE = """---
tags:
  - Project
logs:
  - <% tp.date.now("YYYY-MM-DD HH:mm:ss") %> - created
project: "[[<% tp.file.title %>]]"
client: 
fileClass: project
---
# Objective
"""  # noqa: W291 - matches the vault's template


def project(id, name, parent_id=None):
    return TodoistProject(id=id, name=name, color="blue", parent_id=parent_id)


def task(id, content, project_id="p1"):
    return TodoistTask(id=id, content=content, description="", project_id=project_id, labels=["x"])


class TestFindProject:
    PROJECTS = [project("a1", "Docs"), project("b2", "Other"), project("c3", "other")]

    @pytest.mark.parametrize("query", ["a1", "Docs", "docs"])
    def test_by_id_or_name(self, query):
        assert find_project(query, self.PROJECTS).id == "a1"

    def test_unknown(self):
        with pytest.raises(ProjectSetupError, match="No Todoist project named 'nope'"):
            find_project("nope", self.PROJECTS)

    def test_ambiguous_name_lists_ids(self):
        with pytest.raises(ProjectSetupError, match="(?s)b2.*c3"):
            find_project("Other", self.PROJECTS)

    def test_id_resolves_ambiguity(self):
        assert find_project("c3", self.PROJECTS).id == "c3"


class TestRenderOverview:
    def test_fills_in_template(self):
        lines, body = frontmatter.split(render_overview(TEMPLATE, "Docs", "CHTC", NOW))
        assert frontmatter.load(lines) == {
            "tags": ["Project"],
            "logs": ["2026-12-16 09:05:00 - created"],
            "project": "[[Docs]]",
            "client": "CHTC",
            "fileClass": "project",
        }
        assert body == "# Objective\n"

    def test_title_with_yaml_and_regex_characters(self):
        title = r"it's: a \1 #test"
        lines, _ = frontmatter.split(render_overview(TEMPLATE, title, "", NOW))
        assert frontmatter.load(lines)["project"] == f"[[{title}]]"

    @pytest.mark.parametrize("code", ["<%* await x() %>", '<% tp.date.now("YYYY") %>'])
    def test_unsupported_templater_code(self, code):
        with pytest.raises(ProjectSetupError, match="can't run"):
            render_overview(TEMPLATE + code, "Docs", "", NOW)

    def test_malformed_frontmatter(self):
        with pytest.raises(ProjectSetupError, match="templates/projects.md"):
            render_overview("---\ntags: [", "Docs", "", NOW)


@pytest.fixture
def api():
    projects = [project("root", "CHTC"), project("p1", "Docs", "root"), project("p2", "Solo")]
    tasks = {t.id: t for t in (task("t1", "Write docs"), task("t2", "Review docs"))}
    api = MagicMock()
    api.get_projects.return_value = projects
    api.get_project.side_effect = {p.id: p for p in projects}.get
    api.get_tasks.side_effect = lambda project_id: [
        t for t in tasks.values() if t.project_id == project_id
    ]
    api.get_task.side_effect = tasks.get
    return api


@pytest.fixture
def env(tmp_path, temp_vault, api, monkeypatch):
    (temp_vault / "templates").mkdir()
    (temp_vault / "templates" / "projects.md").write_text(TEMPLATE)
    cfg = config_module.Config(tmp_path / "config")
    cfg.set("todoist_token", "token")
    cfg.set_obsidian_config(str(temp_vault), "v")
    database = Database(str(tmp_path / "test.db"))
    for module in (main, project_setup, task_notes):
        monkeypatch.setattr(module, "config_manager", cfg)
        monkeypatch.setattr(module, "db", database)
    monkeypatch.setattr(main, "TodoistAPI", lambda: api)
    return MagicMock(vault=temp_vault, projects=temp_vault / "10 Projects", cfg=cfg, db=database)


@pytest.fixture
def fzf(monkeypatch):
    """Stands in for fzf: records the rows offered and picks those containing any of `picks`."""
    fake = SimpleNamespace(rows=None, args=None, picks=[])

    def run_fzf(rows, args):
        fake.rows, fake.args = rows, args
        return [row for row in rows if any(p in row for p in fake.picks)] or None

    monkeypatch.setattr(main, "_run_fzf", run_fzf)
    return fake


def run(*args, **kwargs):
    return CliRunner().invoke(main.app, ["project", "setup", *args], **kwargs)


def meta(path):
    lines, _ = frontmatter.split(path.read_text())
    return frontmatter.load(lines)


class TestProjectSetupCommand:
    def assert_nothing_changed(self, env, api):
        assert list(env.projects.iterdir()) == []
        assert env.cfg.get_todoist_project_mappings() == {}
        assert env.db.get_all_todoist_mappings() == []
        api.create_comment.assert_not_called()

    def test_creates_everything(self, env, api):
        result = run("docs", "-y")

        assert result.exit_code == 0, result.output
        folder = env.projects / "Docs"
        assert {p.name for p in folder.iterdir()} == {
            "Docs.md",
            "Write docs.md",
            "Review docs.md",
        }
        assert meta(folder / "Docs.md")["client"] == "CHTC"
        assert meta(folder / "Write docs.md")["project"] == "[[Docs]]"
        assert meta(folder / "Write docs.md")["client"] == "CHTC"
        assert env.cfg.get_todoist_project_mappings() == {
            "p1": {"client": "CHTC", "folder": "Docs"}
        }
        assert {c.args[0] for c in api.create_comment.call_args_list} == {"t1", "t2"}
        api.create_project.assert_not_called()

    def test_client_and_nested_folder_override(self, env):
        assert run("p1", "-y", "--client", "PATh", "--folder", "PATh/Docs 2").exit_code == 0

        folder = env.projects / "PATh" / "Docs 2"
        assert meta(folder / "Docs 2.md")["project"] == "[[Docs 2]]"
        assert meta(folder / "Write docs.md")["client"] == "PATh"

    def test_evergreen_project_lives_in_the_evergreen_folder(self, env, api):
        api.get_projects.return_value.append(project("ev", "🌲 GPUs", "root"))
        api.get_project.side_effect = {p.id: p for p in api.get_projects.return_value}.get
        gpu_task = task("t9", "Drain", "ev")
        api.get_tasks.side_effect = lambda project_id: [gpu_task]
        api.get_task.side_effect = {"t9": gpu_task}.get
        (env.projects / "11 🌲" / "GPUs").mkdir(parents=True)

        result = run("🌲 GPUs", "-y")

        assert result.exit_code == 0, result.output
        folder = env.projects / "11 🌲" / "GPUs"
        assert {p.name for p in folder.iterdir()} == {"GPUs.md", "Drain.md"}
        assert meta(folder / "GPUs.md")["project"] == "[[GPUs]]"
        assert meta(folder / "Drain.md")["project"] == "[[GPUs]]"
        assert not (env.projects / "🌲 GPUs").exists()
        mapping = env.cfg.get_todoist_project_mappings()["ev"]
        assert main.build_bartib_project(mapping["folder"], mapping["client"]) == "CHTC::GPUs"
        assert "11%20%F0%9F%8C%B2/GPUs/Drain.md" in api.create_comment.call_args.args[1]

    def test_saved_mapping_fills_in_what_is_not_overridden(self, env):
        env.cfg.set_todoist_project_mapping("p1", "Old", "Saved")

        assert run("Docs", "-y", "--client", "New").exit_code == 0

        assert env.cfg.get_todoist_project_mappings()["p1"] == {"client": "New", "folder": "Saved"}

    def test_no_tasks(self, env, api):
        assert run("Docs", "-y", "--no-tasks").exit_code == 0
        assert [p.name for p in (env.projects / "Docs").iterdir()] == ["Docs.md"]
        api.create_comment.assert_not_called()

    def test_project_without_tasks(self, env):
        assert run("Solo", "-y").exit_code == 0
        assert (env.projects / "Solo" / "Solo.md").exists()

    def test_missing_template_uses_fallback(self, env):
        (env.vault / "templates" / "projects.md").unlink()
        assert run("Docs", "-y").exit_code == 0
        assert meta(env.projects / "Docs" / "Docs.md")["fileClass"] == "project"

    def test_dry_run_changes_nothing(self, env, api):
        result = run("Docs", "--dry-run")
        assert result.exit_code == 0
        assert "Write docs" in result.output
        self.assert_nothing_changed(env, api)

    def test_declining_changes_nothing(self, env, api):
        result = run("Docs", input="n\n")
        assert "Cancelled" in result.output
        self.assert_nothing_changed(env, api)

    def test_existing_notes_are_untouched_and_mapped_tasks_skipped(self, env, api):
        folder = env.projects / "Docs"
        folder.mkdir()
        (folder / "Docs.md").write_text("my overview")
        (folder / "Write docs.md").write_text("my note")
        env.db.create_todoist_note_mapping(
            TodoistNoteMapping(
                todoist_task_id="t2",
                todoist_project_id="p1",
                note_path="/elsewhere.md",
                obsidian_url="obsidian://x",
            )
        )

        result = run("Docs", "-y")

        assert result.exit_code == 0
        assert "Review docs" not in result.output
        assert "Write docs (links to the note of the same name)" in result.output
        assert (folder / "Docs.md").read_text() == "my overview"
        assert (folder / "Write docs.md").read_text() == "my note"
        assert not (folder / "Review docs.md").exists()
        assert [c.args[0] for c in api.create_comment.call_args_list] == ["t1"]

    def test_rerun_is_a_no_op(self, env, api):
        run("Docs", "-y")
        before = {p: p.read_text() for p in (env.projects / "Docs").iterdir()}
        api.create_comment.reset_mock()

        assert run("Docs", "-y").exit_code == 0

        assert {p: p.read_text() for p in (env.projects / "Docs").iterdir()} == before
        api.create_comment.assert_not_called()

    def test_one_failing_task_is_reported_and_others_continue(self, env, api):
        lookup = api.get_task.side_effect
        api.get_task.side_effect = lambda tid: None if tid == "t1" else lookup(tid)

        result = run("Docs", "-y")

        assert result.exit_code == 1
        assert "No note for 'Write docs'" in result.output
        assert (env.projects / "Docs" / "Review docs.md").exists()

    def test_picker_offers_unmapped_projects_without_folder_first(self, env, api, fzf):
        inbox = project("in", "Inbox")
        inbox.is_inbox_project = True
        api.get_projects.return_value.append(inbox)
        env.cfg.set_todoist_project_mapping("root", "", "CHTC")
        (env.projects / "Docs").mkdir()
        fzf.picks = ["Docs"]

        result = run("-y", "--no-tasks")

        assert result.exit_code == 0, result.output
        assert fzf.rows == ["0\t   Solo", "1\t📁 CHTC/Docs"]
        assert env.cfg.get_todoist_project_mappings()["p1"] == {"client": "CHTC", "folder": "Docs"}

    def test_existing_folder_under_the_parent_project_is_used(self, env, fzf):
        (env.projects / "CHTC" / "Docs").mkdir(parents=True)
        fzf.picks = ["CHTC/Docs"]

        assert run("-y").exit_code == 0

        assert "📁 CHTC/Docs" in fzf.rows[-1]
        assert (env.projects / "CHTC" / "Docs" / "Write docs.md").exists()
        assert not (env.projects / "Docs").exists()
        assert env.cfg.get_todoist_project_mappings()["p1"]["folder"] == "CHTC/Docs"

    def test_several_projects_with_one_confirmation(self, env, fzf):
        fzf.picks = ["Docs", "Solo"]

        result = run("--client", "PATh", input="y\n")

        assert result.exit_code == 0, result.output
        assert "--multi" in fzf.args
        assert result.output.count("Set up these 2 projects?") == 1
        assert env.cfg.get_todoist_project_mappings() == {
            "p1": {"client": "PATh", "folder": "Docs"},
            "p2": {"client": "PATh", "folder": "Solo"},
        }
        assert (env.projects / "Docs" / "Write docs.md").exists()
        assert (env.projects / "Solo" / "Solo.md").exists()

    def test_declining_several_changes_nothing(self, env, api, fzf):
        fzf.picks = ["Docs", "Solo"]
        assert "Cancelled" in run(input="n\n").output
        self.assert_nothing_changed(env, api)

    def test_folder_with_several_projects_is_refused(self, env, api, fzf):
        fzf.picks = ["Docs", "Solo"]
        result = run("-y", "--folder", "X")
        assert result.exit_code == 1
        assert "--folder only works with one project" in result.output
        self.assert_nothing_changed(env, api)

    def test_one_failing_project_does_not_stop_the_others(self, env, fzf):
        (env.projects / "Solo").write_text("a file where the folder should go")
        fzf.picks = ["Docs", "Solo"]

        result = run("-y")

        assert result.exit_code == 1
        assert 'retry: "Solo"' in result.output
        assert (env.projects / "Docs" / "Docs.md").exists()

    def test_cancelling_the_picker_changes_nothing(self, env, api, fzf):
        result = run("-y")
        assert result.exit_code == 0
        assert "Cancelled" in result.output
        self.assert_nothing_changed(env, api)

    def test_nothing_left_to_map(self, env, fzf):
        for id in ("root", "p1", "p2"):
            env.cfg.set_todoist_project_mapping(id, "", id)
        result = run("-y")
        assert result.exit_code == 0
        assert "already mapped" in result.output
        assert fzf.rows is None

    @pytest.mark.parametrize("folder", ["", "../x", "/tmp/x"])
    def test_folder_outside_projects_is_rejected(self, env, api, folder):
        assert run("Docs", "-y", "--folder", folder).exit_code == 1
        self.assert_nothing_changed(env, api)

    def test_unsupported_template_stops_before_changes(self, env, api):
        (env.vault / "templates" / "projects.md").write_text("<%* code %>")
        assert run("Docs", "-y").exit_code == 1
        self.assert_nothing_changed(env, api)

    def test_unknown_project(self, env, api):
        assert run("nope", "-y").exit_code == 1
        self.assert_nothing_changed(env, api)

    def test_todoist_unreachable(self, env, api):
        api.get_projects.side_effect = requests.ConnectionError("offline")
        result = run("Docs", "-y")
        assert result.exit_code == 1
        assert "offline" in result.output

    @pytest.mark.parametrize(
        ("key", "name"), [("todoist_token", "Todoist"), ("obsidian_vault_path", "Obsidian")]
    )
    def test_unconfigured(self, env, key, name):
        env.cfg.set(key, None)
        result = run("Docs", "-y")
        assert result.exit_code == 1
        assert f"{name} not configured" in result.output
