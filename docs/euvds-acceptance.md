# Server acceptance · 2026-12-19

AIO-46 ran as aioproxy-codex on the primary Git checkout at
`c785f428ee7759e6e51a8c4237939e2c4f142296` (0.5.0). Run
`863dafc8-e883-4c85-9c17-c449e45767ab` succeeded with AIO_AP16_OK.
The agent checked its assignment, cwd, root instructions and project skill.
Git was clean before and after. The operator staged the smoke command outside
the checkout pending merge. Installed and source CLI help passed. All three
offline acceptance tests passed in 35.976 seconds.

Codebase Memory 0.12.1 CLI found cli.main in src/aioproxycheck/cli.py with
metadata_match and a matching generation in a project-only cache. Native MCP
and rtk were unavailable. The agent reported that bwrap could not create a
namespace and that commands ran outside its sandbox. This verifies function
only. Do not infer isolation or use this run to authorize untrusted code.
Repeat on the merged revision with sh scripts/paperclip.sh smoke.

## Mac checkout · AIO-49

QA recorded AIO_AP19_OK on Darwin arm64 in run
`82621608-0c8d-4b19-9f56-d186eeb7842b`. The fresh runner matched the main
SHA above with one worktree, 80 tracked files, clean staged and unstaged
diffs and zero non-ignored untracked files. QA checked the configured origin
and the requested revision. The operator independently checked GitHub main.

AIO-22 initially failed the clean-tree criterion. AIO-27 recorded a blocked
agent check followed by operator acceptance of six service worktrees (456
files). Those trees were absent from the new checkout. This audit covers
the current checkout only. It does not approve a PR or test application code.
