"""Pass only the verified merge scope to the create-only CLI, without a shell."""
import json
import os
import subprocess
import sys
from pathlib import Path

scope = json.loads(Path(sys.argv[1]).read_text())["scope"]
if not scope or not os.environ.get("GH_TOKEN"):
    sys.exit("No authorized targets, or COGARC_TOOLS_ACTIONS_SECRET is unavailable")
args = [sys.executable, "-m", "repo_registry", "apply"]
for path, names in sorted(scope.items()):
    args.extend(("--project-file", path))
    for name in names:
        args.extend(("--allow-name", name))
raise SystemExit(subprocess.run(args, check=False).returncode)
