"""The stand-in environment for a live run that must not reach GitHub: the tests' stand-in gh
(tests/fake_gh.py: no account signed in, nothing reaches GitHub) and its curl and wget guards
(a line naming GitHub refused as if offline), written to FOLDER, their runs noted in
FOLDER/stand-in.jsonl. It prints the line that puts them first on the PATH:

    eval "$(python scripts/standin_env.py FOLDER)"

Then the live scripts run as the owner's Chief of Staff would, with no real gh: live_agents
skips A6 and B1's checks of the real test PR, and live_restart needs COPILOT_GITHUB_TOKEN set.
"""

import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))
import fake_gh  # pyright: ignore[reportMissingImports]


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    folder = Path(sys.argv[1]).resolve()
    fake_gh.install(folder, folder / "stand-in.jsonl", strict=False, nets=True)
    print(f'export PATH={shlex.quote(str(folder))}:"$PATH"')
    return 0


if __name__ == "__main__":
    sys.exit(main())
