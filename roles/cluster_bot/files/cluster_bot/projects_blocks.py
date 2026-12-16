"""Block Kit for the collaboration folders (cluster_bot.projects): the Home tab's section,
the forms, and the notice a person gets once a change is deployed."""

from cluster_tools import cards, rich  # the cluster's library (PYTHONPATH, roles/cluster_bot)
from cluster_tools.slack import escape  # the cluster's library (PYTHONPATH, roles/cluster_bot)

from .blocks import button, field
from .projects import ROLE_NAMES, role_name

ROLES = ("owners", "members", "viewers")
MENU = {
    "manage": "사람 추가, 역할 변경, 제외",
    "purpose": "설명 변경",
    "close": "폴더 닫기",
    "leave": "나가기",
}


def role_of(proj, login):
    return next((r for r in ROLES if login in (proj.get(r) or [])), None)


def _option(text, value):
    return {"text": {"type": "plain_text", "text": text[:75]}, "value": value}


def _people(proj, most=None):
    """Each role's logins, MOST of each at most and how many more."""
    parts = []
    for role in ROLES:
        logins = proj.get(role) or []
        if logins:
            shown = logins if most is None else logins[:most]
            if not shown:
                parts.append(f"{ROLE_NAMES[role]} {len(logins)}명")
                continue
            more = f" 외 {len(logins) - len(shown)}명" if len(shown) < len(logins) else ""
            parts.append(f"{ROLE_NAMES[role]} {escape(', '.join(shown))}{more}")
    return " / ".join(parts)


# Slack's limit on a section's text: "Maximum length for the text in this field is 3000
# characters" (Block Kit reference, section block). A longer one makes views.publish
# fail, and the whole Home tab with it.
SECTION_MAX = 3000


def _clip(text, most):
    """TEXT cut to MOST characters, the cut marked (None: whole; 0: nothing)."""
    if most is None or len(text) <= most:
        return text
    return text[: most - 1].rstrip() + "…" if most > 1 else ""


def _project_section(name, proj, role, root, accessory):
    """One project's section, its purpose and member list cut short, never past
    SECTION_MAX: a long purpose or a large project broke the Home tab."""
    purpose, most_chars, most_people = proj.get("purpose") or "", None, None
    while True:
        text = f"**{escape(name)}** ({ROLE_NAMES[role]})  `{escape(root)}/{escape(name)}`\n{_people(proj, most_people)}"
        shown = _clip(purpose, most_chars)
        if shown:
            text += f"\n_{escape(shown)}_"
        block = rich.section(text, accessory=accessory)
        # What Slack gets: mrkdwn, or the plain text rich.section falls back to.
        if len(block["text"]["text"]) <= SECTION_MAX:
            return block
        # A long purpose gives way first, then the logins, each halved until it fits.
        if len(shown) > 200:
            most_chars = len(shown) // 2
        elif most_people != 0:
            largest = max(len(proj.get(r) or []) for r in ROLES)
            most_people = (largest if most_people is None else most_people) // 2
        elif shown:
            most_chars = len(shown) // 2
        else:
            return block  # the name and the path alone: nothing left to cut


def home(login, projects, root):
    """LOGIN's projects with what they may do there, and how to start or join one."""
    mine = {n: p for n, p in sorted(projects.items()) if role_of(p, login)}
    blocks = [{"type": "divider"}, cards.title("공동작업 폴더")]
    for name, proj in mine.items():
        role = role_of(proj, login)
        ops = ["manage", "purpose", "close", "leave"] if role == "owners" else ["leave"]
        blocks.append(_project_section(name, proj, role, root, {"type": "overflow", "action_id": "project.menu",
                                       "options": [_option(MENU[op], f"{op}:{name}") for op in ops]}))  # fmt: skip
    if not mine:
        blocks.append(rich.context("참여 중인 공동작업 폴더 없음"))
    blocks.append({"type": "actions", "elements": [
        button("새 공동작업 폴더", "project.new", "new", style="primary"),
        button("참여 요청", "project.join", "join"),
    ]})  # fmt: skip
    blocks.append(rich.context("권한: 소유자와 멤버는 읽기와 쓰기, 열람자는 읽기만. 권한 변경: 새 로그인부터 적용. "
        "스토리지 사용량: 파일을 만든 사람 기준."))  # fmt: skip
    return blocks


# Slack's limit on a modal's title (and its submit and close labels): "Must be a
# plain_text text element with a max length of 24 characters" (Block Kit reference, modal
# views). A longer one makes views.open fail, and the click opens nothing.
TITLE_MAX = 24


