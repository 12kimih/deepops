"""Building blocks for the Grafana dashboards deepops ships.

Every dashboard is written in Python from these helpers, so panel styling, layout,
units, colours and the query conventions live in one place:
  - each query deduplicates on the dimension it draws (max, max by (...)) before it
    sums or averages, so a changed label on a scrape target never splits a line or
    doubles a total;
  - gaps stay gaps (no "null as zero"); a panel says in words when there is nothing
    to show;
  - state colours mean the same thing on every dashboard.
"""

import json
import re

DATASOURCE = {"type": "prometheus", "uid": "${datasource}"}
WIDTH = 24

# One colour per Slurm node state, on every dashboard.
STATE_COLORS = {
    "allocated": "blue",
    "mixed": "purple",
    "idle": "green",
    "completing": "light-blue",
    "draining": "yellow",
    "drained": "orange",
    "maintenance": "light-orange",
    "down": "red",
    "failed": "dark-red",
    "error": "dark-red",
    "other": "text",
}


# Every shipped dashboard carries this tag; each one's header lists the others by it.
TAG = "deepops"
# The dashboards a link opens, by uid (tests/monitoring/test_dashboards.py: each a
# shipped dashboard that has the variable the link sets).
GPU_NODES = "gpu-nodes"  # one GPU node: var hostname
HOSTS = "node-exporter-hosts"  # one host, any kind: var nodename
GPU_ALLOCATION = "slurm-gpu-allocation"  # jobs and their GPUs: vars user, job_id


def link(title, uid, **variables):
    """A data link to dashboard UID with VARIABLES set (a value may be a Grafana
    expression such as ${__value.raw}), over the same time range."""
    params = "".join(f"var-{name}={value}&" for name, value in variables.items())
    return {"title": title, "url": f"/d/{uid}?{params}${{__url_time_range}}"}


def host_links(value):
    """A host's two dashboards, for a cell or a series that names it."""
    return [link("GPU node", GPU_NODES, hostname=value), link("Host", HOSTS, nodename=value)]


def job_links(value):
    return [link("This job", GPU_ALLOCATION, job_id=value)]


def query(expr, legend="", *, instant=False, table=False, ref=None):
    target = {"expr": expr, "legendFormat": legend, "datasource": DATASOURCE}
    if instant:
        target["instant"] = True
        target["range"] = False
    if table:
        target["format"] = "table"
    if ref:
        target["refId"] = ref
    return target


def _targets(queries):
    out = []
    for i, q in enumerate(queries):
        q = dict(q)
        q.setdefault("refId", chr(ord("A") + i))
        out.append(q)
    return out


def _color_overrides(colors):
    return [
        {
            "matcher": {"id": "byName", "options": name},
            "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}],
        }
        for name, color in colors.items()
    ]


def _panel(kind, title, w, h, queries, *, description="", defaults=None, overrides=(), options=None, **extra):
    panel = {
        "type": kind,
        "title": title,
        "description": description,
        "datasource": DATASOURCE,
        "w": w,
        "h": h,
        "fieldConfig": {"defaults": defaults or {}, "overrides": list(overrides)},
        "options": options or {},
        "targets": _targets(queries),
    }
    panel.update(extra)
    return panel


