"""Reduce a trusted merged PR to exactly the new registrations it authorizes."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import yaml

SOURCE = "cogarc-tools/repo-registry"
MANIFEST = re.compile(r"projects/([a-z0-9][a-z0-9-]{0,98})\.yaml")
SHA = re.compile(r"[0-9a-f]{40}")


class GateError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    """Do not forward an Actions token to a different destination."""

    def redirect_request(self, *args, **kwargs):
        return None


def api(path):
    token = os.environ.get("REGISTRY_READ_TOKEN")
    if not token:
        raise GateError("Missing read-only GitHub Actions token")
    req = Request(f"https://api.github.com/repos/{SOURCE}/{path}", headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    try:
        with build_opener(NoRedirect()).open(req, timeout=20) as response:
            return json.load(response)
    except URLError as exc:
        code = getattr(exc, "code", "transport")
        raise GateError(f"GitHub metadata lookup failed ({code})") from None
    except (ValueError, OSError):
        raise GateError("GitHub metadata response could not be read") from None


def resolve_pull_request(event_name, repo_name, ref, event, lookup):
    """A push or a retry requests validation, never grants authorization."""
    if repo_name != SOURCE or ref != "refs/heads/main":
        raise GateError("Expected trusted main in the canonical registry")
    if event_name == "workflow_dispatch":
        raw = str((event.get("inputs") or {}).get("pull_request_number", ""))
        if not re.fullmatch(r"[1-9][0-9]{0,8}", raw):
            raise GateError("Enter a valid previously merged PR number")
        number = int(raw)
        return number, lookup(f"pulls/{number}"), None
    if event_name != "push" or event.get("ref") != ref or event.get("deleted") is not False:
        raise GateError("Expected an eligible push or an explicit recovery request")
    pushed = event.get("after")
    if not isinstance(pushed, str) or not SHA.fullmatch(pushed) or pushed == "0" * 40:
        raise GateError("Invalid push commit")
    candidates = lookup(f"commits/{pushed}/pulls?per_page=100")
    if not isinstance(candidates, list) or len(candidates) >= 100:
        raise GateError("Cannot verify the complete PR association list")
    found = []
    for candidate in candidates:
        number = candidate.get("number")
        if type(number) is not int or number < 1:
            raise GateError("Invalid GitHub PR association")
        pr = lookup(f"pulls/{number}")
        if pr.get("merged") is True and pr.get("merge_commit_sha") == pushed:
            found.append((number, pr, pushed))
    if len(found) > 1:
        raise GateError("More than one merged PR claims this exact commit")
    # A direct push must never inherit authorization from a nearby PR.
    return found[0] if found else (None, None, pushed)


def merge_identity(pr, number, org):
    base = pr.get("base") or {}
    sha = pr.get("merge_commit_sha") or ""
    if (pr.get("number") != number or pr.get("state") != "closed"
            or pr.get("merged") is not True or base.get("ref") != "main"
            or (base.get("repo") or {}).get("full_name") != SOURCE
            or not isinstance(sha, str) or not SHA.fullmatch(sha)):
        raise GateError("GitHub did not confirm the expected merge")
    merger = pr.get("merged_by") or {}
    login = merger.get("login") or ""
    if (type(merger.get("id")) is not int or merger["id"] != org.authorized_merger_id
            or login.casefold() != org.authorized_merger.casefold()):
        raise GateError("The actual GitHub merger is not authorized")
    return sha


def git(*args):
    try:
        return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL).decode("utf-8")
    except (subprocess.CalledProcessError, OSError, UnicodeError):
        raise GateError("Trusted Git history could not be verified") from None


def get_prior_names(raw, project):
    """Historical data can narrow authorization, never grant it."""
    from repo_registry.config import StrictLoader, resolve_repository_name

    try:
        if len(raw.encode("utf-8")) > 128_000:
            raise ValueError()
        data = yaml.load(raw, Loader=StrictLoader)
        entries = data["spec"]["repositories"]
        if not isinstance(entries, list):
            raise ValueError()
        result = {resolve_repository_name(project, entry)[0] for entry in entries}
        if len(result) != len(entries):
            raise ValueError()
        return result
    except (ValueError, TypeError, KeyError, RecursionError, yaml.YAMLError):
        raise GateError("Prior YAML was not valid enough to prove which names are new") from None


def project_changes(pr, files, patch_paths):
    if (not isinstance(files, list) or type(pr.get("changed_files")) is not int
            or not 0 < pr["changed_files"] <= 100 or len(files) != pr["changed_files"]):
        raise GateError("Cannot verify the complete PR file list; split the PR if it exceeds 100 files")
    entries = {}
    for file in files:
        path = file["filename"]
        old_path = file.get("previous_filename") or ""
        if path == "projects/.gitkeep" and not old_path:
            continue
        if not (path.startswith("projects/") or old_path.startswith("projects/")):
            continue
        if not MANIFEST.fullmatch(path) or file.get("status") not in {"added", "modified", "removed"}:
            raise GateError("Use canonical project files without renaming project prefixes")
        blob = file.get("sha", "")
        if file["status"] != "removed" and (not isinstance(blob, str) or not SHA.fullmatch(blob)):
            raise GateError("GitHub did not identify the reviewed manifest blob")
        entries[path] = (file["status"], blob)
    if set(entries) != set(patch_paths):
        raise GateError("PR project paths do not match the first-parent merge patch")
    return entries


def authorized_scope(pr, files, sha, registrations):
    if sha not in set(git("rev-list", "--first-parent", "HEAD").splitlines()):
        raise GateError("Merge commit is not on the trusted main first-parent history")
    parent = git("rev-parse", f"{sha}^1").strip()
    # A new trusted checkout must include every manifest being used. Later edits
    # to the same file make a queued or rerun approval stale, by design.
    paths = [p for p in git("diff", "--name-only", "-z", "--no-renames", parent, sha, "--", "projects/").split("\0") if p and p != "projects/.gitkeep"]
    scope = {}
    for path, (status, reviewed_blob) in sorted(project_changes(pr, files, paths).items()):
        if status == "removed":
            continue
        for revision in (sha, "HEAD"):
            entry = git("ls-tree", revision, "--", path)
            expected = f"100644 blob {reviewed_blob}\t{path}"
            if entry.rstrip("\n") != expected:
                raise GateError("Reviewed, merged and current manifest blobs must agree")
        after = git("show", f"{sha}:{path}")
        if git("show", f"HEAD:{path}") != after:
            raise GateError("Project file changed since the authorized merge; review a fresh PR")
        project = MANIFEST.fullmatch(path).group(1)
        if status == "added":
            if git("ls-tree", parent, "--", path):
                raise GateError("Added manifest already existed before the merge")
            before = set()
        else:
            if not git("ls-tree", parent, "--", path).startswith("100644 blob "):
                raise GateError("Cannot verify previous project file")
            before = get_prior_names(git("show", f"{parent}:{path}"), project)
        names = sorted(r.name for r in registrations[path] if r.name not in before)
        if names:
            scope[path] = names
    return scope


def restrict(scope, value, *, require_exact=False):
    names = [name for group in scope.values() for name in group]
    if not names:
        return
    if not require_exact and value == "approved-changes":
        return
    if (not require_exact and value.startswith("pilot:") and names == [value[6:]]
            and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,99}", value[6:])):
        return
    if value.startswith("exact:"):
        declared = value[6:].split(",")
        if (1 <= len(declared) <= 13
                and len(set(declared)) == len(declared)
                and all(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,99}", entry) for entry in declared)
                and sorted(names) == sorted(declared)):
            return
    raise GateError("Live scope is not approved for exactly this set of repository names")


def has_exact_names(scope, registrations):
    return any(
        row.exact_name and row.name in names
        for path, names in scope.items()
        for row in registrations[path]
    )


def main():
    from repo_registry.config import registry

    _, destination = sys.argv
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    number, pr, pushed_sha = resolve_pull_request(
        os.environ["GITHUB_EVENT_NAME"], os.environ["GITHUB_REPOSITORY"],
        os.environ["GITHUB_REF"], event, api,
    )
    sha, scope = None, {}
    if pr is not None:
        org, registrations = registry(Path.cwd())
        sha = merge_identity(pr, number, org)
        if pushed_sha is not None and sha != pushed_sha:
            raise GateError("Authorized merge does not match this exact push")
        if pr.get("changed_files") != 0:
            scope = authorized_scope(pr, api(f"pulls/{number}/files?per_page=100"), sha, registrations)
    if scope and os.environ.get("REQUIRE_REGISTRY_PROTECTION") == "1":
        branch = api("branches/main")
        if branch.get("protected") is not True:
            raise GateError("GitHub does not report main as protected")
        restrict(
            scope, os.environ.get("COGARC_PROVISIONING_SCOPE", ""),
            require_exact=has_exact_names(scope, registrations),
        )
    result = {"pr": number, "merge": sha, "scope": scope}
    with Path(destination).open("x") as output:
        json.dump(result, output, sort_keys=True)
    if os.environ.get("GITHUB_OUTPUT"):
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
            output.write("has_work=" + ("true" if scope else "false") + "\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, ValueError, TypeError, AttributeError, OSError) as exc:
        # Do not copy configuration, token, or remote response payloads into logs.
        print(str(exc) if isinstance(exc, GateError) else "Registry authorization failed closed", file=sys.stderr)
        sys.exit(1)
