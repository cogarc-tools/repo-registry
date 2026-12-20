import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

script = Path(__file__).resolve().parents[1] / "scripts/authorize_merge.py"
spec = importlib.util.spec_from_file_location("authorize_merge", script)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
ORG = SimpleNamespace(authorized_merger="owner", authorized_merger_id=17)
SHA = "a" * 40
PARENT = "b" * 40
PATH = "projects/demo.yaml"
EVENT = {"action": "closed", "pull_request": {"number": 8, "merged": True, "base": {"ref": "main"}}}
PR = {"number": 8, "state": "closed", "merged": True, "merge_commit_sha": SHA,
      "changed_files": 1, "base": {"ref": "main", "repo": {"full_name": gate.SOURCE}},
      "merged_by": {"login": "OWNER", "id": 17}, "user": {"login": "anyone", "id": 888}}
BLOB = "c" * 40
FILE = {"filename": PATH, "status": "modified", "sha": BLOB}
OLD = "spec: {repositories: [{name: inherited}]}"
NEW = "spec: {repositories: [{name: inherited}, {name: authorized}]}"
REG = {PATH: [SimpleNamespace(name="demo-inherited"), SimpleNamespace(name="demo-authorized")]}


class AuthorizationTests(unittest.TestCase):
    def test_actual_merger_not_author(self):
        self.assertEqual(gate.merge_identity(PR, 8, ORG), SHA)
        with self.assertRaises(gate.GateError):
            gate.merge_identity(dict(PR, merged_by={"login": "owner", "id": 18}), 8, ORG)

    def test_event_is_canonical_closed_merge(self):
        self.assertEqual(gate.event_identity("pull_request_target", gate.SOURCE, EVENT), 8)
        for event in ("pull_request", "workflow_dispatch", "push"):
            with self.subTest(event=event), self.assertRaises(gate.GateError):
                gate.event_identity(event, gate.SOURCE, EVENT)
        with self.assertRaises(gate.GateError):
            gate.event_identity("pull_request_target", "fork/registry", EVENT)

    def test_only_new_names_within_changed_yaml(self):
        responses = {("rev-list", "--first-parent", "HEAD"): SHA,
                     ("rev-parse", f"{SHA}^1"): PARENT,
                     ("diff", "--name-only", "-z", "--no-renames", PARENT, SHA, "--", "projects/"): PATH+"\0"}
        for rev, content in ((SHA, NEW), ("HEAD", NEW), (PARENT, OLD)):
            responses[("ls-tree", rev, "--", PATH)] = f"100644 blob {BLOB}\t{PATH}\n"
            responses[("show", f"{rev}:{PATH}")] = content
        with patch.object(gate, "git", side_effect=lambda *args: responses[args]):
            self.assertEqual(gate.authorized_scope(PR, [FILE], SHA, REG), {PATH: ["demo-authorized"]})
            with self.assertRaises(gate.GateError):
                gate.authorized_scope(PR, [dict(FILE, sha="d" * 40)], SHA, REG)
            responses[("show", f"HEAD:{PATH}")] = OLD
            with self.assertRaises(gate.GateError):
                gate.authorized_scope(PR, [FILE], SHA, REG)

    def test_incomplete_paths_and_renames_block(self):
        for pr, files, paths in (
            (dict(PR, changed_files=2), [FILE], [PATH]),
            (PR, [FILE], [PATH, "projects/other.yaml"]),
            (PR, [dict(FILE, status="renamed", previous_filename="projects/other.yaml")], [PATH]),
        ):
            with self.subTest(files=files, paths=paths), self.assertRaises(gate.GateError):
                gate.project_changes(pr, files, paths)

    def test_removals_are_recognized_without_provisioning(self):
        self.assertEqual(gate.project_changes(PR, [dict(FILE, status="removed")], [PATH]), {PATH: ("removed", BLOB)})

    def test_live_scope_defaults_to_denied(self):
        scope = {PATH: ["demo-authorized"]}
        for value in ("", "1", "pilot:demo-inherited"):
            with self.subTest(value=value), self.assertRaises(gate.GateError):
                gate.restrict(scope, value)
        gate.restrict(scope, "pilot:demo-authorized")
        gate.restrict(scope, "approved-changes")
        with self.assertRaises(gate.GateError):
            gate.restrict({PATH: ["demo-authorized", "demo-extra"]}, "pilot:demo-authorized")

    def test_only_reconcile_references_provisioning_secret(self):
        files = Path(script.parent.parent, ".github/workflows")
        reconcile = (files / "reconcile.yml").read_text()
        self.assertEqual(reconcile.count("secrets.COGARC_TOOLS_ACTIONS_SECRET"), 1)
        self.assertIn("pull_request_target:", reconcile)
        self.assertNotIn("workflow_dispatch", reconcile)
        self.assertEqual(reconcile.count("ref: refs/heads/main"), 2)
        self.assertEqual(reconcile.count("persist-credentials: false"), 2)
        self.assertIn("queue: max", reconcile)
        for file in ("validate.yml", "test.yml"):
            self.assertNotIn("COGARC_TOOLS_ACTIONS_SECRET", (files / file).read_text())
