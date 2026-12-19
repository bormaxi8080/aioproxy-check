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
