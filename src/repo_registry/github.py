"""Small GitHub REST adapter: fixed host, no redirects, safe read retries only."""
import json
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


class ApiError(RuntimeError):
    def __init__(self, kind, status=None):
        super().__init__(kind)
        self.kind = kind
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def path_part(value):
    return quote(value, safe="")


class GitHub:
    """Authenticated GitHub.com adapter. Never accepts raw response errors or URLs."""

    def __init__(self, token, *, opener=None, sleep=time.sleep):
        if not token or not token.strip() or any(c.isspace() for c in token):
            raise ApiError("missing_or_invalid_token")
        self.token = token
        self.opener = opener or build_opener(NoRedirect())
        self.sleep = sleep

    def _request(self, method, segments, payload=None, *, optional=False, query=None):
        url = "https://api.github.com/" + "/".join(path_part(segment) for segment in segments)
        if query:
            url += "?" + urlencode(query)
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "cogarc-repo-registry/0.1",
        }
        body = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        attempts = 3 if method == "GET" else 1
        for attempt in range(attempts):
            delay = 2 ** attempt
            try:
                req = Request(url, data=body, headers=headers, method=method)
                with self.opener.open(req, timeout=12) as response:
                    data = response.read(1_000_001)
                    if len(data) > 1_000_000:
                        raise ApiError("response_too_large")
                    if not data:
                        raise ApiError("empty_response")
                    answer = json.loads(data)
                    if not isinstance(answer, dict):
                        raise ApiError("invalid_response")
                    return answer
            except HTTPError as exc:
                code = exc.code
                remaining = exc.headers.get("X-RateLimit-Remaining")
                retry_after = exc.headers.get("Retry-After", "")
                exc.close()
                if code == 404 and optional and method == "GET":
                    return None
                if code == 429 or code == 403 and (remaining == "0" or retry_after):
                    fault = ApiError("rate_limited", code)
                    if retry_after.isdigit():
                        delay = int(retry_after)
                    if delay > 15 or (remaining == "0" and not retry_after):
                        raise fault from None
                elif code == 401:
                    raise ApiError("invalid_token", code) from None
                elif code == 403:
                    raise ApiError("permission_denied", code) from None
                elif code == 422 or code == 409:
                    raise ApiError("conflict_or_invalid_request", code) from None
                elif 500 <= code < 600:
                    fault = ApiError("server_error", code)
                elif 300 <= code < 400:
                    raise ApiError("unexpected_redirect", code) from None
                else:
                    raise ApiError("api_error", code) from None
            except (URLError, TimeoutError, OSError):
                fault = ApiError("network_error")
            except (UnicodeError, json.JSONDecodeError):
                raise ApiError("invalid_response") from None
            if attempt == attempts - 1:
                raise fault from None
            self.sleep(delay)
        raise AssertionError("unreachable")

    def org(self, org):
        return self._request("GET", ["orgs", org])

    def repo(self, org, name):
        return self._request("GET", ["repos", org, name], optional=True)

    def create(self, org, entry):
        data = {"name": entry.name, "private": entry.visibility == "private", "auto_init": True}
        if entry.description is not None:
            data["description"] = entry.description
        return self._request("POST", ["orgs", org, "repos"], data)

    def branch(self, org, name, branch):
        return self._request("GET", ["repos", org, name, "branches", branch], optional=True)

    def readme(self, org, name):
        # Verify the expected file at exactly main, not an implicit default.
        url = ["repos", org, name, "contents", "README.md"]
        return self._request("GET", url, optional=True, query={"ref": "main"})

    def create_main(self, org, name, source_sha):
        return self._request("POST", ["repos", org, name, "git", "refs"],
                             {"ref": "refs/heads/main", "sha": source_sha})

    def make_main_default(self, org, name):
        return self._request("PATCH", ["repos", org, name], {"default_branch": "main"})

    def topics(self, org, name):
        return self._request("GET", ["repos", org, name, "topics"])

    def put_topics(self, org, name, topics):
        return self._request("PUT", ["repos", org, name, "topics"], {"names": topics})
