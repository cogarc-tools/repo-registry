# Cogarc repository registry

Declare repositories in one YAML file per project. After an authorized merge,
the framework can create missing project-prefixed repositories in the
configured GitHub organization. Repositories are private by default. This
framework does not modify or delete existing repositories.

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
