"""A docs site's README.md and README.ko.md, written by the toolkit, the same layout in
every site: what the repository holds, what it is built from, how to preview, write
and publish it. Written from what the site already says of itself, so no README is
typed by hand and none drifts from its siblings or names the private configuration:

  the cluster's names   data/site.json names (cluster_tools.site.names); the repository
                        is <name>-docs, as every cluster's (docs/deepops/multi-cluster.md)
  the docs/ row         the navigation's sections, in order (zensical.toml nav)
  the other rows        snippets/ and slack/ where the site has them

docs_site.py check fails while a README differs, and --fix (the docs-site hook) writes
them, as it writes the workflow. Standard library only.
"""

import urls

FILES = ("README.md", "README.ko.md")
DEEPOPS = "https://github.com/12kimih/deepops"
# Each navigation section's title, as the English README names it; a section with none
# (the front page) is left out of the docs/ row.
SECTIONS_EN = {
    "홈": None,
    "시작하기": "getting started",
    "규정": "rules",
    "가이드": "guides",
    "레퍼런스": "reference",
    "공지": "notices",
    "도움 받기": "help",
}
SECTIONS_KO = {"홈": None, "도움 받기": "도움말"}

EN = """# {repo}

**English** | [한국어](README.ko.md)

The user guide of `{name}`, the {title}. Its pages are in Korean.

## What is here

| Path | Contents |
|---|---|
| `docs/` | The pages: {sections_en} |
{rows_en}| `data/site.json` | The cluster's numbers and limits, made from its configuration |
| `zensical.toml` | The site's menu and settings |

## Repositories

| Repository | Contents | Visibility |
|---|---|---|
| [deepops]({deepops}) | What sets up the cluster, and the tools that check and build this site | Public |
| The cluster's configuration | The settings the numbers here are made from, for administrators | Private |
| {repo} | This repository | Public |

## Preview

In a clone of this repository:

```bash
uv sync
uv run zensical serve
```

## Writing

Every page follows the [writing rules]({deepops}/blob/main/docs/deepops/docs-site-writing.md) all cluster guides share. Install the checks once; they run on every commit:

```bash
uv run pre-commit install
git config --add deepops.sensitivePatterns <sensitive-patterns>  # administrators only
uv run pre-commit run --all-files
```

Never write a number or a limit by hand. Change the setting in the cluster's configuration, then write the facts again from a DeepOps checkout of it:

```bash
uv run scripts/docs/site_facts.py --public <path to {repo}>/data/site.json
```

## Publishing

A push to `main` runs every check and then publishes the site with GitHub Pages. [A cluster's user docs site]({deepops}/blob/main/docs/deepops/docs-site.md) explains how the site is put together.

## Documentation

| Guide | For |
|---|---|
| [{title} user guide]({site_url}) | People who use the cluster |
| [Writing rules]({deepops}/blob/main/docs/deepops/docs-site-writing.md) | People who write its pages |
| [A cluster's user docs site]({deepops}/blob/main/docs/deepops/docs-site.md) | How the site is built and checked |

This README is written by the docs-site hook from the site's own settings.
"""

KO = """# {repo}

[English](README.md) | **한국어**

{title_ko} `{name}`의 사용 가이드입니다. 페이지는 모두 한국어입니다.

## 저장소 내용

| 경로 | 내용 |
|---|---|
| `docs/` | 페이지: {sections_ko} |
{rows_ko}| `data/site.json` | 클러스터의 수치와 한도(클러스터 설정에서 생성) |
| `zensical.toml` | 사이트 메뉴와 설정 |

## 관련 저장소

| 저장소 | 내용 | 공개 범위 |
|---|---|---|
| [deepops]({deepops}) | 클러스터 설정 도구, 이 사이트의 검사와 빌드 도구 | 공개 |
| 클러스터 설정 | 이 사이트의 수치를 만드는 설정. 관리자용 | 비공개 |
| {repo} | 이 저장소 | 공개 |

## 미리 보기

저장소를 클론한 디렉터리에서 실행하세요.

```bash
uv sync
uv run zensical serve
```

## 글쓰기

페이지는 모든 클러스터 사용 가이드에 똑같이 적용하는 [작성 규칙]({deepops}/blob/main/docs/deepops/docs-site-writing.md)에 맞춰 씁니다. 검사 도구는 한 번만 설치해 두면 커밋할 때마다 자동으로 실행됩니다.

```bash
uv run pre-commit install
git config --add deepops.sensitivePatterns <sensitive-patterns>  # 관리자만
uv run pre-commit run --all-files
```

수치와 한도는 페이지에 직접 쓰지 않습니다. 클러스터 설정에서 값을 바꾼 뒤, 그 설정이 있는 DeepOps 체크아웃에서 아래 명령으로 다시 생성하세요.

```bash
uv run scripts/docs/site_facts.py --public <path to {repo}>/data/site.json
```

## 게시

`main`에 푸시하면 모든 검사를 거쳐 GitHub Pages에 게시됩니다. 사이트 구성은 [사용자 문서 사이트]({deepops}/blob/main/docs/deepops/docs-site.md)를 참고하세요.

## 문서

| 가이드 | 대상 |
|---|---|
| [{title_ko} 사용 가이드]({site_url}) | 클러스터 사용자 |
| [작성 규칙]({deepops}/blob/main/docs/deepops/docs-site-writing.md) | 페이지를 쓰는 사람 |
| [사용자 문서 사이트]({deepops}/blob/main/docs/deepops/docs-site.md) | 사이트의 빌드와 검사 방식 |

이 README는 docs-site 훅이 사이트 설정으로 생성합니다.
"""

# The rows a site has only where it holds the directory: (path, English, Korean).
OPTIONAL_ROWS = (
    ("snippets", "Text several pages share", "여러 페이지가 공유하는 문구"),
    ("slack", "The Slack channels' guides the cluster bot posts", "클러스터 봇이 게시하는 Slack 채널 안내"),
)


def sections(root):
    """The navigation's entry titles, in order: its sections and its top pages."""
    return [title for entry in urls.project(root).get("nav") or [] for title in entry]


def texts(root, data):
    """{file: text} of the README pair for the site at ROOT. Refused (ValueError) where
    the site gives no names to write it from."""
    names = data.get("names") or {}
    if not all(names.get(k) for k in ("name", "title", "title_ko")):
        raise ValueError("data/site.json names is empty: cluster_info names the cluster (name, title)")
    root = urls.site_root(root)
    repo = f"{names['name']}-docs"
    titles = sections(root)
    en = [SECTIONS_EN.get(t, t.lower()) for t in titles]
    ko = [SECTIONS_KO.get(t, t) for t in titles]
    have = [row for row in OPTIONAL_ROWS if (root / row[0]).is_dir()]
    values = {
        "repo": repo,
        "deepops": DEEPOPS,
        "name": names["name"],
        "title": names["title"],
        "title_ko": names["title_ko"],
        "sections_en": _series([t for t in en if t], "and"),
        "sections_ko": ", ".join(t for t in ko if t),
        "site_url": urls.project(root).get("site_url") or "",
        "rows_en": "".join(f"| `{path}/` | {text} |\n" for path, text, _ in have),
        "rows_ko": "".join(f"| `{path}/` | {text} |\n" for path, _, text in have),
    }
    return {"README.md": EN.format(**values), "README.ko.md": KO.format(**values)}


def _series(words, conj):
    """WORDS as English lists them: a, b and c."""
    return words[0] if len(words) < 2 else f"{', '.join(words[:-1])} {conj} {words[-1]}"