def timeseries(
    title,
    queries,
    *,
    unit="none",
    w=12,
    h=8,
    description="",
    stack=False,
    min=0,
    max=None,
    decimals=None,
    legend="list",
    calcs=("lastNotNull",),
    negative=None,
    colors=None,
    no_value=None,
    fill=None,
    links=(),
):
    """Lines (or a stack) over time. `negative` names a series, or /regex/, drawn below the axis.
    `links` are data links on every series (link(), host_links(), job_links()). One line a
    host, account or another of PLACED is in the site's order; a table legend of anything else ranks, the largest first."""
    placed = [PLACED_LINE.fullmatch(q["legendFormat"]) for q in queries]
    if all(placed):
        queries = [dict(q, expr=in_place(q["expr"], m[1])) for q, m in zip(queries, placed, strict=True)]
    custom = {
        "drawStyle": "line",
        "lineWidth": 1,
        "fillOpacity": fill if fill is not None else (60 if stack else 10),
        "spanNulls": False,
        "showPoints": "never",
        "stacking": {"mode": "normal" if stack else "none", "group": "A"},
    }
    defaults = {"unit": unit, "custom": custom, "color": {"mode": "palette-classic"}}
    if min is not None and negative is None:
        defaults["min"] = min
    if max is not None:
        defaults["max"] = max
    if decimals is not None:
        defaults["decimals"] = decimals
    if no_value:
        defaults["noValue"] = no_value
    if links:
        defaults["links"] = list(links)
    overrides = _color_overrides(colors or {})
    if negative:
        matcher = (
            {"id": "byRegexp", "options": negative}  # with the slashes: Grafana matches a bare pattern whole
            if negative.startswith("/")
            else {"id": "byName", "options": negative}
        )
        overrides.append(
            {"matcher": matcher, "properties": [{"id": "custom.transform", "value": "negative-Y"}]}
        )
    table = legend == "table"
    options = {
        "legend": {
            "showLegend": True,
            "displayMode": legend,
            "placement": "right" if table else "bottom",
            "calcs": list(calcs),
        },
        "tooltip": {"mode": "multi", "sort": "desc"},
    }
    if table and not all(placed):
        options["legend"].update({"sortBy": "Last *", "sortDesc": True})
    return _panel(
        "timeseries",
        title,
        w,
        h,
        queries,
        description=description,
        defaults=defaults,
        overrides=overrides,
        options=options,
    )


def stat(
    title,
    expr,
    *,
    unit="none",
    w=4,
    h=4,
    description="",
    decimals=None,
    thresholds=None,
    no_value=None,
    graph=False,
    field=None,
    value_size=None,
):
    """One current number. Thresholds are [(value, colour), ...] from the lowest; none = plain text.
    `field` shows that label of the series instead of its value (a hostname, a kernel)."""
    steps = [{"color": "text", "value": None}]
    if thresholds:
        steps = [{"color": thresholds[0][1], "value": None}] + [
            {"color": color, "value": value} for value, color in thresholds[1:]
        ]
    defaults = {
        "unit": unit,
        "color": {"mode": "thresholds"},
        "thresholds": {"mode": "absolute", "steps": steps},
    }
    if decimals is not None:
        defaults["decimals"] = decimals
    if no_value:
        defaults["noValue"] = no_value
    options = {
        "reduceOptions": {
            "calcs": ["lastNotNull"],
            "fields": f"/^{field}$/" if field else "",
            "values": False,
        },
        "colorMode": "none" if field else "value",
        "graphMode": "area" if graph else "none",
        "textMode": "value",
        "justifyMode": "center",
        "wideLayout": True,
    }
    if value_size:
        options["text"] = {"valueSize": value_size}
    return _panel(
        "stat",
        title,
        w,
        h,
        [query(expr, table=bool(field))],
        description=description,
        defaults=defaults,
        options=options,
    )


# The labels that name a host: what is listed by one is in the site's order, not by name.
HOST_LABELS = ("host", "node", "hostname")
# What is listed by one of these goes by its place in the site's order (place_order,
# cluster_tools.order): everything ascends.
PLACED = (*HOST_LABELS, "gpu_type", "partition", "qos", "account")
# A legend that is one of them and no more.
PLACED_LINE = re.compile(r"\{\{\s*(" + "|".join(PLACED) + r")\s*\}\}")


def host_order(label):
    """Each host's place in the site's order (roles/prometheus deepops_host_order, one from
    every Prometheus), the host as LABEL: its value, and its label place."""
    return f'max by ({label}, place) (label_replace(deepops_host_order, "{label}", "$1", "for_host", "(.+)"))'


def place_order(label):
    """The places of LABEL's values, one of PLACED."""
    if label in HOST_LABELS:
        return host_order(label)
    return f"max by ({label}, place) (deepops_{label}_order)"


def by_place(expr, label, place="place"):
    """EXPR with the place of each LABEL as the label PLACE, for a table to sort by; one the
    order does not name comes last."""
    order = place_order(label)
    if place != "place":
        order = f'max by ({label}, {place}) (label_replace({order}, "{place}", "$1", "place", "(.+)"))'
    return (f"(({expr}) * on ({label}) group_left ({place}) ({order} > bool 0)) or "
            f'label_replace(({expr}) unless on ({label}) {order}, "{place}", "~", "", "")')  # fmt: skip


