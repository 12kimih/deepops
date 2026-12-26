#!/usr/bin/env python3
"""The tables the Python and the Rust both go by, kept in the Python and written into Rust.

    shared_tables.py write     every crates/*/src/tables.rs and ct-notify's earlier_titles.rs, from
                               the Python's own modules
    shared_tables.py check     says which is not what the Python says, or cannot be read from it any
                               more. It fails for none: the Python moves without asking the Rust, and
                               what uses it is judged anew

Ansible's plugins read these modules, so they stay; a table copied by hand would part from
its original at the first change of one of them. The Python is the one source: palettes, the
messages' English, Slurm's states, reasons and fields, the forms of a size, the rules, the
modes. The functions that use them are written twice, and rust/judge compares them.
Standard library only, Python 3.9 or newer.
"""

import sys
from pathlib import Path

RUST = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(RUST.parent / "roles/cluster_tools_lib/files"))
from cluster_tools import (  # noqa: E402
    cards,
    cli,
    dates,
    earlier_titles,
    editors,
    emoji,
    enforcement,
    exits,
    fstypes,
    gpu_live,
    i18n,
    live,
    notices,
    render,
    rules,
    sizes,
    slack,
    slurm,
    vocab,
)

# NVIDIA's names of its cards are no site's (scripts/deepops/sensitive_guard.py).
ALLOWED = "sensitive-guard: allow (NVIDIA's models, not a site's)"
HEAD = "//! Written by `tools/shared_tables.py` from the Python package's {}. Never edited by hand.\n"


