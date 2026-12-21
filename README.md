# Cogarc repository registry

Declare repositories in one YAML file per project. After an authorized merge,
the framework can create missing project-prefixed repositories in the
configured GitHub organization. Repositories are private by default. This
framework does not modify or delete existing repositories.

Keep the normal project prefix unless an already-approved repository name must
match literally. On a private declaration, set `exactName: true` to use its
`name` without a prefix. Duplicate final names are rejected across all projects.
Any merged change introducing an exact name requires a protected live
`COGARC_PROVISIONING_SCOPE=exact:name1,name2,...` matching every newly declared
final name (1–13); broad or pilot scope cannot grant it. Never include secrets
or confidential project details in this public registry.

## Local checks

With Python 3.12+ and from the repo root:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m repo_registry validate
python -m repo_registry plan
python scripts/sample_preview.py
python -m unittest discover -s tests -v
```

The plan is offline. It does not check name availability or create a repository.
See the [developer docs](https://github.com/cogarc-tools/repo-registry-docs)
for the first-project walkthrough, deployment gates and failure recovery. The
docs repo is private and may require access.

Live provisioning is off until explicitly enabled; the first live pilot and
any GitHub settings changes require separate approval. See [VERSION](VERSION).
