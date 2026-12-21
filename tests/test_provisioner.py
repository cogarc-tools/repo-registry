import contextlib
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from repo_registry.__main__ import main
from repo_registry.config import ConfigError, Registration, registry, select
from repo_registry.engine import reconcile, reconcile_one
from repo_registry.github import ApiError, GitHub


ROOT = Path(__file__).resolve().parents[1]
ORG = "cogarc-tools"
ENTRY = Registration("projects/demo.yaml", "demo", "demo-accounts", "Accounts", "private")


class ConfigCases(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        for path in ["config", "schemas"]:
            shutil.copytree(ROOT / path, self.root / path)
        (self.root / "projects").mkdir()
        self.sample = (ROOT / "tests/fixtures/sample-project.yaml").read_text()

    def project(self, slug, data):
        (self.root / "projects" / f"{slug}.yaml").write_text(data)

    def test_yaml_private_default_and_explicit_public(self):
        self.project("sample-project", self.sample)
        self.project("second", self.sample.replace("sample-project", "second") + "      visibility: public\n")
        org, configs = registry(self.root)
        items = {item.name: item for item in select(configs)}
        self.assertEqual(org.name, ORG)
        self.assertEqual(items["sample-project-accounts"].visibility, "private")
        self.assertEqual(items["second-accounts"].visibility, "public")
        self.assertEqual(items["second-accounts"].topic, "second")

    def test_exact_name_is_an_opt_in_private_literal(self):
        self.project("sample-project", self.sample + "      exactName: true\n")
        self.project("other-project", self.sample.replace("sample-project", "other-project"))
        _, configs = registry(self.root)
        items = {item.name: item for item in select(configs)}
        self.assertEqual(set(items), {"accounts", "other-project-accounts"})
        self.assertTrue(items["accounts"].exact_name)
        self.assertEqual((items["accounts"].topic, items["accounts"].visibility), ("sample-project", "private"))
        self.assertFalse(items["other-project-accounts"].exact_name)

    def test_exact_name_rejects_invalid_values_and_public_visibility(self):
        for suffix in ('exactName: "true"\n', 'exactName: null\n',
                       "exactName: true\n      visibility: public\n"):
            with self.subTest(suffix=suffix), self.assertRaises(ConfigError):
                self.project("sample-project", self.sample + "      " + suffix)
                registry(self.root)

    def test_exact_name_collides_with_any_resolved_name(self):
        self.project("sample-project", self.sample)
        other = self.sample.replace("sample-project", "another").replace("accounts", "sample-project-accounts")
        self.project("another", other + "      exactName: true\n")
        with self.assertRaisesRegex(ConfigError, "duplicate resolved"):
            registry(self.root)

    def test_rejects_duplicate_constructed_slug(self):
        self.project("sample-project", self.sample)
        self.project("sample", self.sample.replace("sample-project", "sample").replace("accounts", "project-accounts"))
        with self.assertRaisesRegex(ConfigError, "duplicate resolved"):
            registry(self.root)

    def test_rejects_filename_mismatch_and_invalid_component(self):
        for filename, content in [("wrong", self.sample),
                                  ("sample-project", self.sample.replace("accounts", "bad_name"))]:
            with self.subTest(filename=filename):
                path = self.root / "projects" / f"{filename}.yaml"
                path.write_text(content)
                with self.assertRaises(ConfigError):
                    registry(self.root)
                path.unlink()

    def test_rejects_duplicate_keys_aliases_and_unknown_fields(self):
        for content in [self.sample + "kind: Project\n", "apiVersion: &a v1\nkind: *a\n",
                        self.sample + "      delete: true\n"]:
            self.project("sample-project", content)
            with self.assertRaises(ConfigError):
                registry(self.root)

    def test_local_plan_is_offline_and_live_is_disabled(self):
        self.project("sample-project", self.sample)
        args = ["--root", str(self.root)]
        with patch.dict(os.environ, {}, clear=True), patch("repo_registry.__main__.GitHub") as github:
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                self.assertEqual(main(args + ["plan"]), 0)
            self.assertEqual(json.loads(stream.getvalue())["writes"], 0)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(args + ["apply", "--project-file", "projects/sample-project.yaml",
                                                "--allow-name", "sample-project-accounts"]), 1)
            github.assert_not_called()

    def test_cli_enforces_exact_allow_list_and_redacts_private_id(self):
        self.project("sample-project", self.sample + "    - name: unrelated\n")
        args = ["--root", str(self.root), "apply", "--project-file", "projects/sample-project.yaml"]
        env = {"GITHUB_ACTIONS": "true", "COGARC_ENABLE_LIVE": "1",
               "GITHUB_REPOSITORY": "cogarc-tools/repo-registry", "GH_TOKEN": "mock"}
        with patch.dict(os.environ, env, clear=True), patch("repo_registry.__main__.GitHub", return_value=Fake()):
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                self.assertEqual(main(args + ["--allow-name", "sample-project-accounts"]), 0)
            rows = json.loads(stream.getvalue())["outcomes"]
            self.assertEqual([row["name"] for row in rows], ["sample-project-accounts"])
            self.assertNotIn("repository_id", rows[0])