def text(value):
    """VALUE as a Rust string literal."""
    out = "".join(
        {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\t": "\\t"}.get(c)
        or (c if c.isprintable() else f"\\u{{{ord(c):x}}}")
        for c in value
    )
    return f'"{out}"'


def texts(values):
    return "&[" + ", ".join(text(v) for v in values) + "]"


def const(name, kind, value, doc):
    return f"\n/// {doc}\npub const {name}: {kind} = {value};\n"


def pairs(name, table, doc, value=text, kind="&str"):
    rows = "".join(f"    ({text(k)}, {value(v)}),\n" for k, v in table)
    return const(name, f"&[(&str, {kind})]", f"&[\n{rows}]", doc)


def ct_text():
    """The English of each message, sorted for the search."""
    return HEAD.format("i18n") + pairs(
        "ENGLISH", sorted(i18n.EN.items()), "The English of each message, by its Korean."
    )


def ct_term():
    flavours = list(render.FLAVOURS)
    names = {role: "Own" if role == "self" else role.capitalize() for role in render.ROLES}
    out = HEAD.format("render and live") + "\nuse crate::palette::Role;\n"
    out += const(
        "DEFAULT_FLAVOUR",
        "usize",
        flavours.index(render.DEFAULT_FLAVOUR),
        "The place of the default among [`FLAVOURS`].",
    )
    out += const("FLAVOURS", "&[&str]", texts(flavours), "The flavours, <https://catppuccin.com/palette>.")
    rows = "".join(
        f"    (Role::{names[role]}, ["
        + ", ".join("0x" + render.PALETTES[f][entry] for f in flavours)
        + "]),\n"
        for role, entry in render.ROLES.items()
    )
    out += const(
        "COLOURS",
        f"&[(Role, [u32; {len(flavours)}])]",
        f"&[\n{rows}]",
        "The colour of each role in each of the flavours.",
    )
    keys = "".join(
        "    (&[" + ", ".join(f"0x{b:02x}" for b in key) + f"], {text(action)}),\n"
        for key, action in live.KEYS.items()
    )
    return out + const(
        "KEYS",
        "&[(&[u8], &str)]",
        f"&[\n{keys}]",
        "What a key does in the live view, by the bytes a terminal sends for it.",
    )


def ct_slurm():
    out = HEAD.format("vocab, slurm and sizes")
    out += const(
        "OUTSIDE_SLURM",
        "&str",
        text(vocab.OUTSIDE_SLURM),
        "The state and QoS of a GPU a process outside any job uses.",
    )
    out += const(
        "PAST",
        "&str",
        text(vocab.PAST),
        "What a list of the past calls a `QoS` or a partition the site no longer has.",
    )
    out += const("GPU_GENERATIONS", "&[&[&str]]", "&[\n" + "".join(f"    {texts(models)}, // {ALLOWED}\n" for _, models in vocab.GPU_GENERATIONS) + "]",
                 "NVIDIA's generations, the oldest first, the models of each in order.")  # fmt: skip
    out += const("GPU_LOOKUP", "&[&str]", "&[\n    " + texts(vocab.GPU_LOOKUP)[2:-1] + f", // {ALLOWED}\n]",
                 "The models in the order a name is searched for them.")  # fmt: skip
    out += const(
        "QOS_TIERS", "&[&str]", texts(vocab.QOS_TIERS), "The tiers a QoS is shown by, the last served first."
    )
    out += const("QOS_ORDER", "&[&str]", texts(vocab.QOS_ORDER), "The first words of QoS names in order.")
    out += const("NODE_CLASSES", "&[&str]", texts(vocab.NODE_CLASSES), "The words a node's state is one of.")
    out += const(
        "OPEN_CLASSES", "&[&str]", texts(sorted(vocab.OPEN_CLASSES)), "The classes that still take new work."
    )
    out += const("DOWN", "&[&str]", texts(sorted(vocab.DOWN_FLAGS)), "Flags of a node nobody can use.")
    out += const("DRAIN", "&[&str]", texts(sorted(vocab.DRAIN_FLAGS)), "Flags of a node closed to new jobs.")
    out += pairs("BASE", vocab.BASE_CLASS.items(), "The class of a node's base state.")
    out += pairs("NODE_HELP", vocab.NODE_HELP.items(), "What each class means.")
    out += pairs("JOB_STATE_KO", vocab.JOB_STATE_KO.items(), "A job's state as a Korean sentence says it.")
    out += pairs("JOB_CODES", vocab.JOB_CODES.items(), "squeue's code for each state of a job.")
    out += const(
        "JOB_HOLDS", "&[&str]", texts(sorted(vocab.JOB_HOLDS)), "States that still own their allocation."
    )
    out += const(
        "JOB_FINISHED", "&[&str]", texts(sorted(vocab.JOB_FINISHED)), "States of a job that has ended."
    )
    out += const(
        "ENDED_REASONS",
        "&[&str]",
        texts(sorted(vocab.ENDED_REASONS)),
        "Reasons a job ended, never one to wait.",
    )
    out += const(
        "REASON_CLASSES", "&[&str]", texts(vocab.REASON_CLASSES), "The families of pending reasons, in order."
    )
    out += pairs(
        "REASON_RULES", vocab.REASON_RULES, "The patterns of each family, tried in order.", texts, "&[&str]"
    )
    out += pairs("REASON_TITLE", vocab.REASON_TITLE.items(), "Each family's title.")
    out += pairs("REASON_CODES", vocab.REASON_CODES.items(), "Codes each family has, for the help.")
    out += pairs("REASON_HELP", vocab.REASON_HELP.items(), "What each family means.")
    for name in ("REASON_JOIN", "UNRUNNABLE", "UNRUNNABLE_KO", "IO_SHARE", "IO_OVER", "RULE_CANCEL_MARK"):
        out += const(name, "&str", text(getattr(vocab, name)), f"The Python's `vocab.{name}`.")
    out += const(
        "OVER_CPU_LIMIT",
        "&[&str]",
        texts(sorted(vocab.OVER_CPU_LIMIT)),
        "Slurm's reasons for a job of more CPUs a node than its partition lets it have.",
    )
    out += const("TWIN", "&str", text(slurm.TWIN), "The end of the name of a partition's twin for CPU jobs.")
    out += const("TIMEOUT", "u64", slurm.DEFAULT_TIMEOUT, "Seconds a Slurm client may take.")
    out += const(
        "ASK_SECONDS", "u64", slurm.ASK_SECONDS, "How often one program may ask Slurm the same question."
    )
    out += const("SHARE_SOCKET", "&str", text(slurm.SHARE_SOCKET), "The host's shared Slurm read.")
    out += const(
        "SHARE_ENV", "&str", text(slurm.SHARE_ENV), "The variable that names another socket, empty for none."
    )
    kinds = "".join(
        f"    Query {{\n        kind: {text(kind)},\n        command: {texts(command)},\n        list: {text(key)},\n"
        f"        fields: {texts(slurm.FIELDS[kind])},\n        shared: {str(kind in slurm.SHARED).lower()},\n"
        f"        of_one_cluster: {str(kind in slurm.LOCAL_CLUSTER).lower()},\n    }},\n"
        for kind, (command, key) in slurm.QUERIES.items()
    )
    out += "\nuse crate::read::Query;\n" + const(
        "QUERIES", "&[Query]", f"&[\n{kinds}]", "Every read of Slurm, and the fields relied on in it."
    )
    forms = "".join(
        f"    Form {{\n        name: {text(name)},\n        reader: {text(f.reader)},\n"
        f"        units: &[{', '.join(f'({text(u)}, {b})' for u, b in f.units.items())}],\n"
        f"        decimal: &[{', '.join(f'({text(u)}, {b})' for u, b in f.decimal.items())}],\n"
        f"        bare: {f.bare},\n        fold: {str(f.fold).lower()},\n        percent: {str(f.percent).lower()},\n"
        f"        fractions: {str(f.fractions).lower()},\n    }},\n"
        for name, f in sizes.FORMS.items()
    )
    out += "\nuse crate::sizes::Form;\n" + const(
        "FORMS", "&[Form]", f"&[\n{forms}]", "Each tool's way of writing a size."
    )
    return out + const("NO_SIZE", "&[&str]", texts(sorted(sizes.NONE)), "Values that set no size.")


def ct_site():
    kinds = {str: "Kind::Text", dict: "Kind::Map", list: "Kind::List", (int, float): "Kind::Number", bool: "Kind::Flag",
             int: "Kind::Whole"}  # fmt: skip
    out = HEAD.format("rules and enforcement") + "\nuse crate::config::Kind;\nuse crate::rules::Rule;\n"
    for name, keys in (("RULES_KEYS", rules.CONFIG_KEYS), ("RULES_OPTIONAL", rules.CONFIG_OPTIONAL)):
        out += pairs(
            name, keys.items(), "Keys of the rules file, with their kinds.", kinds.__getitem__, "Kind"
        )
    out += const(
        "RULES_RETIRED", "&[&str]", texts(rules.CONFIG_RETIRED), "Keys an older rules file may still have."
    )
    out += const("RULES_PATH", "&str", text(rules.PATH), "The rules file of a host.")
    rows = "".join(
        "    Rule {\n" + "".join(f"        {field}: {text(getattr(r, field))},\n" for field in
                                 ("id", "title", "action", "enforcer")) + f"        settings: {texts(r.settings)},\n"
        + "".join(f"        {field}: {text(getattr(r, field))},\n" for field in ("check", "anchor", "group")) + "    },\n"
        for r in rules.RULES
    )  # fmt: skip
    out += const("RULES", "&[Rule]", f"&[\n{rows}]", "Every rule, in the order each list has them.")
    out += const("RULE_STATES", "&[&str]", texts(rules.STATES), "The states a rule can be in for a person.")
    out += const(
        "GROUPS",
        "&[&str]",
        texts(rules.GROUPS),
        "What the rules are about, in the order a person reads them.",
    )
    for name in ("BARRED", "MUST_STOP", "RULE"):
        out += const(name, "&str", text(getattr(rules, name)), f"The Python's `rules.{name}`.")
    out += const(
        "NEAR", "f64", rules.NEAR, "How full a limit is a warning, for a rules file that does not say."
    )
    out += const(
        "MODES", "&[&str]", texts(enforcement.MODES), "What a tool that runs only when its rule is on reads."
    )
    out += const("SETTINGS", "&[&str]", texts(enforcement.SETTINGS), "What a site sets a rule to.")
    return out + const(
        "REPORT_ONLY",
        "&str",
        text(enforcement.REPORT_ONLY),
        "How a rule on report says that nothing is taken yet.",
    )


def ct_prom():
    out = HEAD.format("gpu_live")
    out += pairs("SERIES", gpu_live.SERIES.items(), "The query of each live figure of a GPU, in their order.")
    out += const("OUTSIDE", "&str", text(gpu_live.OUTSIDE), "The query of the processes on GPUs in no job.")
    return out + const("LIVE_TIMEOUT", "u64", gpu_live.TIMEOUT, "Seconds a view waits for its live figures.")


def ct_sys():
    out = HEAD.format("exits, dates and fstypes")
    out += const("NOTE", "&str", text(exits.note()), "The exit statuses, as a command's help states them.")
    out += const("NOTE_JUDGES", "&str", text(exits.note(True)), "The same for a command that judges risk.")
    out += const("WEEKDAYS", "&[&str]", texts(dates.WEEKDAYS), "The days from Monday, in Korean.")
    out += const("WEEKDAYS_EN", "&[&str]", texts(dates.WEEKDAYS_EN), "The days from Monday, in English.")
    shared = "Types whose data another host serves or many mount."
    out += const("NETWORK_FSTYPES", "&[&str]", texts(fstypes.NETWORK_FSTYPES), shared)
    many = "Those many hosts mount at once."
    return out + const("PARALLEL_FSTYPES", "&[&str]", texts(fstypes.PARALLEL_FSTYPES), many)


def ct_hosts():
    return HEAD.format("editors") + pairs(
        "SERVERS",
        editors.SERVERS.items(),
        "The folder below a home an editor installs its server in, and the path of the server's program there, a pattern.",
    )


def ct_cli():
    out = HEAD.format("cli")
    out += pairs(
        "COMPLETERS",
        cli.COMPLETERS.items(),
        "The shell command that lists each kind of value, for completion.",
    )
    return out + pairs("FEATURES", cli.FEATURES.items(), "The site fact that says a cluster runs a feature.")


def ct_notify():
    out = HEAD.format("emoji, cards, notices and slack")
    out += const("REPORT", "&str", text(emoji.REPORT), "Before the title of a usage report.")
    out += pairs(
        "STATE", emoji.STATE.items(), "The mark of a rule's state, empty for one that needs nothing."
    )
    out += pairs("ALERT", emoji.ALERT.items(), "The mark of an alert's severity, and of one resolved.")
    out += pairs("SEVERITY", cards.SEVERITY.items(), "The word of an alert's severity, the worst first.")
    out += pairs("TITLES", cards.TITLES.items(), "The title of each section and list.")
    status = [(k, (resource, period)) for k, (resource, period) in cards.STATUS_MESSAGES.items()]
    pair = "(&str, &str)"
    out += pairs("STATUS_MESSAGES", status, "What each status message is the status of, and its period's word.",
                 lambda v: f"({text(v[0])}, {text(v[1])})", pair)  # fmt: skip
    out += const("STATUS", "&str", text(cards.STATUS), "What a status message's title ends with.")
    out += pairs(
        "DAY_LOGS",
        cards.DAY_LOGS.items(),
        "Each day log's name, then what one entry is and what more are.",
        lambda v: f"({', '.join(map(text, v))})",
        "(&str, &str, &str)",
    )
    out += pairs(
        "COLUMNS",
        cards.COLUMNS.items(),
        "The header of each column of a status message's table, and whether it holds figures.",
        lambda v: f"({text(v[0])}, {str(v[1]).lower()})",
        "(&str, bool)",
    )
    kinds = {notices.ACTION: "Kind::Action", notices.STATE: "Kind::State", notices.EVENT: "Kind::Event"}
    out += "\nuse crate::notices::Kind;\n" + pairs(
        "KINDS", notices.KINDS.items(), "What each kind of notice is of.", kinds.__getitem__, "Kind"
    )
    known = (
        ("REACHES_NOBODY", slack.REACHES_NOBODY, "The Web API methods known to reach no person."),
        ("POSTS", slack.POSTS, "Those that go by their place and what they say."),
        ("CANVASES", slack.CANVASES, "Those that write a canvas, which go so too."),
        ("POST_PARAMS", slack.POST_PARAMS, "What the client itself gives a post or an edit."),
    )
    for name, values, doc in known:
        out += const(name, "&[&str]", texts(sorted(values)), doc)
    return out + pairs(
        "LANGUAGE", slack.LANGUAGE.items(), "The language of each role a channel has, and of a DM."
    )


def ct_notify_earlier_titles():
    """In a file of its own, for its words stay as they were posted: the glossary's check
    (scripts/deepops/terms.py) passes over it, and over nothing else of the crate."""
    out = HEAD.format("earlier_titles")
    return out + pairs(
        "STATUS",
        earlier_titles.STATUS.items(),
        "The titles each status message had before, newest first.",
        texts,
        "&[&str]",
    )


CRATES = (ct_cli, ct_hosts, ct_notify, ct_prom, ct_site, ct_slurm, ct_sys, ct_term, ct_text)


FILES = {
    **{f"{crate.__name__.replace('_', '-')}/src/tables.rs": crate for crate in CRATES},
    "ct-notify/src/earlier_titles.rs": ct_notify_earlier_titles,
}


def main(argv):
    if argv not in (["write"], ["check"]):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    unread = 0
    for name, written in FILES.items():
        path = RUST / "crates" / name
        try:
            now = written()
        except Exception as e:  # a name the Python has moved, or one that holds another thing now
            unread += 1
            why = f"{path.relative_to(RUST.parent)} cannot be read from the Python any more ({type(e).__name__}: {e})"
            print(f"warning: {why}; whoever ports that mends rust/tools/shared_tables.py")
            continue
        if path.exists() and path.read_text(encoding="utf-8") == now:
            continue
        if argv == ["write"]:
            path.write_text(now, encoding="utf-8")
        else:
            print(f"warning: {path.relative_to(RUST.parent)} is not what the Python says; whoever ports that runs rust/tools/shared_tables.py write")  # fmt: skip
    return 1 if unread and argv == ["write"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
