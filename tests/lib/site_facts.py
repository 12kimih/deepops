"""The site facts the programs under test decide by (cluster_tools.site.fact). A test sees no
file of the host's (host_guard), and a program that acts on people refuses without the facts,
so a module whose tests run such programs gives them its own:

    def setUpModule():
        site_facts.given(service_uids=[])
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock


def given(**facts):
    """Every reader in this process reads FACTS until the module's tests are done; their path."""
    from cluster_tools import site

    directory = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(directory.cleanup)
    path = Path(directory.name) / "cluster.json"
    path.write_text(json.dumps(facts))
    patch = mock.patch.object(site, "PATH", str(path))
    patch.start()
    unittest.addModuleCleanup(patch.stop)
    return str(path)
