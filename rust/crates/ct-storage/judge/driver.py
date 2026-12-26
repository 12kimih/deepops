"""The functions of ct-storage that no command calls, as the Python has them:

    driver.py LIB MODULE FUNCTION ARGUMENTS      ARGUMENTS a JSON list

prints what came back as JSON, or the refusal as the command that calls it would. The
binary ct-storage-driver takes the same words but LIB (src/bin/ct-storage-driver.rs).
"""

import json
import os
import sys

sys.path.insert(0, sys.argv[1])
from cluster_tools import cli, logins, private_dirs, shared_data, shared_data_adopt, site  # noqa: E402

site.PATH = os.environ["CLUSTER_TOOLS_SITE"]
# {module: {function}}; one that ends in "each" answers a list of values one by one.
FUNCTIONS = {
    "private_dirs": {
        "migrate": lambda paths, excluded, nested: private_dirs.migrate(paths, excluded, nested=nested),
        "activate": private_dirs.activate,
        "deactivate": private_dirs.deactivate,
        "active": private_dirs.active,
        "in_login_stack": private_dirs.in_login_stack,
    },
    "logins": {"problem_each": lambda *names: [logins.problem(n) for n in names]},
    "shared_data": {
        "file_name_each": lambda *urls: [shared_data.file_name(u) for u in urls],
        "public_address_each": lambda *found: [shared_data.public_address(a) for a in found],
        "part_sizes_each": lambda *asked: [shared_data_adopt.part_sizes(*a) for a in asked],
    },
}


def body():
    print(json.dumps(FUNCTIONS[sys.argv[2]][sys.argv[3]](*json.loads(sys.argv[4])), indent=1, sort_keys=True))


sys.exit(cli.run_main(sys.argv[2], body))