def by_gpu(expr):
    """EXPR, a row a GPU (labels partition, node and gpu), with its place among the GPUs: by
    its pool, its node, then its number there."""
    placed = by_place(by_place(expr, "partition", "pool_place"), "node", "node_place")
    padded = f'label_replace({placed}, "gpu_place", "0$1", "gpu", "([0-9])")'
    padded = f'label_replace({padded}, "gpu_place", "$1", "gpu", "([0-9]{{2,}})")'
    return f'label_join({padded}, "place", " ", "pool_place", "node_place", "gpu_place")'


def in_place(expr, label):
    """EXPR over time, its LABEL's values in the site's order: a range query answers its series by
    their labels, so the place goes into one that comes before every other."""
    return f'label_replace({by_place(expr, label)}, "_place", "$1", "place", "(.+)")'


# table()'s sort of a table with a row a GPU (by_gpu).
GPUS = "gpus"


def _sorted_by(field):
    """The transformations that sort a table by FIELD: one of PLACED, or GPUS, by its place."""
    fields = ["place"] if field in (*PLACED, GPUS) else [field]
    return [{"id": "sortBy", "options": {"sort": [{"field": f}]}} for f in fields]


def host_variable(name, expr, label, *, label_text=None):
    """A variable of the hosts EXPR's LABEL names, in the site's order."""
    hosts, order = f"max by ({label}) ({expr}) * 0", host_order(label)
    ordered = f"({hosts} + on ({label}) max by ({label}) ({order})) or ({hosts} + 1e6)"
    return query_variable(name, f"query_result(sort({ordered}))", f'/{label}="([^"]+)"/', label=label_text)


def bars(title, expr, by, *, unit="percentunit", w=12, h=8, description="", max=1, decimals=0, no_value=None):
    """One vertical bar per value of label `by`, sorted by it, hosts in the site's order (an
    instant table query)."""
    if by in PLACED:
        expr = by_place(expr, by)
    defaults = {
        "unit": unit,
        "min": 0,
        "decimals": decimals,
        "displayName": "${__data.fields." + by + "}",
        "color": {"mode": "continuous-GrYlRd"},
    }
    if max is not None:
        defaults["max"] = max
    if no_value:
        defaults["noValue"] = no_value
    options = {
        "orientation": "vertical",
        "displayMode": "basic",
        "showUnfilled": True,
        "valueMode": "color",
        "namePlacement": "auto",
        "sizing": "auto",
        "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": True},
    }
    return _panel(
        "bargauge",
        title,
        w,
        h,
        [query(expr, instant=True, table=True)],
        description=description,
        defaults=defaults,
        options=options,
        transformations=_sorted_by(by),
    )


