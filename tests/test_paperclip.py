"""Keep the offline task specification and Paperclip identities in sync."""

import json
from pathlib import Path
import re
import unittest
from uuid import UUID


ROOT = Path(__file__).resolve().parents[1]


def read(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


class PaperclipTests(unittest.TestCase):
    def test_registration(self):
        connection = read(".agents/paperclip/connection.json")
        mapping = read(".agents/paperclip/issues.json")
        for key in ("project_id", "agent_id"):
            self.assertEqual(mapping[key], connection[key])
        rows = mapping["tasks"]
        for key in ("task_key", "id", "identifier"):
            self.assertEqual(len(rows), len({r[key] for r in rows}), key)
        task_map = (ROOT / "docs/paperclip-tasks.md").read_text(encoding="utf-8")
        for row in rows:
            self.assertEqual(str(UUID(row["id"])), row["id"])
            self.assertIn(f'| {row["task_key"]} | {row["identifier"]} |', task_map)

    def test_backlog(self):
        tasks = read("docs/backlog.json")["tasks"]
        keys = {item["key"] for item in tasks}
        self.assertEqual(len(keys), len(tasks))
        self.assertEqual(keys, {r["task_key"] for r in read(".agents/paperclip/issues.json")["tasks"]})
        pending = {t["key"]: set(t["depends_on"]) for t in tasks}
        while pending:
            ready = {k for k, deps in pending.items() if not deps}
            self.assertTrue(ready, f"Cycle or missing prerequisite: {pending}")
            pending = {k: deps - ready for k, deps in pending.items() if k not in ready}
        todo = (ROOT / "TODO.md").read_text(encoding="utf-8")
        entries = re.findall(r"^- \[([ x])\] (AP-\d+) ", todo, re.M)
        expected = {t["key"]: t["state"] == "done" for t in tasks if t.get("tracked_in_todo")}
        self.assertEqual(len(entries), len(expected))
        self.assertEqual({key: mark == "x" for mark, key in entries}, expected)
