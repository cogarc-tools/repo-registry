"""Create-only reconciliation with an independently verified success state."""
from dataclasses import asdict, dataclass
import re
from typing import Protocol

from .github import ApiError


class RepositoryProvider(Protocol):
    def org(self, org): ...
    def repo(self, org, name): ...
    def create(self, org, entry): ...
    def branch(self, org, name, branch): ...
    def readme(self, org, name): ...
    def create_main(self, org, name, source_sha): ...
    def make_main_default(self, org, name): ...
    def topics(self, org, name): ...
    def put_topics(self, org, name, topics): ...


@dataclass(frozen=True)
class Outcome:
    name: str
    status: str
    reason: str
    repository_id: int | None = None
    visibility: str | None = None


def preview(org, entries):
    return {
        "mode": "offline",
        "organization": org,
        "writes": 0,
        "repositories": [
            {**{k: v for k, v in asdict(entry).items() if k != "exact_name"},
             "topic": entry.topic, "default_branch": "main", "initial_readme": True}
            for entry in entries
        ],
    }


def _identity(resource, org, entry, expected=None):
    if not isinstance(resource, dict):
        raise ApiError("repository_not_visible")
    repo_id = resource.get("id")
    full_name = resource.get("full_name")
    if (type(repo_id) is not int or repo_id <= 0
            or not isinstance(full_name, str)
            or full_name.lower() != f"{org}/{entry.name}".lower()
            or (expected is not None and repo_id != expected)):
        raise ApiError("repository_identity_mismatch")
    return repo_id


def _verified(api, org, entry, resource):
    if (resource.get("private") is not (entry.visibility == "private")
            or resource.get("visibility") != entry.visibility):
        return "visibility_mismatch"
    if entry.description is not None and resource.get("description") != entry.description:
        return "description_mismatch"
    if resource.get("default_branch") != "main":
        return "default_branch_not_main"
    main = api.branch(org, entry.name, "main")
    if not main or main.get("name") != "main":
        return "main_missing"
    readme = api.readme(org, entry.name)
    if not readme or readme.get("type") != "file" or readme.get("path") != "README.md":
        return "readme_missing"
    topics = api.topics(org, entry.name).get("names")
    if not isinstance(topics, list) or entry.topic not in topics:
        return "project_topic_missing"
    return None


def _bootstrap(api, org, entry, repo_id):
    repo = api.repo(org, entry.name)
    _identity(repo, org, entry, repo_id)
    if (repo.get("private") is not (entry.visibility == "private")
            or repo.get("visibility") != entry.visibility):
        raise ApiError("visibility_mismatch")
    default = repo.get("default_branch")
    if default != "main":
        source = api.branch(org, entry.name, default) if isinstance(default, str) and default else None
        commit = source.get("commit") if isinstance(source, dict) else None
        sha = commit.get("sha") if isinstance(commit, dict) else None
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ApiError("initial_branch_unverified")
        if api.branch(org, entry.name, "main") is None:
            _identity(api.repo(org, entry.name), org, entry, repo_id)
            api.create_main(org, entry.name, sha)
        _identity(api.repo(org, entry.name), org, entry, repo_id)
        api.make_main_default(org, entry.name)
    topics = api.topics(org, entry.name).get("names")
    if not isinstance(topics, list) or any(not isinstance(topic, str) for topic in topics):
        raise ApiError("project_topics_unverified")
    if entry.topic not in topics:
        _identity(api.repo(org, entry.name), org, entry, repo_id)
        api.put_topics(org, entry.name, [*topics, entry.topic])


def reconcile_one(api, org, entry):
    repo_id = None
    try:
        observed = api.repo(org, entry.name)
        if observed is not None:
            repo_id = _identity(observed, org, entry)
            mismatch = _verified(api, org, entry, observed)
            return Outcome(entry.name, "needs_review" if mismatch else "existing_untouched",
                           mismatch or "existing_repo_matches", repo_id, entry.visibility)
    except ApiError as exc:
        return Outcome(entry.name, "failed", exc.kind, repo_id, entry.visibility)

    try:
        # A name lookup returning 404 may conceal a repo from the credential.
        # GitHub's unique-name create cannot overwrite an existing repo. Any
        # conflict or ambiguous response is review-only, never a retry or adopt.
        created = api.create(org, entry)
        repo_id = _identity(created, org, entry)
    except ApiError as exc:
        status = "failed" if exc.kind in {"invalid_token", "permission_denied", "rate_limited"} else "needs_review"
        return Outcome(entry.name, status, exc.kind, None, entry.visibility)
    try:
        _bootstrap(api, org, entry, repo_id)
        observed = api.repo(org, entry.name)
        _identity(observed, org, entry, repo_id)
        mismatch = _verified(api, org, entry, observed)
    except ApiError as exc:
        mismatch = exc.kind
    return Outcome(entry.name, "needs_review" if mismatch else "created_verified",
                   mismatch or "verified_repo_id_and_initialization", repo_id, entry.visibility)


def reconcile(api: RepositoryProvider, org, entries):
    org_info = api.org(org)
    if (not isinstance(org_info, dict) or not isinstance(org_info.get("login"), str)
            or org_info["login"].lower() != org.lower()):
        raise ApiError("organization_identity_mismatch")
    results = []
    for entry in entries:
        row = reconcile_one(api, org, entry)
        results.append(row)
        # Stop subsequent writes if an auth failure or rate limit has been observed.
        if row.reason in {"invalid_token", "permission_denied", "rate_limited"}:
            break
    return results
