# Repository guardrails

- Use reviewable PRs. Do not merge, activate provisioning, change credentials,
  or alter GitHub settings as part of implementation or testing.
- Keep all regular tests offline with mock GitHub responses. Never give a PR
  workflow the provisioning token or pass it to project-controlled code.
- Create missing repositories from the exact authorized change scope only.
  Existing repositories are read-only; removing a declaration changes no GitHub
  repository. Do not add deletion, archival, settings reconciliation, or profiles.
- Update the separate repo-registry-docs repository when behavior changes.
- Run `python -m unittest discover -s tests -v` and `python -m repo_registry validate`.
