"""The rules as a message tells them (rules.overview): in Korean, and of a person whose login node
is another host. What `usage` itself shows, in English and on the node, is judged in usage."""

import dataclasses
import json

from cases import sq, usage
from judge import NOW


def cases():
    """The hosts and people of usage's own cases, asked by the library."""
    add = usage.Maker(sq.busy_cluster())
    prom = usage.series()
    usage.configs(add, prom)
    usage.of_the_node(add, prom)
    usage.of_prometheus(add)
    usage.of_the_roster(add, prom)
    usage.of_every_rule(add, sq.busy_cluster())
    for role in ({"MemoryMax": "1T", "CPUQuota": "250%"}, {}, None, {"TasksMax": 12345}):
        for _ in range(3):  # here for one of them, elsewhere for the others
            add(
                f"the limits of a role {len(add.made)}: {role}",
                slices=None,
                quota=None,
                config={"login_people": {"user1": role}},
            )
    out, seen = [], set()
    for number, one in enumerate(add.made):
        name = one.name.removesuffix(", as JSON")
        if (
            "submit" in one.args
            or "login-node" in one.args
            or name in seen
            or one.tty
            or "-h" in one.args
            or "--help" in one.args
        ):
            continue
        seen.add(name)
        text = one.files["usage.json"]
        try:
            url = json.loads(text).get("prometheus_url") or ""
        except (ValueError, AttributeError):
            url = ""
        here = number % 3 == 0
        call = ["overview", "user1", 5001, url, "ko" if number % 7 else "en", here, NOW + 0.5 * (number % 2)]
        host = one.host if here else [line if line.startswith("?") else f"?{line}" for line in one.host]
        out.append(dataclasses.replace(one, name=f"{name}, {'here' if here else 'elsewhere'}", program="rules", args=(), driver="ct-usage",
                                       stdin=json.dumps(call, ensure_ascii=False) + "\n", host=host))  # fmt: skip
    return out


BREAKS = [
    ("rules", 'tr("로그인 노드")', '"로그인"'),
    ("rules", 'return row(rule_id, "", limit, "elsewhere", where=where)', 'return row(rule_id, "", limit, "elsewhere")'),
    ("rules", 'if here or not cfg.get("login"):', 'if here or cfg.get("login"):'),
    ("rules", 'return (cfg.get("login_people") or {}).get(user) or cfg["login"]', 'return cfg["login"]'),
    ("rules", "from .render import span\n\n    over", "from .render import span\n\n    nodes += 1\n    over"),
    ("rules", '"tasks": lambda n: tr("프로세스 {n:,}개")', '"tasks": lambda n: tr("프로세스 {n}개")'),
    ("render", 'parts = ((hundred_millions, "억"), (ten_thousands, "만"))', 'parts = ((hundred_millions, "억"), (ten_thousands, "천"))'),
]  # fmt: skip
