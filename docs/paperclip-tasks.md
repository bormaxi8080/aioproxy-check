# Paperclip task map

All implementation tasks are assigned to `aioproxy-codex` in `backlog`.
Their plan documents and real blocker IDs were verified through the API.
Only the source-read-only smoke task AIO-1 was executed and completed.

| Task key | Paperclip issue | Milestone | Prerequisites |
| --- | --- | --- | --- |
| AP-01 | [AIO-2](http://127.0.0.1:3100/AIO/issues/AIO-2) | 0.1.1 | AIO-1 |
| AP-02 | [AIO-3](http://127.0.0.1:3100/AIO/issues/AIO-3) | 0.1.1 | AIO-1 |
| AP-03 | [AIO-4](http://127.0.0.1:3100/AIO/issues/AIO-4) | 0.2.0 | AIO-2, AIO-3 |
| AP-04 | [AIO-5](http://127.0.0.1:3100/AIO/issues/AIO-5) | 0.2.0 | AIO-4 |
| AP-05 | [AIO-6](http://127.0.0.1:3100/AIO/issues/AIO-6) | 0.2.0 | AIO-5, AIO-7 |
| AP-06 | [AIO-7](http://127.0.0.1:3100/AIO/issues/AIO-7) | 0.2.0 | AIO-4 |
| AP-07 | [AIO-8](http://127.0.0.1:3100/AIO/issues/AIO-8) | 0.3.0 | AIO-6 |
| AP-08 | [AIO-9](http://127.0.0.1:3100/AIO/issues/AIO-9) | 0.3.0 | AIO-8 |
| AP-09 | [AIO-10](http://127.0.0.1:3100/AIO/issues/AIO-10) | 0.4.0 | AIO-6 |
| AP-10 | [AIO-11](http://127.0.0.1:3100/AIO/issues/AIO-11) | 0.4.0 | AIO-10 |
| AP-11 | [AIO-12](http://127.0.0.1:3100/AIO/issues/AIO-12) | 0.4.0 | AIO-11 |
| AP-12 | [AIO-13](http://127.0.0.1:3100/AIO/issues/AIO-13) | 0.5.0 | AIO-6 |
| AP-13 | [AIO-14](http://127.0.0.1:3100/AIO/issues/AIO-14) | 0.5.0 | AIO-6 |
| AP-14 | [AIO-15](http://127.0.0.1:3100/AIO/issues/AIO-15) | 0.5.0 | AIO-9, AIO-12, AIO-13, AIO-14 |

Machine-readable registration and saved plan revision IDs are in
[issues.json](../.agents/paperclip/issues.json). Canonical task scope is
[backlog.json](backlog.json); review the [implementation plan](implementation-plan.md).
