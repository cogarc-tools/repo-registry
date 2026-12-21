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

    def test_exact_merge_and_direct_push(self):
        event = {"ref": "refs/heads/main", "after": SHA, "deleted": False}
        values = {f"commits/{SHA}/pulls?per_page=100": [{"number": 8}], "pulls/8": PR}
        self.assertEqual(gate.resolve_pull_request("push", gate.SOURCE, event["ref"], event, values.__getitem__),
                         (8, PR, SHA))
        values["pulls/8"] = dict(PR, merge_commit_sha=PARENT)
        self.assertEqual(gate.resolve_pull_request("push", gate.SOURCE, event["ref"], event, values.__getitem__),
                         (None, None, SHA))
        for event_name, repo, ref in (
            ("pull_request_target", gate.SOURCE, event["ref"]),
            ("push", "fork/registry", event["ref"]),
            ("push", gate.SOURCE, "refs/heads/feature"),
        ):
            with self.subTest(event_name=event_name, repo=repo, ref=ref), self.assertRaises(gate.GateError):
                gate.resolve_pull_request(event_name, repo, ref, event, values.__getitem__)

    def test_manual_retry_gets_server_side_pr_and_revalidates_real_merge(self):
        raw = {"inputs": {"pull_request_number": "8"}}
        number, pr, expected = gate.resolve_pull_request(
            "workflow_dispatch", gate.SOURCE, "refs/heads/main", raw, {"pulls/8": PR}.__getitem__)
        self.assertEqual((number, expected), (8, None))
        self.assertEqual(gate.merge_identity(pr, number, ORG), SHA)
        with self.assertRaises(gate.GateError):
            gate.merge_identity(dict(pr, merged=False), number, ORG)
        with self.assertRaises(gate.GateError):
            gate.merge_identity(dict(pr, merged_by={"login": "wrong", "id": 5}), number, ORG)
        with self.assertRaises(gate.GateError):
            gate.resolve_pull_request("workflow_dispatch", gate.SOURCE, "refs/heads/main",
                                      {"inputs": {"pull_request_number": "8/else"}}, lambda _: PR)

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

    def test_prior_exact_and_prefixed_entries_are_not_inherited_as_new(self):
        old = (
            "spec: {repositories: [{name: prefixed}, {name: literal, exactName: true}]}"
        )
        new = "spec: {repositories: [{name: prefixed}, {name: literal, exactName: true}, {name: added, exactName: true}]}"
        responses = {("rev-list", "--first-parent", "HEAD"): SHA,
                     ("rev-parse", f"{SHA}^1"): PARENT,
                     ("diff", "--name-only", "-z", "--no-renames", PARENT, SHA, "--", "projects/"): PATH+"\0"}
        for rev, content in ((SHA, new), ("HEAD", new), (PARENT, old)):
            responses[("ls-tree", rev, "--", PATH)] = f"100644 blob {BLOB}\t{PATH}\n"
            responses[("show", f"{rev}:{PATH}")] = content
        registrations = {PATH: [SimpleNamespace(name="demo-prefixed", exact_name=False),
                                 SimpleNamespace(name="literal", exact_name=True),
                                 SimpleNamespace(name="added", exact_name=True)]}
        with patch.object(gate, "git", side_effect=lambda *args: responses[args]):
            scope = gate.authorized_scope(PR, [FILE], SHA, registrations)
        self.assertEqual(scope, {PATH: ["added"]})
        self.assertTrue(gate.has_exact_names(scope, registrations))
        self.assertFalse(gate.has_exact_names({PATH: ["demo-prefixed"]}, registrations))
        gate.restrict(scope, "exact:added", require_exact=True)
        for value in ("approved-changes", "pilot:added", "exact:added,literal", ""):
            with self.subTest(value=value), self.assertRaises(gate.GateError):
                gate.restrict(scope, value, require_exact=True)

    def test_invalid_historical_resolved_names_fail_closed(self):
        for raw in (
            'spec: {repositories: [{name: literal, exactName: "true"}]}',
            'spec: {repositories: [{name: name}, {name: demo-name, exactName: true}]}',
        ):
            with self.subTest(raw=raw), self.assertRaises(gate.GateError):
                gate.get_prior_names(raw, "demo")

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

    def test_exact_scope_requires_all_and_only_approved_names(self):
        scope = {PATH: ["demo-one", "demo-two", "demo-three"]}
        gate.restrict(scope, "exact:demo-three,demo-one,demo-two")
        for value in ("exact:demo-one,demo-two",
                      "exact:demo-one,demo-two,demo-three,demo-four",
                      "exact:demo-one,demo-one,demo-three",
                      "exact:demo-one,demo-two, demo-three",
                      "exact:demo-one,demo-two,demo-three,"):
            with self.subTest(value=value), self.assertRaises(gate.GateError):
                gate.restrict(scope, value)

    def test_exact_scope_supports_thirteen_but_is_still_bounded(self):
        names = [f"demo-{count}" for count in range(13)]
        gate.restrict({PATH: names}, "exact:" + ",".join(reversed(names)), require_exact=True)
        extra = names + ["demo-extra"]
        with self.assertRaises(gate.GateError):
            gate.restrict({PATH: extra}, "exact:" + ",".join(extra), require_exact=True)

    def test_only_reconcile_references_provisioning_secret(self):
        files = Path(script.parent.parent, ".github/workflows")
        reconcile = (files / "reconcile.yml").read_text()
        self.assertEqual(reconcile.count("secrets.COGARC_TOOLS_ACTIONS_SECRET"), 1)
        self.assertNotIn("pull_request_target:", reconcile)
        self.assertIn("workflow_dispatch", reconcile)
        self.assertIn("push:", reconcile)
        self.assertEqual(reconcile.count("ref: refs/heads/main"), 2)
        self.assertEqual(reconcile.count("persist-credentials: false"), 2)
        self.assertIn("queue: max", reconcile)
        for file in ("validate.yml", "test.yml"):
            self.assertNotIn("COGARC_TOOLS_ACTIONS_SECRET", (files / file).read_text())
