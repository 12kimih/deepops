# A cluster's user docs site

How to write its pages (Korean): [docs-site-writing.md](docs-site-writing.md).

Each cluster deepops deploys has a user docs site of its own: a repository holding only
its pages and its data, published with GitHub Pages (or any static host). Everything a
site runs, its generated values, its checks, its exports and its CI, is this repository's
docs site toolkit (`scripts/docs/site/`), used through pre-commit hooks at one pinned rev.
No site keeps a copy of a script.

## What a site holds

| Path | What it is |
|------|------------|
| `zensical.toml` | the site's name (`site_name`: `<Org> 클러스터 사용 가이드` from `cluster_info.title`, its front page's title too; `docs/deepops/multi-cluster.md`), address (`site_url`, the same as the config's `cluster_info.docs_url`) and navigation |
| `docs/` | the pages; its `policy/ai-agents.md` is exported as the agent rules |
| `news/posts/` in `docs/` | the notices, one file each, `YYYY-MM-DD-slug.md`; a site without `docs/news/` keeps none, its policy page the only notice |
| `snippets/` | the parts several pages include (`--8<-- "file.md"`) |
| `data/site.json` | the cluster's public facts, written by `scripts/docs/site_facts.py` from the site config |
| `.pre-commit-config.yaml` | the deepops pin and its hooks |
| `.github/workflows/docs.yml` | written by the toolkit (`scripts/docs/site/workflow.yml`), the same in every site |
| `pyproject.toml`, `uv.lock` | zensical and pre-commit |

## The hooks

```yaml
  - repo: https://github.com/<org>/deepops
    rev: <a commit of deepops main>
    hooks:
      - {id: sensitive-guard, args: [--site-public]}
      - {id: sensitive-guard-message, args: [--site-public]}
      - {id: sensitive-guard-push, args: [--site-public]}
      - {id: sensitive-guard-tree, args: [--site-public]}
      - id: commit-message
      - id: commit-message-push
      - id: docs-site
      - id: docs-site-build
      - id: deepops-hooks-current
```

- The sensitive guard reads the site's pattern files (`git config --add deepops.sensitivePatterns`, one per site)
  with `--site-public`: what the site publishes itself, its rules marked `public:` (its
  name, in its address and channels), passes; hostnames and accounts stay refused.
- `docs-site` (every commit, and CI): writes every generated block from `data/site.json`
  and the CI workflow, then runs every check of `scripts/docs/site/checks.py`; a file it
  wrote fails the run, as a formatter's does, so the commit carries it. With `DOCS_BASE`
  (CI sets it to the change's base) a change of the rules pages or `snippets/` (a page
  removed too) needs a notice, or a `No-Notice: <why>` line in each commit that makes
  it: one commit's line waives only its own change. A site without `docs/news/` keeps no
  notices, so none is asked for.
- `docs-site-build` (manual; CI runs it after `zensical build --strict`): checks every
  link and anchor of the built site, then writes `agents/AGENTS.md`, `llms.txt`,
  `llms-full.txt`, and with Slack channels `notices.json` and `channels.json` ([the guides](#the-slack-channels-guides)) into it.
- `deepops-hooks-current` (manual; CI runs it, on every push and daily): fails while the
  files the pinned hooks run differ from deepops main's; `uv run pre-commit autoupdate
  --bleeding-edge --repo <url>` moves the pin. In CI it is a job of its own: the run is
  marked failed, and the site is published all the same.

The hooks run under the site's own Python (`uv run pre-commit ...`), 3.12 or newer; the
toolkit needs only the standard library and PyYAML, which pre-commit itself installs.

## The data

`data/site.json` is what the cluster's code and config say, the public part only
(`scripts/docs/site_facts.py` `PUBLIC`). Regenerate it from the cluster's config
whenever either changes, and commit it:

```bash
uv run scripts/docs/site_facts.py --config <the cluster's config> --public <site>/data/site.json
```

`scripts/check.sh` checks it is current when `DEEPOPS_DOCS_SITE` names the site's
checkout. Generated blocks (a `BEGIN GENERATED: name` and `END GENERATED: name` comment pair; the names are at the top of
`scripts/docs/site/blocks.py`) carry every value the data holds; the checks refuse a value
typed by hand. How a person is told of a rule follows the config's
`cluster_notify_medium` where the cluster tells people at all (`cluster_person_notices`,
`roles/deploy_defaults` vars: slack with a bot token), as every role reads it
(`services.notify`: a Slack DM, or none: the pages promise no DM, say each measure comes
without a notice, and the policy page is the notice; job notices follow it too).

The data carries only what the cluster runs, and no page names the rest
(`services`: the bot, the shared space's data and collaboration folders, job notices, and
`slack`, whether people use the cluster's Slack at all: where it neither means to tell
them there, `cluster_notify_medium` slack, nor runs the bot for them, `cluster_bot_serves` people,
its channels are the administrators' alone). The bot's requests, Slack's channels and reports, and the policy
of what is off are left out of the data; a generated block that names one is refused, and
so is a page's prose that does (the `features_off` check, `scripts/docs/site/checks.py`
`OFF_WORDS`). The cluster's commands word their help the same way on the cluster and in
the data: `usage storage` names no scratch files without a scratch space
(`cluster_tools.cli` `FEATURES`).

## The Slack channels' guides

What a Slack channel says of itself (its purpose, topic, canvas and bookmarks) is one text for
each kind of channel (`admin`, `status`, `announce`, `help`), the same in every cluster:
`scripts/docs/site/guides/<purpose>.md`. A site holds none of its own (`channel_guides`
refuses a `slack/` directory): three sites' copies of one text had come to differ in every
channel. The build fills in what the site's data says of the cluster and writes
`channels.json`, one entry for each channel the cluster has, which the cluster's bot keeps
the channels like ([cluster-bot.md](../slurm-cluster/cluster-bot.md)); a line about what the
cluster does not have (requests to the bot, notices to people, a channel to ask in) is left
out by `[[if:FACT]]...[[end]]` (`scripts/docs/site/channels.py` lists the facts and the
placeholders). The pages a guide links must be in the site.

A cluster that tells nobody may still have its bot keep the administrators' channels
([cluster-bot.md](../slurm-cluster/cluster-bot.md#two-sides)). Its data then holds
`chat.kept`, the purposes of those channels (`admin`, `status`) and never a name, and
`channels.json` their guides. No page tells
people of them: a page's prose that names Slack or the bot is refused as before, a generated
block of a channel or a report too. `channels.json` is
published with the site, where the bot reads it, and no page links it: a guide holds
nothing that is not public.

## The notices

A notice is Markdown with a front matter (`date`, `slug`, `categories`, and for a
maintenance `pin_until`), a `# title`, dated bullets in noun phrases, `<!-- more -->`, then
the details (`scripts/docs/site/notices.py`). On a cluster with Slack, the cluster bot
reads the published `notices.json` and posts each notice on its date
(`roles/cluster_bot`, `cluster_bot.notices`); the checks render each one with the bot's
own code, so a notice the bot could not show fails where it is written.

## A new site

1. Create the repository (`<cluster>-docs`) with the files above; start from an
   existing site's `pyproject.toml`, `.pre-commit-config.yaml` and `zensical.toml`.
2. Write `data/site.json` from the cluster's config, then `uv run pre-commit run --all-files`
   (the first run writes the blocks and the workflow).
3. Set `cluster_info.docs_url` in the config to the site's address.