class Fake:
    def __init__(self):
        self.current = None
        self.calls = []
        self.branch_name = "main"
        self.readme_present = True
        self.project_topics = []
        self.has_main = True
        self.discovery_error = None
        self.create_error = None
        self.lost_response = False

    def org(self, org):
        return {"login": org}

    def repo(self, org, name):
        if self.discovery_error:
            raise self.discovery_error
        return self.current

    def create(self, org, entry):
        self.calls.append("create")
        if self.create_error:
            raise self.create_error
        self.current = {
            "id": 41, "full_name": f"{org}/{entry.name}", "visibility": entry.visibility,
            "private": entry.visibility == "private", "description": entry.description,
            "default_branch": self.branch_name,
        }
        if self.lost_response:
            raise ApiError("network_error")
        return dict(self.current)

    def branch(self, org, name, branch):
        if not self.has_main and branch == "main":
            return None
        return {"name": branch, "commit": {"sha": "a" * 40}}

    def readme(self, org, name):
        return {"path": "README.md", "type": "file"} if self.readme_present else None

    def create_main(self, org, name, sha):
        self.calls.append("create_main")
        self.has_main = True

    def make_main_default(self, org, name):
        self.calls.append("make_main_default")
        self.current["default_branch"] = "main"

    def topics(self, org, name):
        return {"names": self.project_topics}

    def put_topics(self, org, name, topics):
        self.calls.append("put_topics")
        self.project_topics = topics


class EngineCases(unittest.TestCase):
    def test_created_and_no_mutation_on_repeat(self):
        api = Fake()
        created, = reconcile(api, ORG, [ENTRY])
        existing, = reconcile(api, ORG, [ENTRY])
        self.assertEqual(created.status, "created_verified")
        self.assertEqual(created.repository_id, 41)
        self.assertEqual(existing.status, "existing_untouched")
        self.assertEqual(api.calls, ["create", "put_topics"])

    def test_non_main_is_bootstrapped_for_confirmed_new_repo(self):
        api = Fake()
        api.branch_name = "master"
        api.has_main = False
        self.assertEqual(reconcile_one(api, ORG, ENTRY).status, "created_verified")
        self.assertEqual(api.calls, ["create", "create_main", "make_main_default", "put_topics"])

    def test_existing_repo_schema_drift_is_never_repaired(self):
        api = Fake()
        api.branch_name = "master"
        api.create(ORG, ENTRY)
        api.calls.clear()
        outcome = reconcile_one(api, ORG, ENTRY)
        self.assertEqual((outcome.status, outcome.reason), ("needs_review", "default_branch_not_main"))
        self.assertEqual(api.calls, [])

    def test_lost_response_does_not_adopt_unconfirmed_identity(self):
        api = Fake()
        api.lost_response = True
        first = reconcile_one(api, ORG, ENTRY)
        again = reconcile_one(api, ORG, ENTRY)
        self.assertEqual((first.status, first.repository_id), ("needs_review", None))
        self.assertEqual(again.status, "needs_review")
        self.assertEqual(api.calls, ["create"])

    def test_existing_name_race_cannot_bootstrap_foreign_repo(self):
        api = Fake()
        api.create_error = ApiError("conflict_or_invalid_request", 422)
        self.assertEqual(reconcile_one(api, ORG, ENTRY).status, "needs_review")
        self.assertEqual(api.calls, ["create"])

    def test_missing_readme_is_not_success(self):
        api = Fake()
        api.readme_present = False
        row = reconcile_one(api, ORG, ENTRY)
        self.assertEqual((row.status, row.reason), ("needs_review", "readme_missing"))

    def test_permission_and_rate_limit_never_dispatch(self):
        for kind in ("invalid_token", "permission_denied", "rate_limited"):
            api = Fake()
            api.discovery_error = ApiError(kind)
            rows = reconcile(api, ORG, [ENTRY, replace(ENTRY, name="demo-second")])
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0].status, rows[0].reason), ("failed", kind))
            self.assertEqual(api.calls, [])

    def test_public_requires_explicit_declaration(self):
        api = Fake()
        self.assertEqual(reconcile_one(api, ORG, replace(ENTRY, visibility="public")).status, "created_verified")
        self.assertFalse(api.current["private"])


class AdapterCases(unittest.TestCase):
    def test_get_404_optional_and_permission_denied_are_distinguished(self):
        for code, expected in [(404, None), (403, "permission_denied"), (401, "invalid_token")]:
            with self.subTest(code=code):
                with patch("repo_registry.github.build_opener") as factory:
                    op = factory.return_value
                    op.open.side_effect = HTTPError("https://example.invalid", code, "raw", {}, io.BytesIO(b"irrelevant"))
                    api = GitHub("mock")
                    if expected is None:
                        self.assertIsNone(api.repo(ORG, ENTRY.name))
                    else:
                        with self.assertRaisesRegex(ApiError, expected):
                            api.repo(ORG, ENTRY.name)

    def test_create_does_not_retry_even_on_timeout(self):
        with patch("repo_registry.github.build_opener") as factory:
            op = factory.return_value
            op.open.side_effect = TimeoutError()
            with self.assertRaisesRegex(ApiError, "network_error"):
                GitHub("mock").create(ORG, ENTRY)
            self.assertEqual(op.open.call_count, 1)

    def test_bounded_read_retries_and_rate_limit(self):
        with patch("repo_registry.github.build_opener") as factory:
            op = factory.return_value
            delays = []
            op.open.side_effect = [
                URLError("unavailable"), HTTPError("https://example.invalid", 429, "raw",
                                                   {"Retry-After": "3"}, io.BytesIO(b"irrelevant")),
                TimeoutError(),
            ]
            with self.assertRaisesRegex(ApiError, "network_error"):
                GitHub("mock", sleep=delays.append).repo(ORG, ENTRY.name)
            self.assertEqual(delays, [1, 3])
            self.assertEqual(op.open.call_count, 3)

    def test_missing_credentials_are_rejected(self):
        with self.assertRaisesRegex(ApiError, "missing_or_invalid_token"):
            GitHub("")


if __name__ == "__main__":
    unittest.main()
