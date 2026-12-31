"""Log search: every host's log lines (roles/log_search), for the administrators. It reads
VictoriaLogs in LogsQL, not Prometheus, and roles/grafana puts it in the logs' organisation
(library/grafana_logs_org.py), never in the folders everyone opens, so it stands in no set
of grafana_dashboard_sets and builds its own panels.
"""

from grafana import NATURAL

PATH = "src/dashboards/log-search.json"
SOURCE = {"type": "victoriametrics-logs-datasource", "uid": "victorialogs"}
LEVELS = ["emerg", "alert", "crit", "err", "warning", "notice", "info", "debug"]
# What the variables above the panels choose; Search is LogsQL as typed.
LINES = "{host in($host),app_name in($program)} level:in($level) ($search)"
HERE = "/d/log-search?${__url_time_range}&${search:queryparam}&${level:queryparam}"
SSHD = '{host in($host),app_name in(sshd,"sshd-session")}'
ALL = {"text": ["All"], "value": ["$__all"]}


def target(expr, kind, ref="A", legend="", **more):
    return {
        "refId": ref,
        "datasource": SOURCE,
        "editorMode": "code",
        "queryType": kind,
        "expr": expr,
        "legendFormat": legend,
        **more,
    }


def by_name(name, **properties):
    return {
        "matcher": {"id": "byName", "options": name},
        "properties": [{"id": key.replace("_", "."), "value": value} for key, value in properties.items()],
    }


def panel(number, kind, title, description, place, targets, **more):
    x, y, w, h = place
    return {
        "id": number,
        "type": kind,
        "title": title,
        "description": description,
        "datasource": SOURCE,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": targets,
        **more,
    }


def values(name, label, field, query):
    """A variable of FIELD's values in the lines of QUERY."""
    return {
        "name": name,
        "label": label,
        "type": "query",
        "datasource": SOURCE,
        "definition": query,
        "query": {
            "refId": "VictoriaLogsVariableQueryEditor-VariableQuery",
            "type": "fieldValue",
            "field": field,
            "query": query,
            "limit": 1000,
        },
        "multi": True,
        "includeAll": True,
        "allValue": "*",
        "current": ALL,
        "refresh": 2,
        "sort": NATURAL,
    }


# Stands in the dashboard's file for the names of the site's hosts.
SITE_HOSTS = "@site_hosts@"


def hosts():
    """The variable of the hosts, in the site's order, which VictoriaLogs knows nothing of:
    roles/grafana writes their names (_grafana_logs_dashboard). One it does not name is in
    All, and may be typed."""
    return {
        "name": "host",
        "label": "Host",
        "type": "custom",
        "query": SITE_HOSTS,
        "multi": True,
        "includeAll": True,
        "allValue": "*",
        "allowCustomValue": True,
        "current": ALL,
    }


def top(number, x, title, description, expr, field, label, link=None):
    """The 20 values of FIELD with the most lines of EXPR, a click searching one alone. The
    fields come as one object, labels, which the panel takes apart, as upstream's explorer
    dashboard does."""
    overrides = [by_name("Lines", custom_width=110, custom_align="right")]
    if link:
        overrides.append(by_name(label, links=[{"title": link[0], "url": link[1]}]))
    return panel(
        number,
        "table",
        title,
        description,
        (x, 8, 8, 8),
        [target(f"{expr} | top 20 ({field})", "instant")],
        fieldConfig={"defaults": {"unit": "short"}, "overrides": overrides},
        options={"showHeader": True, "cellHeight": "sm", "sortBy": [{"displayName": "Lines", "desc": True}]},
        transformations=[
            {
                "id": "extractFields",
                "options": {"source": "labels", "format": "auto", "replace": True, "keepTime": True},
            },
            {
                "id": "organize",
                "options": {
                    "excludeByName": {"Time": True},
                    "indexByName": {field: 0, "hits": 1},
                    "renameByName": {field: label, "hits": "Lines"},
                },
            },
        ],
    )


def severity():
    groups = (
        ("Errors", "red", "level:in(emerg,alert,crit,err)"),
        ("Warnings", "orange", "level:warning"),
        ("Others", "blue", "level:in(notice,info,debug)"),
    )
    return panel(
        1,
        "timeseries",
        "Lines by severity",
        "How many lines match, in each interval.",
        (0, 0, 24, 8),
        [
            target(f"{LINES} {which} | stats count() lines", "statsRange", ref, name)
            for ref, (name, _, which) in zip("ABC", groups)
        ],
        fieldConfig={
            "defaults": {
                "unit": "short",
                "min": 0,
                "decimals": 0,
                "custom": {
                    "drawStyle": "bars",
                    "fillOpacity": 80,
                    "lineWidth": 0,
                    "barWidthFactor": 0.9,
                    "showPoints": "never",
                    "stacking": {"mode": "normal", "group": "A"},
                },
            },
            "overrides": [
                by_name(name, color={"mode": "fixed", "fixedColor": color}) for name, color, _ in groups
            ],
        },
        options={
            "legend": {"showLegend": True, "displayMode": "table", "placement": "right", "calcs": ["sum"]},
            "tooltip": {"mode": "multi", "sort": "none"},
        },
    )


def build():
    return {
        "uid": "log-search",
        "title": "Log search",
        "id": None,
        "description": (
            "Every host's log lines, for the administrators. Search takes LogsQL: words, "
            '"a phrase", -not, one OR another; * is every line.'
        ),
        "tags": ["deepops", "logs"],
        "editable": False,
        "graphTooltip": 1,
        "schemaVersion": 41,
        "refresh": "",
        "time": {"from": "now-6h", "to": "now"},
        "timezone": "browser",
        "templating": {
            "list": [
                {
                    "name": "search",
                    "label": "Search",
                    "type": "textbox",
                    "query": "*",
                    "current": {"text": "*", "value": "*"},
                },
                hosts(),
                values("program", "Program", "app_name", "{host in($host)}"),
                {
                    "name": "level",
                    "label": "Severity",
                    "type": "custom",
                    "query": ",".join(LEVELS),
                    "multi": True,
                    "includeAll": True,
                    "allValue": "*",
                    "current": ALL,
                },
            ]
        },
        "annotations": {"list": []},
        "links": [
            {
                "title": "LogsQL",
                "type": "link",
                "url": "https://docs.victoriametrics.com/victorialogs/logsql/",
                "targetBlank": True,
                "icon": "doc",
            }
        ],
        "panels": [
            severity(),
            top(2, 0, "Hosts", "The hosts with the most matching lines.", LINES, "host", "Host",
                ("This host alone", HERE + "&var-host=${__value.text}")),
            top(3, 8, "Programs", "The programs with the most matching lines.", LINES, "app_name", "Program",
                ("This program alone", HERE + "&${host:queryparam}&var-program=${__value.text}")),
            top(4, 16, "Refused SSH sign-ins", "The addresses sshd refused most, on the hosts chosen.",
                SSHD + ' "Failed" | extract " from <address> port " from _msg | filter address:*', "address", "Address"),
            panel(5, "logs", "Lines", "The newest matching lines.", (0, 16, 24, 20),
                  [target(LINES, "instant", maxLines=1000)],
                  options={"showTime": True, "showLabels": False, "showCommonLabels": False, "wrapLogMessage": True,
                           "prettifyLogMessage": False, "enableLogDetails": True, "dedupStrategy": "none",
                           "sortOrder": "Descending"}),
        ],
    }  # fmt: skip
