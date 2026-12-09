"""enforcement: whether a rule that takes something of a person's acts, or only says
what it would. One switch for every such rule, one meaning:

    enforce   the rule acts: it cancels, ends or removes, after its notices
    report    it works everything out, lists and measures it and tells the person,
              in words that say nothing is taken yet, and takes nothing
    off       it does not run (a role leaves its unit out; a tool whose service runs
              anyway, the shared data's, takes off and judges nothing)

    mode = enforcement.mode(cfg.get("mode", ENFORCE), "mode", path)   at load: checked
    enforcement.acts(mode)                                            whether it acts
    enforcement.require(mode, "remove /scratch/kim/old")              in the function that
                                                                      takes: refuses but in enforce

The rules that use it: the I/O rule's cancel of jobs and its end of login processes
(cluster_tools.usage_report: io_cancel_jobs, io_end_processes), the scratch space's
cleanup (cluster_tools.scratch_space), the shared data's cleanup
(cluster_tools.shared_data, the cluster bot's round) and the maintenance window's cancel
of jobs, end of sessions and works (cluster_tools.maintenance_window: mode). A setting written as a YAML
boolean means what it meant before the modes: true enforce, false off (the Ansible
filter enforcement_mode, plugins/filter/enforcement.py, normalises it with mode()).
The function that takes calls require() itself, so no caller can make a report run
take something by forgetting to ask.

Python 3.9 or newer, standard library only.
"""

from .config import ConfigError
from .exits import CannotRun

ENFORCE, REPORT, OFF = "enforce", "report", "off"
# What a tool whose unit runs only when the rule is on reads.
MODES = (ENFORCE, REPORT)
# What a site sets.
SETTINGS = (ENFORCE, REPORT, OFF)
# How a rule on report says, in what people read, that nothing is taken yet.
REPORT_ONLY = "시행 전 (기록만)"


class NotEnforced(CannotRun):
    """A function that takes something was called while its rule is not on enforce: one
    line and the refusal's exit status (cluster_tools.cli run_main), never a traceback."""


def mode(value, name="mode", where="", allowed=MODES):
    """VALUE as a mode, checked: true is enforce and false off (a setting written before
    the modes); anything else not in ALLOWED is a ConfigError naming WHERE and NAME."""
    if value is True:
        value = ENFORCE
    elif value is False:
        value = OFF
    if value not in allowed:
        prefix = f"{where}: " if where else ""
        raise ConfigError(f"{prefix}{name} is one of {', '.join(allowed)}, not {value!r}")
    return value


def acts(value):
    """Whether a rule at mode VALUE takes what it finds."""
    return value == ENFORCE


def require(value, what):
    """Refuse (NotEnforced) to do WHAT unless the mode VALUE is enforce."""
    if not acts(value):
        raise NotEnforced(f"{what}: the rule is on {value}, not {ENFORCE}: nothing is taken")
