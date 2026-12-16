---
id: TASK-62
title: "Keep evergreen project notes in the 11 \U0001F332 folder"
status: Done
assignee:
  - '@claude'
created_date: '2026-12-16 17:34'
updated_date: '2026-12-16 17:34'
labels: []
dependencies: []
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Ongoing 🌲 projects had notes both in 10 Projects/🌲 X and in 10 Projects/11 🌲/X. Notes should have one home, the 11 🌲 folder.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Commands that create or open notes use 11 🌲/X for a 🌲 X project and link to [[X]]
- [x] #2 Time tracking names are unchanged
- [x] #3 project archive protects the folders directly in 11 🌲 and still allows those nested deeper
- [x] #4 sync projects recognises the folders
<!-- AC:END -->



## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Translate names to folders in Config only
2. Apply in setup, archive and sync
3. Move the existing vault folders
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
- Config.project_folder does the translation where vault paths are built, so saved mappings and bartib names keep the project name.
- sync projects recognises the folders too (not covered by a test).
- Files: config.py, project_setup.py, project_archive.py, main.py, README.md and their tests
<!-- SECTION:NOTES:END -->