def table(
    title,
    expr,
    columns,
    *,
    w=24,
    h=8,
    description="",
    sort=None,
    value=None,
    no_value="None",
    colors=None,
    links=None,
):
    """An instant table with exactly `columns`, in that order. `value` = (name, unit, colour scheme)
    names and formats the query's value column; `colors` = {column: {regex: colour}} colours
    text cells by what they say; `links` = {column: [link, ...]} makes its cells links."""
    overrides = [
        {
            "matcher": {"id": "byName", "options": column},
            "properties": [{"id": "links", "value": list(items)}],
        }
        for column, items in (links or {}).items()
    ]
    for column, rules in (colors or {}).items():
        mappings = [
            {"type": "regex", "options": {"pattern": pattern, "result": {"color": color, "index": i}}}
            for i, (pattern, color) in enumerate(rules.items())
        ]
        overrides.append(
            {
                "matcher": {"id": "byName", "options": column},
                "properties": [
                    {"id": "mappings", "value": mappings},
                    {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                ],
            }
        )
    rename = {}
    if value:
        name, unit, scheme = value
        rename["Value"] = name
        # NaN is a value the query could not know (a join with nothing to join).
        unknown = {"type": "special", "options": {"match": "nan", "result": {"text": "no data", "index": 0}}}
        props = [{"id": "unit", "value": unit}, {"id": "mappings", "value": [unknown]}]
        if scheme:
            props += [
                {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                {"id": "color", "value": {"mode": scheme}},
            ]
        overrides.append({"matcher": {"id": "byName", "options": name}, "properties": props})
    transformations = [
        {
            "id": "organize",
            "options": {"renameByName": rename, "indexByName": {c: i for i, c in enumerate(columns)}},
        },
        {"id": "filterFieldsByName", "options": {"include": {"names": columns}}},
    ]
    if sort in (*PLACED, GPUS):  # by a field the table does not show, so before it goes
        expr = by_gpu(expr) if sort == GPUS else by_place(expr, sort)
        transformations = [*_sorted_by(sort), *transformations]
    elif sort:
        transformations += _sorted_by(sort)
    return _panel(
        "table",
        title,
        w,
        h,
        [query(expr, instant=True, table=True)],
        description=description,
        defaults={"noValue": no_value, "custom": {"align": "auto"}},
        overrides=overrides,
        options={"showHeader": True, "cellHeight": "sm"},
        transformations=transformations,
    )


def text(title, content, *, w=24, h=3):
    panel = _panel("text", title, w, h, [], options={"mode": "markdown", "content": content})
    panel.pop("datasource")
    panel.pop("targets")
    return panel


def row(title, repeat=None):
    panel = {"type": "row", "title": title, "w": WIDTH, "h": 1, "collapsed": False, "panels": []}
    if repeat:
        panel["repeat"] = repeat
    return panel


def at(x, y, panel):
    """Pin a panel to a grid position instead of the flow (for dense hand-laid grids)."""
    return {**panel, "pos": (x, y)}


def layout(panels):
    """Place panels left to right, wrapping at the grid width (or where `at` pins them);
    give each an id."""
    x = y = line_h = 0
    out = []
    for pid, panel in enumerate(panels, start=1):
        panel = dict(panel)
        w, h = panel.pop("w"), panel.pop("h")
        if "pos" in panel:
            px, py = panel.pop("pos")
            panel["gridPos"] = {"x": px, "y": py, "w": w, "h": h}
            panel["id"] = pid
            out.append(panel)
            continue
        if x + w > WIDTH or panel["type"] == "row":
            x, y, line_h = 0, y + line_h, 0
        panel["gridPos"] = {"x": x, "y": y, "w": w, "h": h}
        panel["id"] = pid
        out.append(panel)
        x += w
        line_h = max(line_h, h)
        if panel["type"] == "row":
            x, y, line_h = 0, y + h, 0
    return out


def datasource_variable():
    return {
        "name": "datasource",
        "label": "Data source",
        "type": "datasource",
        "query": "prometheus",
        "current": {},
        "hide": 0,
        "refresh": 1,
    }


def query_variable(name, expr, regex, *, label=None, hide=False):
    """A variable filled from query_result(expr), reduced by a /regex/ capture."""
    return {
        "name": name,
        "label": label,
        "type": "query",
        "datasource": "$datasource",
        "query": expr,
        "regex": regex,
        "refresh": 1,
        "hide": 2 if hide else 0,
        "includeAll": False,
        "multi": False,
        "options": [],
        "current": {},
        "skipUrlSync": hide,
    }


# Grafana's sort of a variable's values that reads their numbers as numbers and the rest as
# text (VariableSort naturalAsc): node2 before node10, a job's ID as a number.
NATURAL = 7


def label_variable(name, metric, label, *, label_text=None):
    """A multi-select variable of LABEL's values on METRIC over the time range, All by
    default; queries match it with label=~"$name"."""
    return {
        "name": name,
        "label": label_text,
        "type": "query",
        "datasource": "$datasource",
        "query": {"query": f"label_values({metric}, {label})", "refId": f"{name}-values"},
        "definition": f"label_values({metric}, {label})",
        "refresh": 2,
        "hide": 0,
        "includeAll": True,
        "allValue": ".*",
        "multi": True,
        "sort": NATURAL,
        "options": [],
        "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
    }


def dashboard(uid, title, panels, *, tags, description, variables=(), refresh="1m", time_from="now-24h"):
    return {
        "uid": uid,
        "title": title,
        "id": None,
        "description": description,
        "tags": [TAG, *tags],
        "editable": False,
        "graphTooltip": 1,
        "refresh": refresh,
        "schemaVersion": 41,
        "time": {"from": time_from, "to": "now"},
        "timezone": "browser",
        "templating": {"list": [datasource_variable(), *variables]},
        "annotations": {"list": []},
        "links": [DASHBOARDS_LINK],
        "panels": layout(panels),
    }


# The header's menu of every shipped dashboard, keeping the time range.
DASHBOARDS_LINK = {
    "title": "Dashboards",
    "type": "dashboards",
    "tags": [TAG],
    "asDropdown": True,
    "keepTime": True,
    "includeVars": False,
    "targetBlank": False,
    "icon": "external link",
}


def render(dash):
    return json.dumps(dash, indent=2, ensure_ascii=False) + "\n"
