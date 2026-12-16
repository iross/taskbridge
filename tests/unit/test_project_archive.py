"""Tests for `taskbridge project archive`, against a real temp vault and config."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests
from typer.testing import CliRunner

from taskbridge import config as config_module
from taskbridge import main, project_archive, project_setup
from taskbridge.todoist_api import TodoistProject


def project(id, name, parent_id=None, **kwargs):
    return TodoistProject(id=id, name=name, color="blue", parent_id=parent_id, **kwargs)


@pytest.fixture
def api():
    api = MagicMock()
    api.get_projects.return_value = [
        project("in", "Inbox", is_inbox_project=True),
        project("chtc", "CHTC"),
        project("fab", "FabAID"),
        project("path", "PATh", "chtc"),
        project("sage", "Sage", "path"),
        project("solo", "Solo", "chtc"),
    ]
    return api


@pytest.fixture
def env(tmp_path, temp_vault, api, monkeypatch):
    root = temp_vault / "10 Projects"
    for folder in ("PATh/Sage", "PATh/static", "Old", ".trash", "FabAID"):
        (root / folder).mkdir(parents=True)
    (root / "PATh" / "static" / "clip.md").write_text("attachment")
    (root / "PATh" / "Sage" / "Sage.md").write_text("sage")
    cfg = config_module.Config(tmp_path / "config")
    cfg.set("todoist_token", "token")
    cfg.set_obsidian_config(str(temp_vault), "v")
    for module in (main, project_archive, project_setup):
        monkeypatch.setattr(module, "config_manager", cfg)
    monkeypatch.setattr(main, "TodoistAPI", lambda: api)
    return SimpleNamespace(root=root, archive=temp_vault / "40 Archive", cfg=cfg)


@pytest.fixture
def fzf(monkeypatch):
    fake = SimpleNamespace(rows=None, args=None, picks=[])

    def run_fzf(rows, args):
        fake.rows, fake.args = [row.split("\t", 1)[1] for row in rows], args
        return [row for row in rows if any(row.endswith(p) for p in fake.picks)] or None

    monkeypatch.setattr(main, "_run_fzf", run_fzf)
    return fake


def run(*args, **kwargs):
    return CliRunner().invoke(main.app, ["project", "archive", *args], **kwargs)


def archived_ids(api):
    return [c.args[0] for c in api.archive_project.call_args_list]


def assert_nothing_changed(env, api):
    api.archive_project.assert_not_called()
    assert not env.archive.exists()


class TestPicker:
    def test_lists_both_sides(self, env, fzf):
        run()
        assert "--multi" in fzf.args
        assert fzf.rows == [
            "todoist+obsidian CHTC/PATh  → PATh",
            "todoist+obsidian CHTC/PATh/Sage  → PATh/Sage",
            "todoist          CHTC/Solo",
            "obsidian         Old",
        ]

    def test_shows_folder_when_it_differs(self, env, fzf):
        env.cfg.set_todoist_project_mapping("solo", "", "Old")
        run()
        assert fzf.rows[-1] == "todoist+obsidian CHTC/Solo  → Old"

    def test_source_obsidian_lists_only_folders(self, env, api, fzf):
        run("--source", "obsidian")
        assert [row.split()[1] for row in fzf.rows] == ["Old", "PATh", "PATh/Sage"]

    def test_archives_all_picks_after_one_confirmation(self, env, api, fzf):
        fzf.picks = ["PATh/Sage", "Solo", "Old"]

        result = run(input="y\n")

        assert result.exit_code == 0, result.output
        assert result.output.count("[y/N]") == 1
        assert sorted(archived_ids(api)) == ["sage", "solo"]
        assert (env.archive / "PATh" / "Sage" / "Sage.md").read_text() == "sage"
        assert (env.archive / "Old").is_dir()
        assert (env.root / "PATh").is_dir()
        assert not (env.root / "PATh" / "Sage").exists()

    def test_cancelling(self, env, api, fzf):
        assert "Cancelled" in run("-y").output
        assert_nothing_changed(env, api)


class TestProtected:
    """Top-level Todoist projects and anything named with 🌲 are never archived."""

    @pytest.fixture(autouse=True)
    def evergreens(self, env, api):
        api.get_projects.return_value += [
            project("gpu", "🌲 GPUs", "chtc"),
            project("rock", "RockAtt", "gpu"),
            project("group", "Group", "chtc"),
            project("inner", "🌲 Inner", "group"),
            project("slash", "🌲 CI/CD", "chtc"),
        ]
        for folder in ("11 🌲/GPUs", "11 🌲/Notes", "11 🌲/Notes/Sub", "Mixed/🌲 Keep"):
            (env.root / folder).mkdir(parents=True)
            (env.root / folder / "n.md").write_text("n")

    @pytest.mark.parametrize("source", ["all", "todoist", "obsidian"])
    def test_not_listed(self, env, fzf, source):
        run("--source", source)
        listed = {row.split(maxsplit=1)[1].split("  → ")[0] for row in fzf.rows}
        todoist = {"CHTC/PATh", "CHTC/PATh/Sage", "CHTC/Solo", "CHTC/🌲 GPUs/RockAtt"}
        assert (
            listed
            == {
                "all": todoist | {"Old", "11 🌲/Notes/Sub"},
                "todoist": todoist,
                "obsidian": {"Old", "PATh", "PATh/Sage", "11 🌲/Notes/Sub"},
            }[source]
        )

    @pytest.mark.parametrize(
        ("name", "source"),
        [
            ("CHTC", "all"),
            ("fab", "all"),
            ("FabAID", "obsidian"),
            ("🌲 GPUs", "all"),
            ("Group", "all"),
            ("slash", "todoist"),
            ("11 🌲", "obsidian"),
            ("11 🌲/Notes", "obsidian"),
            ("11 🌲/GPUs", "obsidian"),
            ("Mixed", "obsidian"),
        ],
    )
    def test_cannot_be_named(self, env, api, name, source):
        result = run(name, "-y", "--source", source)
        assert result.exit_code == 1
        assert "never archived" in result.output
        assert_nothing_changed(env, api)

    def test_nested_under_evergreen_can_be_archived(self, env, api):
        assert run("RockAtt", "11 🌲/Notes/Sub", "-y").exit_code == 0
        assert archived_ids(api) == ["rock"]
        assert (env.archive / "11 🌲" / "Notes" / "Sub" / "n.md").exists()
        assert (env.root / "11 🌲" / "Notes" / "n.md").exists()

    def test_project_mapped_to_a_top_level_folder(self, env, api):
        env.cfg.set_todoist_project_mapping("solo", "", "FabAID")
        assert run("Solo", "-y").exit_code == 1
        assert_nothing_changed(env, api)


class TestByName:
    def test_parent_and_child_together(self, env, api):
        assert run("PATh", "Sage", "-y").exit_code == 0
        assert archived_ids(api) == ["sage", "path"]
        assert (env.archive / "PATh" / "Sage" / "Sage.md").exists()
        assert not (env.root / "PATh").exists()

    def test_parent_alone_warns_about_what_goes_with_it(self, env, api):
        result = run("PATh", "--dry-run")
        assert "may also archive sub-projects: Sage" in result.output
        assert "Moves the folders inside it too: PATh/Sage" in result.output
        assert_nothing_changed(env, api)

    def test_source_todoist_leaves_folder(self, env, api):
        assert run("Sage", "-y", "--source", "todoist").exit_code == 0
        assert archived_ids(api) == ["sage"]
        assert not env.archive.exists()

    def test_source_obsidian_leaves_todoist(self, env, api):
        assert run("PATh/Sage", "-y", "--source", "obsidian").exit_code == 0
        assert (env.archive / "PATh" / "Sage").is_dir()
        api.archive_project.assert_not_called()

    def test_declining(self, env, api):
        assert "Cancelled" in run("Sage", input="n\n").output
        assert_nothing_changed(env, api)

    def test_unknown_name_stops_everything(self, env, api):
        result = run("Solo", "nope", "-y")
        assert result.exit_code == 1
        assert "No project to archive named 'nope'" in result.output
        assert_nothing_changed(env, api)

    def test_ambiguous_name_lists_ids(self, env, api):
        api.get_projects.return_value.append(project("solo2", "Solo", "path"))
        result = run("solo", "-y")
        assert result.exit_code == 1
        assert "solo2" in result.output
        assert_nothing_changed(env, api)

    def test_existing_archive_folder_stops_before_changes(self, env, api):
        (env.archive / "Old").mkdir(parents=True)
        (env.root / "Old" / "new.md").write_text("new")
        result = run("Old", "Solo", "-y")
        assert result.exit_code == 1
        assert "Already in '40 Archive': Old" in result.output
        api.archive_project.assert_not_called()

    def test_empty_folder_already_archived_is_skipped(self, env, api, fzf):
        (env.archive / "Old").mkdir(parents=True)
        (env.root / "Old" / "static").mkdir()
        (env.root / "Old" / ".DS_Store").write_text("")
        run()
        assert not any("Old" in row for row in fzf.rows)
        assert run("Old", "-y").exit_code == 1

    def test_todoist_project_with_an_already_archived_empty_folder(self, env, api):
        (env.archive / "Old").mkdir(parents=True)
        env.cfg.set_todoist_project_mapping("solo", "", "Old")
        assert run("Solo", "-y").exit_code == 0
        assert archived_ids(api) == ["solo"]
        assert (env.root / "Old").is_dir()

    def test_one_failure_is_reported_and_others_continue(self, env, api):
        def archive(project_id):
            if project_id == "sage":
                raise requests.ConnectionError("offline")

        api.archive_project.side_effect = archive
        result = run("Sage", "Solo", "-y")
        assert result.exit_code == 1
        assert "❌ CHTC/PATh/Sage: offline" in result.output
        assert "✅ Archived CHTC/Solo" in result.output

    def test_invalid_source(self, env, api):
        assert run("Solo", "-y", "--source", "x").exit_code == 1
        assert_nothing_changed(env, api)

    @pytest.mark.parametrize(
        ("key", "source", "code"),
        [
            ("todoist_token", "all", 1),
            ("todoist_token", "obsidian", 1),
            ("obsidian_vault_path", "all", 1),
            ("obsidian_vault_path", "todoist", 0),
        ],
    )
    def test_only_needs_the_sides_it_touches(self, env, key, source, code):
        env.cfg.set(key, None)
        name = "Old" if source == "obsidian" else "Solo"
        assert run(name, "-y", "--source", source).exit_code == code
