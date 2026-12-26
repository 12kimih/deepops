"""Run promtool for the monitoring tests.

Uses $PROMTOOL or promtool on PATH when it is the version of the Prometheus image the
role deploys (prometheus_container); otherwise the promtool of that image, so tests
check against the deployed version and nobody pins promtool separately. A promtool of
another version is not used: its query engine answers differently (a host's 2.43 gave
other subquery counts than 3.x), so a test would pass or fail by host. Skips when
neither such a promtool nor docker exists.

The image's is copied out once (kept()) and run as any program, not in a container for
each run: what a container reads the step cache cannot see, so every check ran all of
them again, four minutes of the alert rules with nothing changed.
"""

import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import containers  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import image_tool  # noqa: E402

RENDERED = ROOT / "roles/prometheus/templates/rules"


def render_rules(directory, mounts=("/home",)):
    """The role's rendered rule files (templates/rules: a rule per measured mount) written
    into DIRECTORY for the measured MOUNTS, as the role renders them: their paths."""
    import json

    import jinja2

    env = jinja2.Environment(trim_blocks=True, keep_trailing_newline=True, undefined=jinja2.StrictUndefined)
    env.filters["comment"] = lambda text: "# " + text
    env.filters["to_json"] = json.dumps
    out = []
    Path(directory).mkdir(parents=True, exist_ok=True)
    for source in sorted(RENDERED.glob("*.yml")):
        text = env.from_string(source.read_text()).render(
            ansible_managed="rendered for a test", io_fairness_models={m: {} for m in mounts}
        )
        out.append(Path(directory, source.name))
        out[-1].write_text(text)
    return out


def prometheus_image():
    defaults = (ROOT / "roles/prometheus/defaults/main.yml").read_text()
    return re.search(r'^prometheus_container:\s*"?([^"\s]+)"?', defaults, re.MULTILINE).group(1)


def prometheus_version():
    """The deployed image's version, from its tag (v3.17.0: 3.17.0)."""
    return re.search(r":v?([0-9][^@]*)", prometheus_image()).group(1)


def local_promtool():
    """$PROMTOOL or promtool on PATH, when it is the deployed version; else None."""
    tool = shutil.which(os.environ.get("PROMTOOL", "promtool"))
    if not tool:
        return None
    said = subprocess.run([tool, "--version"], capture_output=True, text=True, check=False).stdout
    found = re.search(r"version (\S+)", said)
    return tool if found and found.group(1) == prometheus_version() else None


def kept():
    """The deployed image's promtool (scripts/deepops/image_tool.py)."""
    image, program = prometheus_image(), "/bin/promtool"
    if not image_tool.place(image, program).exists() and not containers.available():
        raise unittest.SkipTest(f"no promtool {prometheus_version()}: set PROMTOOL or install docker")
    return image_tool.kept(image, program, containers.docker)


def run(args, cwd):
    """promtool ARGS in CWD, in UTC: an alert writes a time as its host's clock says it."""
    return subprocess.run([local_promtool() or kept(), *args], cwd=cwd, capture_output=True, text=True,
                          check=False, env={**os.environ, "TZ": "UTC"})  # fmt: skip
