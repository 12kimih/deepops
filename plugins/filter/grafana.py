"""roles/grafana: where one component's dashboards go (tasks_from: dashboards), and what its
secret_key was and holds (tasks/secret_key.yml)."""

import configparser


def _fail(text):
    from ansible.errors import AnsibleFilterError

    raise AnsibleFilterError(text)


def grafana_dashboard_set(sets, name, folders, root, forms=None):
    """{files: [{src, dest}], dirs, elsewhere} of the set NAME of grafana_dashboard_sets
    SETS: each file of src/dashboards (src: its form in FORMS, grafana_dashboard_forms,
    where it has one) at ROOT/<folder>/<NAME>/ under its own name (dest), where the
    provider of that folder, a key of FOLDERS, reads it; the directories it fills (dirs);
    and its directories in the other folders and of the earlier layout, ROOT/<NAME>,
    that it leaves empty (elsewhere)."""
    forms = forms or {}
    if not isinstance(forms, dict):
        _fail(f"grafana_dashboard_forms maps a file to its form, not {forms!r}")
    if not isinstance(sets, dict) or name not in sets:
        _fail(f"grafana_dashboard_sets has no set {name!r}")
    if not isinstance(folders, dict) or not folders:
        _fail(f"grafana_dashboard_folders is a mapping of UID to title, not {folders!r}")
    if name in folders:
        _fail(f"the dashboard set {name!r} has a folder's name: their directories would mix")
    by_folder = sets[name]
    if not isinstance(by_folder, dict) or not by_folder:
        _fail(f"the dashboard set {name!r} maps folders to files, not {by_folder!r}")
    files, dirs = [], []
    for folder, names in by_folder.items():
        if folder not in folders:
            _fail(
                f"the dashboard set {name!r} puts files in {folder!r}, which grafana_dashboard_folders lacks"
            )
        if not isinstance(names, list) or not names:
            _fail(f"the dashboard set {name!r} lists no files in {folder!r}")
        dirs.append(f"{root}/{folder}/{name}")
        files += [{"src": str(forms.get(n, n)), "dest": f"{root}/{folder}/{name}/{n}"} for n in names]
    elsewhere = [f"{root}/{f}/{name}" for f in folders if f not in by_folder] + [f"{root}/{name}"]
    return {"files": files, "dirs": dirs, "elsewhere": elsewhere}


def grafana_folders_filled(folders, sets, own, components):
    """The FOLDERS ({uid: title}) a dashboard fills on this host: those of the set OWN
    (Grafana's own, always here) and of each set whose component, the set's name, the
    host's COMPONENTS (deepops_components) do not have absent. Grafana makes a provider's
    folder even on an empty directory, so only these get one."""
    here = {name for name, state in (components or {}).items() if state != "absent"} | {own}
    filled = {folder for name, by_folder in sets.items() if name in here for folder in by_folder}
    return {uid: title for uid, title in folders.items() if uid in filled}


def grafana_ini_secret_key(text):
    """[security] secret_key of grafana.ini TEXT, "" where it sets none: the installed one."""
    ini = configparser.ConfigParser(interpolation=None)
    ini.read_string(text)
    value = ini.get("security", "secret_key", fallback="")
    return value[3:-3] if len(value) >= 6 and value.startswith('"""') and value.endswith('"""') else value


def grafana_secrets_named(found):
    """The list of grafana_secrets.py (roles/grafana) in words, one each."""
    return [f"{f['kind']} {f['name']} (organisation {f['org']})" for f in found]


class FilterModule:
    def filters(self):
        return {
            "grafana_dashboard_set": grafana_dashboard_set,
            "grafana_folders_filled": grafana_folders_filled,
            "grafana_ini_secret_key": grafana_ini_secret_key,
            "grafana_secrets_named": grafana_secrets_named,
        }
