---
id: TASK-60
title: >-
  Add project setup command to create the Obsidian side of an existing Todoist
  project
status: Done
assignee:
  - '@claude'
created_date: '2026-12-16 17:01'
updated_date: '2026-12-16 17:07'
labels: []
dependencies: []
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Starting Obsidian notes for an existing Todoist project takes several manual steps: mapping the project, labelling tasks, syncing notes and creating the overview note by hand. project create does not help because it always makes a new Todoist project. One command should do it all.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 project setup accepts an existing Todoist project by name or ID and never creates a Todoist project
- [x] #2 It creates the project folder and an overview note based on the vault's project template with the client filled in
- [x] #3 It creates and links a note for every open task without one unless --no-tasks is given
- [x] #4 It saves the client and folder mapping with --client and --folder overriding the inferred values
- [x] #5 It previews the changes and asks before making them and --dry-run changes nothing
- [x] #6 Existing notes are left untouched and re-running is safe
- [x] #7 Unknown or ambiguous project names and unsupported template expressions stop with a clear error before any change
- [x] #8 Without a project argument it offers a picker of Todoist projects that have no saved mapping
- [x] #9 Several projects can be picked and set up after one preview and confirmation
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Plan everything (project lookup, mapping, template, tasks) before writing
2. Preview and confirm, then apply
3. Unit-test against a temp vault, config and database; dry-run on real data
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
- project_setup.py splits planning (plan_setup, no writes) from apply_setup, so lookup, folder and template errors stop before any change.
- Reuses get_or_create_task_note, which comments on the Todoist task but does not start time tracking.
- Templater only runs inside Obsidian, so only tp.file.title and tp.date.now("YYYY-MM-DD HH:mm:ss") are filled in; other Templater code is an error.
- A failing task note does not stop the others; failures are listed and the exit code is 1.
- Files: src/taskbridge/project_setup.py, src/taskbridge/main.py, tests/unit/test_project_setup.py, README.md

- With no argument, project setup opens an fzf picker of projects without a saved mapping (inboxes excluded), those without an Obsidian folder first.

- An existing 10 Projects/<parent>/<project> folder is reused rather than creating a top-level one.
- Fixed the inbox flag: API v1 names it inbox_project, so the Inbox was never recognised (also affected inbox report, sync projects and the web UI project list). Files: src/taskbridge/todoist_api.py, tests/unit/test_todoist_api.py

- The picker is multi-select; all plans are made and previewed before one confirmation, and a project that fails does not stop the others. --folder is refused for several projects.
<!-- SECTION:NOTES:END -->
