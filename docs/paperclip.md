# Paperclip on euvds

When creating a Paperclip project, [check the owner's OSINTech identity choice](../AGENTS.md#osintech-identity-at-paperclip-project-creation).
Ask if the choice is missing or unclear, then record the answer in the project description.

Use the active AIO company and project from [connection.json](../.agents/paperclip/connection.json).
The API URL is server loopback. Remote agents use the injected PAPERCLIP_API_URL
and runtime identity. Never send tokens to an inferred host. Verify company,
project, assigned role, workspace and revision before writes. The agent ID
identifies the primary developer. QA and review have their own identities.

The primary checkout tracks main. Use the assigned Git worktree for isolated
runs and record its exact SHA. Keep the old Mac registration and migration
snapshots out of the execution queue. Historical Mac permission profiles do
not grant permissions on euvds. Timers stay disabled. Run one AIO job at a time.

## Python environment

As the container worker, provision uv 0.13.13 at
`/paperclip/instances/default/tools/aioproxy-check/uv` in the persistent volume.
The directory should be private to the worker. With system Python 3.13,
run these commands from a trusted checkout under exclusive access.

```sh
sh scripts/paperclip.sh setup
sh scripts/paperclip.sh smoke
sh scripts/paperclip.sh test
```

Setup may fetch locked packages and rebuilds the installed CLI. Repeat setup
when the revision or Python interpreter changes. For concurrent or unmerged
code set AIO_TOOLS to a separate absolute directory with its own uv binary.
Smoke runs CLI help and synthetic acceptance. Test runs the full loopback suite.
No live measurement is authorized by setup or verification.

## Delivery

Use [the issue map](paperclip-tasks.md) and verify current blockers in Paperclip.
Link the full issue URL in the PR. QA records the PR number and exact head SHA.
Require independent GitHub approval and all required checks on that revision.
The SSH reviewer and QA use the Paperclip bridge only. End with separate
single-line comments `REVIEW PASS · PR #N · SHA SHA40` and
`QA PASS · PR #N · SHA SHA40` respectively. Replace N and SHA40 with
the decimal PR number and full lowercase head hash. Later comments from either
role invalidate its verdict. Leave the issue in_review with pr-acceptance=ready
and both pr-runtime=N:SHA40 and pr-reviewed-head=N:SHA40. Stop on sandbox, authentication or workspace
errors. Record blocked and wait for a verified repair before retrying.
QA has a 360 second execution budget. Never forward bridge credentials.

An operator checks `pilot-accept aioproxy-check AIO-ID N SHA40` on euvds.
Only an explicitly authorized squash uses --merge. With euvds-ops 0.10.0
this also completes the task after verifying the merged PR, exact head, commit
on main, independent approval, CI and current QA and reviewer receipts.
The operator service uses a company-specific tasks.complete key and claimEpoch.
Keep sandboxing enabled and all service credentials off the runner.

If GitHub merged but completion failed, resolve the cause and repeat the same
command with --finish instead of --merge. It has read-only GitHub access.
Confirm status done in Paperclip. A replay returns already_completed without
another comment. Stop on changed evidence or an active task.
AIO-53 was completed this way after PR #4 (main 97c0cbc). After merge,
fast-forward clean workspaces, reinstall and repeat acceptance on the merged SHA.
Keep credentials, caches and run logs outside Git.