def _modal(callback, title, blocks, submit="신청", metadata="", short=None):
    """A modal titled TITLE, or SHORT where TITLE is past Slack's limit (a long project
    name)."""
    if len(title) > TITLE_MAX and short is not None:
        title = short
    return {"type": "modal", "callback_id": callback, "private_metadata": metadata,
            "title": {"type": "plain_text", "text": title}, "submit": {"type": "plain_text", "text": submit},
            "close": {"type": "plain_text", "text": "취소"}, "blocks": blocks}  # fmt: skip


def place_names(places):
    """{place: its label} of where a folder lives (people.PROJECT_PLACES; the bot's config
    `projects.places`: each place's root, the scratch space's stale period, and whether
    its collaboration folders are kept from its cleanup): its files count to each
    writer's quota on that filesystem."""
    scratch = f"{places['scratch']}: 빠른 작업 공간"
    if not places.get("scratch_kept", False):  # an older config: cleaned
        scratch += f", {places['scratch_stale_days']}일 미사용 파일 정리"
    return {"home": f"{places['home']}: 장기 보관 데이터", "scratch": scratch}


def new_form(places):
    """A new project: its name and purpose, where it lives (PLACES, place_names), and whom
    to add (the asker owns it)."""
    names = place_names(places)
    people = {"type": "multi_users_select", "placeholder": {"type": "plain_text", "text": "Slack에서 선택"}}
    return _modal("project.new.submit", "새 공동작업 폴더", [
        field("name", "이름 (영문 소문자, 숫자, -)", {"type": "plain_text_input", "max_length": 27}),
        field("purpose", "폴더 설명", {"type": "plain_text_input"}, optional=True),
        field("place", "위치", {"type": "radio_buttons", "initial_option": _option(names["home"], "home"),
                                        "options": [_option(names[p], p) for p in names]}),
        field("owners", "공동 소유자", people, optional=True),
        field("members", "멤버 (읽고 쓰기)", people, optional=True),
        field("viewers", "열람자 (읽기만)", people, optional=True),
        rich.context("신청자가 소유자가 됩니다. 관리자가 승인하면 폴더가 생성됩니다."),
    ])  # fmt: skip


# A select's options, and its option groups' options (Slack's limits); 100 groups.
OPTIONS_MAX = 100


def choices(options):
    """OPTIONS for a static select, every one: as they are up to OPTIONS_MAX, else in
    groups of OPTIONS_MAX named by their first and last values."""
    if len(options) <= OPTIONS_MAX:
        return {"options": options}
    groups = [options[i : i + OPTIONS_MAX] for i in range(0, len(options), OPTIONS_MAX)]
    return {"option_groups": [
        {"label": {"type": "plain_text", "text": f"{g[0]['value']} ~ {g[-1]['value']}"[:75]}, "options": g}
        for g in groups
    ]}  # fmt: skip


def join_form(projects, login):
    """Ask to join a project LOGIN is not in, as a member or a viewer."""
    options = [_option(f"{n} - {p.get('purpose', '')}".rstrip(" -"), n)
               for n, p in sorted(projects.items()) if not role_of(p, login)]  # fmt: skip
    if not options:
        return None
    return _modal("project.join.submit", "공동작업 폴더 참여 요청", [
        field("project", "공동작업 폴더", {"type": "static_select", **choices(options)}),
        field("role", "역할", {"type": "radio_buttons", "initial_option": _option(ROLE_NAMES["members"], "members"),
                               "options": [_option(ROLE_NAMES[r], r) for r in ("members", "viewers")]}),
        rich.context("폴더 소유자 중 한 명이 승인하면 반영됩니다."),
    ])  # fmt: skip


def manage_form(name):
    """An owner adds someone, changes their role, or takes them out."""
    choices = [_option(ROLE_NAMES[r], r) for r in ROLES] + [_option("제외", "remove")]
    return _modal("project.manage.submit", f"{name}: 사람과 역할", [
        field("person", "사람", {"type": "users_select"}),
        field("role", "역할", {"type": "static_select", "options": choices}),
    ], metadata=name, short="사람과 역할")  # fmt: skip


def purpose_form(name, purpose):
    element = {"type": "plain_text_input"}
    if purpose:
        element["initial_value"] = purpose
    return _modal("project.purpose.submit", f"{name}: 설명", [
        field("purpose", "폴더 설명 (비우면 삭제)", element, optional=True),
    ], submit="저장", metadata=name, short="설명")  # fmt: skip


def notice(name, before, after, root):
    """The DM to someone whose role in project NAME changed in the deployed roster."""
    if after is None:
        return f"공동작업 폴더 {name}: 제외 (이전 역할 {role_name(before)}). 새 로그인부터 적용."
    access = "읽기만" if after == "viewers" else "읽고 쓰기"
    change = (
        f"역할 변경 ({role_name(before)}에서 {role_name(after)})" if before else f"추가 ({role_name(after)})"
    )
    return f"공동작업 폴더 {name}: {change}, `{root}/{name}` ({access}). 새 로그인부터 적용."
