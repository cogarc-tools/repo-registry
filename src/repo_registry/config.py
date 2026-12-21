"""Parse untrusted YAML as data and resolve collision-free project names."""
from dataclasses import dataclass
import json
from pathlib import Path
import re

from jsonschema import Draft202012Validator
import yaml


class ConfigError(ValueError):
    pass


class StrictLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise ConfigError("YAML aliases are not supported")
        return super().compose_node(parent, index)


def unique_mapping(loader, node):
    result = {}
    for key_node, val_node in node.value:
        key = loader.construct_object(key_node)
        if not isinstance(key, str):
            raise ConfigError("YAML mapping keys must be strings")
        if key in result:
            raise ConfigError("duplicate YAML key")
        result[key] = loader.construct_object(val_node)
    return result


StrictLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping
)


def read_data(root, relative, *, parse_json=False):
    path = root / relative
    if not path.is_file() or path != path.resolve():
        raise ConfigError(f"{relative}: expected regular file, not a symlink")
    if path.stat().st_size > 128_000:
        raise ConfigError(f"{relative}: file exceeds 128 KB")
    try:
        source = path.read_text(encoding="utf-8")
        return json.loads(source) if parse_json else yaml.load(source, Loader=StrictLoader)
    except (UnicodeError, yaml.YAMLError, ValueError, RecursionError) as exc:
        raise ConfigError(f"{relative}: invalid {'JSON' if parse_json else 'YAML'}") from exc


@dataclass(frozen=True)
class Organization:
    name: str
    authorized_merger: str
    authorized_merger_id: int


@dataclass(frozen=True)
class Registration:
    project_file: str
    project: str
    name: str
    description: str | None
    visibility: str
    exact_name: bool = False

    @property
    def topic(self):
        return self.project


def organization(root):
    org = read_data(root, "config/organization.yaml")
    if not isinstance(org, dict) or set(org) != {
        "organization", "authorized_merger", "authorized_merger_id"
    }:
        raise ConfigError("organization config needs organization, authorized_merger and authorized_merger_id")
    name, actor, actor_id = org["organization"], org["authorized_merger"], org["authorized_merger_id"]
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,37}[a-z0-9]", name):
        raise ConfigError("invalid organization")
    if (not isinstance(actor, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", actor)
            or type(actor_id) is not int or actor_id <= 0):
        raise ConfigError("invalid authorized merger")
    return Organization(name, actor, actor_id)


def resolve_repository_name(project, item):
    name = item["name"]
    exact = item.get("exactName", False)
    if (not isinstance(name, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,38}[a-z0-9]", name)
            or type(exact) is not bool):
        raise ConfigError("invalid repository name or exactName mode")
    if exact and item.get("visibility", "private") != "private":
        raise ConfigError("exactName is only available for private repositories")
    return (name if exact else f"{project}-{name}"), exact


def registry(root):
    root = root.resolve()
    org = organization(root)
    schema = Draft202012Validator(read_data(root, "schemas/project.schema.json", parse_json=True))
    declarations = {}
    if not (root / "projects").is_dir() or (root / "projects").is_symlink():
        raise ConfigError("projects directory is required and must not be a symlink")
    seen = set()
    for path in sorted((root / "projects").iterdir()):
        if path.name == ".gitkeep" and not path.is_symlink():
            continue
        if path.suffix != ".yaml":
            raise ConfigError("projects must use individual .yaml files")
        rel = path.relative_to(root).as_posix()
        project = read_data(root, rel)
        err = next(schema.iter_errors(project), None)
        if err is not None:
            where = ".".join(map(str, err.absolute_path)) or "document root"
            raise ConfigError(f"{rel}: schema violation at {where} ({err.validator})")
        prefix = project["metadata"]["name"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,38}[a-z0-9]", prefix) or path.stem != prefix:
            raise ConfigError(f"{rel}: metadata.name must match the file stem")
        entries = []
        for item in project["spec"]["repositories"]:
            name, exact = resolve_repository_name(prefix, item)
            if name in seen:
                raise ConfigError(f"{rel}: duplicate resolved repository {name}")
            seen.add(name)
            entries.append(Registration(
                rel, prefix, name, item.get("description"), item.get("visibility", "private"), exact
            ))
        declarations[rel] = tuple(entries)
    return org, declarations


def select(declarations, files=None):
    if files is None:
        files = sorted(declarations)
    if len(files) != len(set(files)):
        raise ConfigError("duplicate selected project file")
    if any(path not in declarations for path in files):
        raise ConfigError("selected project files must exist in the trusted registry")
    return tuple(entry for path in files for entry in declarations[path])
