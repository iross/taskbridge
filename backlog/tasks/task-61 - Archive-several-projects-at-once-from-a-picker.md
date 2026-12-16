---
id: TASK-61
title: Archive several projects at once from a picker
status: Done
assignee:
  - '@claude'
created_date: '2026-12-16 17:16'
updated_date: '2026-12-16 17:16'
labels: []
dependencies: []
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Archiving finished projects took one command per project and side. Picking several from one list that covers Todoist and Obsidian makes tidying up quick. The Todoist side also deleted projects instead of archiving them.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 project archive without names offers a multi-select list of Todoist projects and Obsidian folders showing where each exists
- [x] #2 Picked projects are archived everywhere they exist after one preview and confirmation unless --source limits it
- [x] #3 The preview warns about sub-projects and nested folders that go along
- [x] #4 Todoist projects are archived and never deleted
- [x] #5 Name conflicts in 40 Archive and unknown or ambiguous names stop before any change
<!-- AC:END -->



## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Fix the Todoist archive endpoint
2. Match Todoist projects with folders, plan, preview, confirm, apply
3. Test against a temp vault; dry-run on real data
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
- archive_project used DELETE /projects/{id}, which deletes a project and its tasks; now POST /projects/{id}/archive.
- --source now defaults to all (was todoist).
- Sub-projects are archived before parents; a folder inside another picked folder moves with it. The folder moves first so a failed move leaves Todoist untouched.
- Todoist does not document what archiving a parent does to sub-projects, so the preview only says it may archive them.
- static/ attachment folders are not listed.
- Files: src/taskbridge/project_archive.py, main.py, todoist_api.py, config.py, tests/unit/test_project_archive.py, tests/unit/test_todoist_api.py, README.md
<!-- SECTION:NOTES:END -->
