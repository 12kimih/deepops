# Cluster bot (Slack)

`roles/cluster_bot` runs the cluster's Slack app: it keeps the cluster's channels, and
where the cluster tells people, serves them slash commands, forms and buttons for the
requests they make themselves ([Two sides](#two-sides)). It is installed on every `slurm-master` the failover group
lists (the first without one) and runs on one at a time, the host running the cluster's
one-host services (`roles/failover_lease`), with its state in the database those hosts
keep together, so the next host takes over where it stopped; each host's key is let in
on the hosts it acts on. No port is opened and no public URL is needed: it calls Slack's Web
API, and people reach it over Socket Mode, an outbound WebSocket.
It runs as its own account (`cluster_bot_user`, from `system_accounts`) under a hardened
systemd unit, and acts on other hosts only over its SSH key, whose one forced command
there runs only the services the host offers (below).

## Two sides

| | What it does | Runs as | Needs |
|---|---|---|---|
| The channels and the hosts | each channel's purpose, topic, canvas and bookmarks; the docs site's notices in the announcement channel, the current ones pinned; the bans passed between the hosts (`cluster_bot_share_bans`) and their list, a pinned message and a canvas; the shared data's cleanup and the temporary disk limits, where the cluster has them | rounds, each a timer of its own ([below](#how-the-bot-acts-on-other-hosts)) | `slack_bot_token`; the rounds that act on hosts act without it too |
| People | the slash command, forms and buttons, the Home tab, the message shortcut, reminders and every answer | `cluster-bot.service`, over Socket Mode | both tokens, `slack_bot_token` and `slack_app_token` |

## Whom it answers

`cluster_bot_serves` (`roles/slack_defaults`):

- `people`: everyone, by DM too. The default where the cluster tells people by Slack
  (`cluster_notify_medium: slack`), and refused where it does not.
- `admins`: the administrators alone (`cluster_bot_admins`: the `admin` role in the roster and
  a `slack` member ID), for a cluster whose people are not in Slack. They ask for whoever a
  request is about (`join`, `leave`, `unban`). The bot sends no DM: the form says what became
  of a request, and the administrators' channel holds it. Anybody else is told that the
  commands are the administrators'.
- `nobody`: the default where the cluster tells nobody. The service, the app-level token and
  the GitHub App's key are not on the host (a deploy that turns it to this takes them away),
  no message names the slash command, and the channels are kept all the same, from the same
  state. An administrator lifts a ban there with `sudo cluster-bot unban <address>`, on every
  host at once, as an approved request does.

With `cluster_notify_medium: none` no tool of the cluster can send a DM. There is one
client for Slack (`cluster_tools.slack.Slack`); it tells nobody unless its maker says the
cluster does, and one that tells nobody refuses, before Slack is asked, every method it
does not know to reach no person: a DM, a form, a file, a reminder, an invitation, and any
method Slack adds later. It posts and edits in channels alone, and mentions no person, no
group and not everyone (@here, @channel), so an announcement there carries no
`slack_announce_mention`. One mention passes: the administrators' group
(`slack_admin_group_id`) in their own channel, which calls them to what they must act on. The
bot's own forms, Home tab and answers go through the same client: on such a cluster it may
answer an administrator where they asked (`cluster_bot_serves` admins) and nothing else. The app
cannot reach a person either: its token has no
`im:write` ([Turning it on](#turning-it-on)). A deploy refuses a channel setting that holds
a person's ID. `tests/slack/test_tells_no_one.py` names every maker of a client, fails on
a new one, and drives each on such a cluster with the network recorded.

## What people ask for

Every request is a subcommand of ONE slash command, `cluster_bot_command` (by default
the cluster's name, `/<cluster>`; alone, it is the help):

<!-- BEGIN GENERATED: bot-subcommands -->
- `/<cluster> join`: ask for a cluster account
- `/<cluster> leave`: give back your cluster account, or have it removed with its files
- `/<cluster> unban`: ask to lift a ban after failed logins
- `/<cluster> project`: start a collaboration folder
- `/<cluster> data`: ask for public data stored once for everyone
- `/<cluster> quota`: ask for a temporary larger disk limit, or give it back
- `/<cluster> usage`: where you stand against every rule, as the usage command shows it
- `/<cluster> help`: this list
<!-- END GENERATED: bot-subcommands -->

Slack's slash commands are not namespaced (the app installed last wins a name) and
`/leave` is Slack's own, so the bot claims one name; a second cluster in the same
workspace answers to its own. The subcommands are one table (`cluster_bot/commands.py`,
`SUBCOMMANDS`) that the dispatcher, the help, the Home tab, the Slack app manifest and
the list above all come from (`scripts/docs/generate.py`); a test requires a handler for
each, and no command name Slack uses itself. Which of them a cluster has is one rule over the
bot's config (`cluster_bot.commands` `features`): the bot, its help, the hint Slack shows
beside the command and the user docs all go by it. App commands do not run inside message
threads: use them in a channel or the bot's DM.

Features: account requests, unban requests, collaboration folders and shared data
requests (below), reminders before a person's last day, the pinned ban list, the docs
site's notices posted on their date and each channel's guide.

Account requests (`/<cluster> join`, `/<cluster> leave`), where the site takes them
(`cluster_account_requests`, `roles/deploy_defaults`): a newcomer gives a login, a name, an
SSH public key and, where the site has them, the kind of member they are and their team (the
accounting file's accounts without children, but `cluster_bot_join_exclude`). Someone who
leaves gives their last day, or asks for the account and all its files to go now; an
administrator may ask for anyone. Each request is checked against the roster as deployed and
waits for the button of an administrator, who is not the person it is about. Approved, it
waits in the bot's queue (`cluster_bot.account_queue`) until an administrator runs
`scripts/deepops/people.py requests --apply` on the provisioning machine, which judges it
again and applies it ([accounts.md](../deepops/accounts.md#requests-approved-in-slack)). The
bot holds no credential of the config or of a host for it. What became of a request is told
in the thread of its approval. A button there stops it: before it is applied, and before a
removed account's files go, `hold_days` after the account was locked.

Every DM the bot sends goes through `cluster_tools.slack` (the cluster's tools library,
which the bot imports): the notices (the decision on a request, a request held for a
project's owner, reminders, the account notice, a project's change, the shared data's
cleanup) are logged for the administrators in `slack_dm_log_channel`, one daily thread,
"Notices to people", as the tools' DMs are; the answer to what a person just did (a join reply, "recorded")
is not. Each reply holds the DM as the person got it, under a line naming its kind, the
login and a link; the day's message, its count and whom it was about are read from Slack, so the bot and
the usage reports share them. Every sender counts its DMs as sent, failed or
log_failed in its textfile in `node_exporter_unprivileged_dir`
(`slack_dm_messages_total`), which `SlackDmFailing` and `SlackDmLogFailing` read; the
usage report also stamps its hourly run (`SlackDmSenderStale`). On a cluster that tells
no one (`cluster_notify_medium` none) the tools write the same notices in that thread
alone, marked `not sent` and counted as `recorded` (docs/slurm-cluster/slurm-monitor.md). A DM counts as delivered
only once Slack answered it with the message: one for a person not linked to Slack
reaches no one and is counted by login (`slack_dm_unlinked_total`, `SlackDmUnlinked`). A
cancel (I/O, idle GPUs) comes in the run its condition holds, with no notice before it,
and is told after (`cluster_tools.ladder`). A cleanup (the scratch or shared data)
waits for delivery: its lead time counts from the notice that
reached the person (`cluster_tools.notices`, `attempt` with `delivered`), one nobody got
is tried again each run and removes nothing, and the administrators see what is kept
for it (`ScratchSpaceCleanupKeptUntold`, the data removal log). The one switch of both
cleanups is `cluster_removal_requires_notice` (roles/deploy_defaults, true): a cluster
that tells nobody refuses it with a cleanup on `enforce`, and false, for a site that
tells its people another way, waits on no notice.

Every channel post goes through `cluster_tools.slack` too, and a top-level one says what
it is (`CLASSES`: a message kept up to date, a day log's message, a scheduled report, an
administrators' action, the answer to a request) or is refused; a reply is bounded by its
parent. A person is told only by DM: no channel post mentions one (the help channel's
lines on a request name the person as text), and only an administrators' action (a held
request, missing scopes, a shared entry that could not be removed, and the usage
report's weekly idlers) mentions their group, each posted
once per its key within its repeat, read from the channel. Each post counts in `slack_posts_total` by channel role, class and place.
Past 20 top-level posts of the bot in one channel within the hour (`POST_BUDGET`, read
from Slack, every sender together), the rest of the hour go in the thread of one message
saying so, and `SlackChannelPostsHigh` names the channel; what the administrators need
not act on (deletes, removed shared entries, the notices to people) goes in day logs, one
message a day each, mentioning no one: the notices' log, the delete log, the data removal log
and the data removal preview (`cluster_tools.cards.DAY_LOGS`), each titled by its name
and day, how many entries the first line below (a title is a name; the
administrators' messages carry no count in a title either, as "Banned addresses" and
"New bans" with the number below).

What a newcomer needs before the first login (`cluster_bot_connect`: the SSH host and
port and the guide from `cluster_info`, Grafana's `grafana_root_url`) is in the `/<cluster> join` reply,
with how an account comes about, and in a DM the bot sends once the person's account
exists on its host (checked every `REMIND_EVERY` seconds, `cluster_bot/app.py`; the first run only records the accounts there are,
in `accounts-welcomed.json`). Slack only: these facts never go to the public docs.

Before a person's last day (`ends` in the roster) the bot DMs them
`cluster_bot_leave_remind_days` before (14, 7 and 1 days by default, the same
`cluster_bot_remind_days`): new jobs stop after that day, login stops
`people_leave_grace_days` (14 days) later, so files are to be moved before then. The dates come from
the roster as deployed (`people_leaving` in `plugins/filter/people.py`, the same
derivation the accounts apply), so a changed `ends` reaches the bot with the next `--tags
people` run and its countdown starts over. A stage the deadline was already inside when
the bot first saw it is skipped (an allocation made for ten days gets no 14-day reminder;
a bot started late does not catch up), except the last, which is always sent. Once
their new jobs are held (the day after `ends`) and once their login stops, the bot DMs
them that it was done, once each; a bot that finds one more than a day
late tells nothing of it.

Collaboration folders (`/<cluster> project` and the Home tab): start a project, ask to join one,
and, as its owner, add people with a role (owner, member, viewer), change roles, take
people out, change its purpose or ask to close it. Each is a pull request on the roster's
`projects`; joining waits for one of the project's owners (a DM with buttons), starting
and closing for an administrator, the rest opens at once. After a deploy everyone whose
role changed is told. See [shared-space.md](shared-space.md#in-slack-the-cluster-bot).

Temporary larger disk limits (`/<cluster> quota`): a request with its reason, given by
rule alone (docs/deepops/disk-quota.md, "Temporary increases people ask for"); the same
subcommand gives one back. The reasons are public: the bot keeps one list of who has one
and who waits in the status channel, each change a line in its thread, and tells each
person by DM when theirs starts, when its end is set and when it has ended.

Shared data requests (`/<cluster> data`): public data stored once for everyone under
`/home/shared/<kind>/<name>`, approved by an administrator, downloaded by the home
server's `shared-data` service as the shared account; the bot tells the requester when
it is there, and runs its cleanup notices (shared-space.md#shared-data).

Unban requests (`/<cluster> unban`): someone whose address fail2ban banned (bans are for
good, `roles/fail2ban`) gives the address and what happened. The bot checks the address
is banned now on a host where fail2ban runs, an administrator approves, and the ban is
lifted on every such host (`fail2ban-client unban`, which also drops it from fail2ban's
database, in every jail: the sshd jail and, with `fail2ban_web`, the web
gateway's login). The form refuses what is not an IP address before anything is asked.

Every five minutes the bot's ban round reads each such host's list and, with
`cluster_bot_share_bans` (the default), bans on every host what any of them bans (below).
Turn it off where people log in to several hosts: each bans by its own count, and someone
their own mistakes banned on one still gets in by another. The administrators see the bans in
their channel without asking, in two places the round keeps:

- One pinned message, "Banned addresses": how many addresses are banned, how many of them
  the hosts banned by themselves and how many the site declares (`fail2ban_blocklist_file`,
  "Initial list"), and the five newest automatic bans. The bans made and the bans lifted
  since the last look are appended to its thread as records, never edited, mentioning no one:
  a ban needs no one to act, and a person locked out asks with `/<cluster> unban`.
- A canvas of the same name, a tab of the channel: every banned address with since when, where
  and why, first what the hosts banned, then the initial list. A message is too small for
  them: Slack takes a table of 100 rows and 10,000 characters in one, a canvas any number of
  tables of 300 cells, each under a heading of the days it covers. It is written only when
  the bans change, and once a day.

Both are newest first, unlike the cluster's other lists, which ascend: a list of what
happened is opened for what happened last. An address both a host and the site ban counts
once, as the site's. A declared ban has the day and the place its line in the list gives it
(`cluster-bans list`: fail2ban itself keeps neither). How to lift a ban is in the channel's
guide alone.

A round that could not post the message or a record records nothing, so the next tells the
same changes. Its first look only learns the bans made before it. A host it cannot read keeps
its bans on the list as last seen, with a line saying when that was. Why, and what to do, is
an alert's to say: `ClusterBotHostRefused` names each host that answers and keeps the bot out
or fails its request (`HostDown` one that does not answer), so nobody has to find it in the
list. `ClusterBotRoundStale` says it when the list itself (its round `ban-list`) was not kept
for 3 hours, the bans being passed on all the same.

Alertmanager's notices (`slack_alert_channel`) are kept whole, but not by the bot: the
first notice of each alert group, which Alertmanager edits away, is copied into its thread
by `alert-notices.service` beside Alertmanager (`roles/alertmanager`,
[slurm-monitor.md](slurm-monitor.md#alertmanager)), so a cluster without the bot keeps
it too. The bot's tidy reads the same threads (below).

Every message the bot keeps up to date (the ban list, the notices' log's day message) carries
Slack's message metadata and is found in the channel's history, not only through the ts
in its state file (`cluster_tools.slack.keep`): a lost or older state never posts a
second copy, and copies already there are deleted with their replies, the recorded one
(else the newest) kept. The channel guides' bookmarks are found the same way, by the
app that added them, and the docs notices by their own metadata (below), the newest
pinned and any other pin of the bot's taken off. No Slack
token is ever on those hosts: the bot reads them over the `bans` service. Invite the bot
to the admin channel so it can pin the list.

The user docs' notices: when `cluster_info.docs_url` is set and there is an announcement
channel, the bot reads `<docs_url>/notices.json` every 15 minutes (its `docs-notices` round)
and posts
each notice in `slack_channels.announce` once, on its date. A notice comes as Markdown
(its title, lead, link and small print) and the bot renders it with
`cluster_tools.rich`, the one renderer of every Slack text; the docs keep no converter
of their own, and the docs site toolkit's `docs-site` hook checks each commit's notices
with `cluster_bot.notices.check` (`scripts/docs/site/checks.py`), so a notice the bot
could not show fails where it is written. A notice still published as Slack blocks is posted as it is. Every post
carries `slack_announce_mention` (default @here) at the start of its closing line, the
docs' "where to ask" sentence, read as part of it (`cluster_tools.slack.mentioning_closing`), so a notice reaches the channel's members;
the bot's earlier posts take it there by an edit, which notifies no one again and
records no earlier version, nothing said having changed (`slack.said` drops a mention
wherever it stands). The docs repository holds no Slack
credential; the announcement goes through this app.

The bot keeps the announcement channel like `notices.json` (`cluster_bot.notices`):
each notice due has one post, showing it as today's code renders it. A notice reworded
on the site, or rendered differently by a newer `rich`, edits its post in place, once,
what it said before appended to its thread first (`cluster_tools.slack.revise`): the post
shows the latest, its thread every earlier version. A notice the site dropped has its
post deleted, with the bot's own replies under it (a person's reply stays, under Slack's
"deleted" mark), and so does a second post of one notice; each is logged whole first in
the delete log below. The newest post is the one pinned. Each post carries Slack
message metadata (`event_type` `cluster_notice`, the notice's id), so the bot finds its
posts exactly. A notice is known by its page's path in the site (`news/YYYY/MM/DD/slug/`,
`cluster_bot.notices.key`), not by the address the site is published at: when the site
moves (a renamed repository, a new `docs_url`), each post is edited to the new links,
never deleted and posted again, and a record kept under full addresses is read under the
paths. Its first look posts nothing: every notice already due counts as
announced, so a new deploy never repeats one. A notice dated later still goes out on its
date, and one whose post someone deleted is not posted again. An export with no notice
changes nothing. A post of another app or a person is never touched.

A post from before the metadata (an older bot's, or this app's webhook's) is found by
its button to the notice's page, or by its title. The bot's rounds leave those as they
are; you change them with one run, after reading what it would do:

    sudo cluster-bot notices --dry-run
    sudo cluster-bot notices

`cluster-bot` (`/usr/local/sbin`, the administrators' command) runs the bot's code as the
bot's user with the interpreter, path and config of its unit; the role renders both from
the same vars. The dry run prints each `update`, `delete` (with the replies it takes), `post`, `pin`,
`missing` and `foreign` (another app's post, left) and changes nothing, the record
neither. The second command does it; from then on those posts carry
metadata. A post the app may not change (`cant_update_message`) is said and left.

Messages no round of today's code manages (an alert the app's old incoming webhook
posted and never edited when it resolved, a ban notice of the old format whose list was
cut, a notice of a retired integration) and what the owner ordered cleared stay until
you tidy the channels (`cluster_bot.tidy`), after reading what it would do:

    sudo cluster-bot tidy --dry-run
    sudo cluster-bot tidy

The dry run surveys each channel `slack_channels` names first: its messages grouped by
who posted them (`bot_id`, `app_id`, user, name, subtype), how many, from when to when,
and whose they are, an integration you name in `cluster_bot_known_integrations` (bot_id
to what it is) by that name. Then it lists what becomes of each message a rule matches
(`RULES` in `cluster_bot.tidy`: the channel's role, what the message is, how it is
recognized, and where what it said survives), decided before anything is tried and the
same in both runs. A message the bot keeps (a key: each day's GPU and disk report, a day
log, the ban list) is never a rule's: each dated report is a message of its own, kept,
and only the pin moves to today's. What the administrators approved clearing is a table of its own
(`CLEARANCES`: the channel, what, how it is recognized, the last day it covers and the
approval's date): nothing dated after that day goes, whatever it looks like. A clearance
that has run on every cluster is taken out of the table again. In the alert channel's
threads, a copy that only repeated the notice before it goes as well (`REPEATED`, `cluster_tools.alert_notices.repeats`); a change and the
first notice's record stay. Slack's
`chat.delete` acts on the token's bot's own messages alone, so only the bot's go, its
replies after them; someone else's reply stays. An integration's message (the app's old
incoming webhook, another app) is counted per channel as "by hand", by poster, for an
admin to delete in the Slack client (`--by-hand` lists each with its link); tidy never
tries it. The bot's deletes are logged whole in the delete log first, 25 to an entry,
then made at Slack's rate for `chat.delete`. A person's
message is left. A notice an integration posted is recorded as announced in the notices
round's record (the real run only), so the round never posts or pins it again once it is
deleted by hand.

A bot message deleted by mistake (by the shortcut, a tidy or a notices round) is posted
back from the delete log (`cluster_bot.restore`): each copy there carries where its
message was, what it replied to and its metadata, so the message comes back whole, by
the bot, in its channel, a kept one with its key and its replies under it, at the end
of the channel (Slack posts at no earlier time):

    sudo cluster-bot restore --day 2026-01-31 --dry-run
    sudo cluster-bot restore --day 2026-01-31 [--ts <the ts it had> ...]

`--day` names the delete log's day (repeatable); `--ts` the messages by the ts they had,
every one of the day's when none. Refused and said: a copy logged before copies carried
their origin, a copy that is not whole (a mention the copy turned into
text), a kept message whose feature keeps its key again, a reply whose message is
neither restored nor there. Each restore is logged in the delete log with the ts it had
and has now, and a message is never restored twice. A day's disk report deleted before
then is drawn again from Prometheus instead (`slurm-usage-report --disk --day`,
[slurm-monitor.md](slurm-monitor.md)).

A message keeps the look and the words of the code that posted it. Where a change of either is
to reach the earlier messages too, it comes with a rule in `RULES` of `cluster_bot.restyle`,
and after the deploy:

    sudo cluster-bot restyle --dry-run
    sudo cluster-bot restyle

It reads every message in the channels `slack_channels` names and every reply in every
thread, a deleted message's thread too, and edits each of the bot's that a rule changes in
place: its messages, the pages of what it keeps up to date, and its records. A look is no
record: a rule changes how a message reads, never its facts. Each channel's line says how many
of each kind it read and changed, and how many messages in an earlier look another app or an
incoming webhook posted: those are not the bot's to edit (`cluster-bot tidy --by-hand` lists
them, for an admin to delete). A second run changes nothing. The rule is taken out again once
it has run on every cluster, so without a change under way the command has nothing to do.
`--show TS` prints a message and its replies as Slack holds them.

Slack lets a member delete only their own messages, and an app's only a workspace owner
or admin. So the bot has a message shortcut, "봇 메시지 삭제" (a message's "..." menu,
`cluster_bot.remove`): an administrator (the roster's, role `admin` with a Slack member,
the same people who decide requests; the Slack user group only gets their mentions)
deletes one of the bot's own messages with it, with the bot's
replies under it, and the delete is logged in `slack_channels.admin` like the DMs: one
message a day, each delete in its thread with who (as text, no mention), where, and
every message it deleted (the bot's replies under it too) as it was, logged before the
delete (`cluster_bot.remove.delete_logged`, the one way the bot deletes a message; the
notices round and `cluster-bot tidy` log theirs there too, so no delete goes unlogged).
It refuses what
Slack would not let the bot delete (an integration's or a person's message, naming who
posted it) and what a feature keeps up to date (the ban list, the notices' log's day message),
which would come back. A notice post may go: the notices round keeps it as announced.
The shortcut is in the app manifest the deploy writes; import it once (and reinstall the
app) for the shortcut.

The channels' guides: each channel `slack_channels` names gets its purpose, topic, a
canvas (the channel's README tab) and bookmarks from `<docs_url>/channels.json`, keyed by
the channel's purpose (the keys of `slack_channels`), read every 15 minutes (its
`channel-guides` round). The text is one for each kind of channel in every cluster
(`scripts/docs/site/guides`, [docs-site.md](../deepops/docs-site.md#the-slack-channels-guides)):
the docs site's build fills in what the cluster has. The purpose and topic are set only when they
differ. The canvas is created once and replaced in full when its text changes and once a day,
so a hand edit lasts a day at most; it is kept read-only for the channel's members (a refusal
is logged in the bot's journal). Its tab carries the guide's title: Slack names a tab when its
canvas is made, so a canvas whose tab says something else, an earlier title or Slack's own
word for a canvas, is made again, once. Only the bookmarks the bot added are kept in step; one a
person added stays, and so does a canvas or a pin. Invite the bot to every channel it guides:
setting a topic needs a
member, and a private channel's canvas too. The public site holds no service address: a
guide writes `[[url:dashboard]]`, and the bot fills it from
`cluster_bot_connect` (`dashboard_url`: `grafana_root_url`, the same address
the GPU usage report links). A line or bookmark whose address the bot has not is left out.

A channel may let only its managers change its tabs (the channel's details in Slack,
Settings, "Choose who can add, remove, and reorder tabs"; everyone by default). A canvas is
a tab, so Slack then refuses the bot a new one (`restricted_action`), a guide or the ban
list's: the round keeps the rest, says in its journal what a manager has to change, and
counts as failed until the canvas is there. A canvas made before stays and is kept up to
date; only a new title cannot reach its tab.

### How the bot acts on other hosts

What the bot does by itself, on other hosts and in the channels, is not the Socket Mode bot's
(`cluster-bot.service`) but a round's, each a oneshot on a timer of its own
(`cluster_bot.rounds`, as the bot's user, with its config and key):

| Unit | Every | What it does |
|---|---|---|
| `cluster-bot-bans` | 5 min | bans on every banning host what any of them bans (`cluster_bot_share_bans`), then keeps the ban list |
| `cluster-bot-shared-data` | 10 min | tells whose download ended; the shared data's cleanup notices and removals |
| `cluster-bot-quota-increases` | 5 min | tells who the temporary disk limits' rule started, told an end or ended; keeps their list in the status channel |
| `cluster-bot-docs-notices` | 15 min | keeps the announcement channel like the docs site's `notices.json` |
| `cluster-bot-channel-guides` | 15 min | keeps each channel's purpose, topic, canvas and bookmarks like its `channels.json` |

A round acts whether or not Slack answers: a token Slack refuses, Slack unreachable or
the Slack libraries missing stop the Socket Mode bot alone, and a round needs neither
Socket Mode nor the token checked first. Its notices (the requester's DM, the
administrators' channel) are best effort: one not delivered is logged and counted
(`slack_dm_messages_total{result="failed"}`), and what was due is done (a removal follows
the notice tried). What a ban round passed to each host is recorded before its list is
posted, so nothing the list does can lose it. A round that acts on hosts has its timer on
while a host offers the service it uses, with the bot's tokens or without; one that keeps
channels, while there is a bot token and a docs site (`cluster_info.docs_url`).

Each round records its last success
(`cluster_bot_round_last_success_timestamp_seconds{round}` in
`node_exporter_unprivileged_dir`/`cluster-bot-rounds.prom`) only when it did all it had
to: each removal due done, and the bans passed between the hosts that could be read (one
that could not has an alert of its own, `HostDown` or `ClusterBotHostRefused`, from
`cluster_bot_host_refused{round, target, reason}` in the same file; with none read the round
fails). The ban list has a success of its own there, `ban-list`. The two that read the docs site leave a
failure to the age of that success, their unit never failed: the way to a site on the
internet fails for a moment now and then. The Socket Mode bot's own
rounds (reminders, account and project notices, the join form's teams) record theirs
there after each that raised nothing. `ClusterBotRoundStale` fires when one has not
succeeded for 3 hours; `journalctl -u cluster-bot-<round>` (or `-u cluster-bot`) says why.
A deploy drops the figure of a round that runs there no more.

A role that lets the bot do something on its hosts offers a service through
`roles/cluster_bot_access`: a file `/etc/cluster-bot-access/<service>.json` naming the
command, which runs as root with the rest of the request and takes only what the bot may
ask. The bot's key is authorized there for one forced command,
`sudo -n /usr/local/sbin/cluster-bot-serve /etc/cluster-bot-access`, the only command its
sudo rule allows, and only from the bot host's cluster address. The dispatcher
(`cluster_tools.bot_serve`) runs a service only from a file of root's that nobody else may
write, never through a shell. A compute node, which lets in only people with a job there,
lists the bot's account in `/etc/localusers` (`roles/slurm`, `cluster_bot_access_logins`).

| Service | Offered by | Command | Requests |
|---|---|---|---|
| `bans` | `roles/fail2ban` (while there is a bot) | `cluster-bans serve` | list, unban IP, ban IP... |
| `shared-data` | `roles/shared_space` (while there is a bot) | `cluster-shared-data <config> serve` | the shared data requests' downloads and cleanup |
| `quota-increase` | `roles/disk_quota` (on `cluster_quota_increase.host`, while there is a bot) | `disk-quota <config> serve` | the temporary larger disk limits: the list, a request, giving one back |
| `scratch-cleanup` | `roles/scratch_space` (while the usage report runs on another host) | `scratch-space-purge <config> serve` | `removed`: the record of the cleanup's last run, for the DM after it |
| `io-logins` | `roles/host_evidence` on the login hosts (while the usage report runs on another host and the I/O rule judges a mount) | `io-logins <config> serve` | `end <uid> <mount> <measure> <fraction> <load> <mode>`: measures a person's login processes there and ends the largest (docs/slurm-cluster/io-fairness.md) |

The same way in serves the cluster's other programs that use a service there
(`cluster_bot_access_clients` in `roles/slack_defaults/vars`): each makes its own key on
its hosts, and a host that offers one of its services authorizes that key beside the
bot's, forced to `sudo -n /usr/local/sbin/cluster-bot-serve /etc/cluster-bot-access
<service>...`, from that host's cluster address. The dispatcher, given services, refuses
any request for another (and `offers` names only those); the sudo rule allows exactly
these forced commands. The one client today is the usage report (`usage-report`,
`roles/slurm_usage_report`): its key `/var/lib/slurm-usage-report/ssh/id_ed25519` on its
host, made by its role with the host keys of the hosts it asks pinned beside it
(`known_hosts`), reads the scratch cleanup's record of each run with `scratch-cleanup
removed` (docs/slurm-cluster/scratch.md, When it goes) and has the login hosts end what the
I/O rule's cancel takes there with `io-logins end`. The role that makes a key, the bot's or
the report's, has every host the key is for that offers something by then let it in, whether
that host is in the run or not, and then asks each as that key's holder: a run fails there,
with the host's name, rather than the first request days later. A host that offers its first
service afterwards reads the key itself.

The shared pieces (dispatcher, sudo rule, authorized key) are items of every role that
offers a service, so `roles/component_record` removes them with the last of those roles.
`playbooks/generic/cluster-bot.yml` authorizes the bot's key on the hosts that already
offer a service right after making it, so a first deploy needs no second run.

A role offers its service only while there is a bot, so a host deployed before the bot
was switched on offers nothing yet. The playbook ends by proving each service the bot
uses (`_cluster_bot_services` in `roles/cluster_bot/vars`: the service, its hosts, the
playbook that offers it) as the bot itself: each host is asked over the bot's key which
services it offers (the dispatcher's one request of its own, `offers`, runs nothing). A
host that keeps the key out or lacks the service fails the run with the playbook to run
there, for example
`bans on gpu[1-2] (...): run playbooks/generic/fail2ban.yml -l gpu1,gpu2`, which offers
the service and authorizes the key.

The bot's ssh reads no ssh_config (`-F none`): only its own key, public-key
authentication and the host keys the deploy pinned. A site's client settings (host-based
authentication, shared connections) are for people and Ansible. A host that refuses it is
named by its alert, with the reason in a few words and what an administrator does about it.

### The GitHub App for project requests

1. On GitHub, under the organization's settings, create a GitHub App: no webhook;
   repository permissions Contents (read and write) and Pull requests (read and write),
   nothing else.
2. Install it on the site configuration repository only. Note the App ID and the
   installation ID (the number at the end of the installation's settings URL).
3. Generate a private key (PEM) and vault it in the site config as
   `cluster_bot_github_app_key`; set `cluster_bot_github_repo` (owner/name),
   `cluster_bot_github_app_id` and `cluster_bot_github_installation_id`.
4. Protect the base branch (`cluster_bot_github_base`) so a pull request needs a review:
   the App can open pull requests, never merge them.

The bot signs the App's token with the system's `openssl`; tokens last an hour.

The Home tab (the bot's profile in Slack) shows each person a button for each service
`cluster_bot_connect` gives an address (Grafana, the user docs), then one
part per header: where they stand against each rule (the rows `usage` prints, each led
by its state's mark), whether job notices reach them (with a switch), the commands they
have (the bot's and the login nodes', one list each), how to ask for help and their
collaboration folders. Every text goes through `cluster_tools.rich`; the commands are
never small print (a context block holds only a note).

Job notices (`roles/job_notice`, switch `slurm_enable_job_notices`, on by default):
Slurm's MailProg on the controllers is `job-notice`, which sends a job's notice as a
Slack DM instead of mail. Turning it on does not notify every job: only a job that asks
gets one, as Slurm defines it. What to tell users:

```bash
#SBATCH --mail-type=END,FAIL          # in a job script: a DM when this job ends or fails
sbatch --mail-type=END,FAIL job.sh    # the same on the command line
export SBATCH_MAIL_TYPE=END,FAIL      # in ~/.bashrc: every job they submit asks
```

Other types are Slurm's (`BEGIN`, `TIME_LIMIT_80`, `ALL`, ...; sbatch(1)); the notice goes to
the job's own user only: `--mail-user` may name anyone, so it is never a recipient. A person's notices within ten minutes of the first become one
message updated in place, so an array of jobs is one DM. A job the cluster cancelled
under one of its rules (a job leaving its GPUs idle too long) gets no notice here: the rule's own DM told
its owner. The canceller marks the job in its AdminComment before `scancel`
(`vocab.RULE_CANCEL_MARK`; only a Slurm administrator may set it, so a user can neither
forge nor wipe it), and `job-notice`, run as SlurmUser, reads it from slurmctld for a
cancelled job only; a read that fails sends the notice. The Home tab's switch writes
`cluster_bot_prefs_file`, which `job-notice` reads, so it needs the bot on the
controller (the first `slurm-master`, its default host). Without `slack_bot_token`
nothing is sent and jobs are unaffected. A site's own slurm.conf template must say
`MailProg={{ job_notice_command }}`; the deploy stops on any other while job notices are
on, since Slurm would send them as local mail instead.

## Turning it on

The cluster has ONE Slack app, whose bot token (`slack_bot_token`) the usage reports (with the disk,
I/O and scratch cleanup notices), the job notices, Alertmanager (`alertmanager_slack_bot`) and
this bot all use. Each deploy writes its manifest,
`/etc/cluster-bot/slack-app-manifest.json`, by what the app is for
(`cluster_bot.commands` `SHAPES`), each shape with the scopes of the ones before it:

| Shape | The app of a cluster that | Scopes it adds |
|---|---|---|
| `posts` | runs no cluster bot: alerts and status reports | `chat:write` (post, edit, delete its own), `pins:write` (the open alerts, the newest daily, weekly and monthly report), `channels:history`, `groups:history` (its own messages and threads again), `channels:read`, `groups:read` (a channel's ID by its name, its topic and canvas), `users:read` (`bots.info`: which messages are its own) |
| `channels` | runs this bot and tells nobody (`cluster_bot_serves: nobody`, `cluster_notify_medium: none`) | `channels:write.topic`, `groups:write.topic` (purpose and topic), `canvases:write`, `bookmarks:read`, `bookmarks:write` |
| `admins` | runs this bot for its administrators alone (`cluster_bot_serves: admins`) | `commands`, and the command, the shortcut, interactivity and Socket Mode; no Home tab, no event, no DM |
| `dms` | runs this bot and tells people by DM, without people's side | `im:write` (open a DM), `users:read.email` (a member by email) |
| `people` | runs all of it: `admins` and `dms`, and | `chat:write.public`, `usergroups:read`, and the command, the shortcut, the Home tab, events, interactivity and Socket Mode |

The `groups:` scopes are the same for a private channel. `posts`, `channels` and `dms` have nothing that
listens: no command, event, form or Socket Mode, so no app-level token, and no Messages tab a
person could write to unanswered. They have no `usergroups:read` either, so name the
administrators' group by its ID (`slack_admin_group_id`): a mention needs no scope, only the
lookup of an ID by the handle does. A manifest of `people` has the slash command, the
app's and bot user's name (`cluster_bot_app_name`, `<cluster_info.name>-bot`; importing the manifest
into an existing app renames it and keeps its tokens and webhook), interactivity, Socket Mode and every bot scope the cluster's Slack features
need (`cluster_bot.commands.SCOPES`, each with why; a test fails when the code calls a
Slack method whose scope is missing). The same file without a deploy, a shape's name in
place of the command for the others:

```bash
cd roles/cluster_bot/files
export PYTHONPATH=../../cluster_tools_lib/files
python3 -m cluster_bot.commands manifest /<cluster> <cluster>-bot [EXTRA SCOPE ...]
python3 -m cluster_bot.commands manifest channels <cluster>-bot
```

The hint of the first names only what every cluster has; with the bot's config on standard
input (`< /etc/cluster-bot/config.json`), as the deploy gives it, what this one has.

(`cluster_bot_extra_scopes`: scopes the app keeps for other tools, incoming-webhook when
Alertmanager posts through the app's webhook).

The manifest changes the app only when it is imported, so the bot checks what Slack
granted: `cluster-bot-scopes.service` (`cluster_bot.scopes`, as root, daily, after each
boot and at the end of every deploy of the bot) reads the token's scopes and compares
them with those its shape needs. Each one missing is a series (`cluster_bot_scope_missing{scope}`, the
ClusterBotScopeMissing alert), and the administrators' channel is told once when the
missing set changes, with what to import; ClusterBotScopesUnchecked fires when Slack has
not answered for two days (the check failing or not running).

The app's command, forms and events no token shows, so the bot counts what Slack sends
it that it does not answer as asked (`cluster_bot.unanswered`,
`cluster_bot_requests_unanswered_total{kind, name, problem}`, the
ClusterBotRequestUnanswered alert): its slash command under a name other than
`cluster_bot_command` (`renamed`: answered all the same, since Socket Mode brings only
this app's commands, but the app keeps its old name until the manifest is imported), a
request no handler takes (`unhandled`: the same import, or a form or button of a message
from before a deploy) and a handler that raised (`failed`, its traceback in
`journalctl -u cluster-bot`). After a change of `cluster_info.name` (and so of the
command), import the manifest before people are told the new name.

### Keeping the apps as their manifests

A manifest pasted by hand is forgotten sooner or later, and nothing fails until someone
uses what it would have changed. With a manager app (Slack's
[Add to Slack](https://docs.slack.dev/app-management/add-to-slack/)), the cluster keeps
the apps as their manifests itself (`roles/slack_apps`, `cluster_tools.slack_apps`): it
reads each app's configuration (`apps.manifest.export`), and where it differs from the
manifest, replaces it (`apps.manifest.update`) and says what changed; an app the manager
does not manage yet is connected to it first (`apps.connectManager`, once). It runs on
one host (the cluster bot's: the first `slurm-master`, or the first `server-metric`)
at each deploy of an app's role (`roles/slack_defaults/tasks/app_manifest.yml` declares
the app there) and daily (`slack-apps.timer`), so an app edited by hand in Slack is
back within a day. It covers the cluster bot's app, whatever its shape (its ID from the bot
token), and the
Grafana sign-in app (`grafana_slack_app_id`). New scopes still need the app reinstalled
from its "OAuth & Permissions" page; the run says so. It is switched on with the token
(`slurm_enable_slack_apps`, or `server_enable_slack_apps`, `true` beside
`slack_manager_token`; a switch is a literal, which the deploy and the monitoring read
without decrypting anything); off, none of this is installed or runs.

Each run publishes `slack_app_kept{app}` (1 when Slack's copy is the manifest),
`slack_app_problem{app, problem}` and `slack_apps_last_success_timestamp_seconds`:
SlackAppNotKept fires for an app that could not be read or updated (the token revoked,
the app deleted, its owner gone), SlackAppsUnchecked when no run has succeeded for two
days. `sudo systemctl start slack-apps` runs it now; `sudo slack-apps
/etc/slack-apps/config.json --check` says what it would change, changing nothing.

1. At api.slack.com/apps, "Create New App", "From a manifest", the workspace, and paste:

   ```json
   {
     "display_information": {"name": "cluster-app-manager", "description": "Keeps the cluster apps as their manifests"},
     "oauth_config": {"scopes": {"user": ["app_configurations:read", "app_configurations:write"]}},
     "settings": {"org_deploy_enabled": false, "socket_mode_enabled": false, "token_rotation_enabled": false}
   }
   ```

   One per workspace, made by a person who owns (is an owner collaborator of) every app
   it keeps: connecting an app needs its owner's token. An app that is not distributed
   needs no other setup.
2. "Install to Workspace", allow, and vault the "User OAuth Token" (xoxp-) in each
   cluster's config of the workspace, typed once for all of them:
   `uv run scripts/deepops/vault_set.py slack_manager_token --into <config>/group_vars/<file>.yml`,
   one `--into` for each cluster.
3. Set `slurm_enable_slack_apps: true` (`server_enable_slack_apps` on standalone
   servers) and deploy `playbooks/generic/slack-apps.yml`, then the bot's playbook and
   Grafana's. The first run connects each app and applies its manifest.

A cluster that tells nobody needs steps 1, 5 and 6 alone, with the `channels` manifest.

1. In the app's settings (api.slack.com/apps, the app, "App Manifest"), paste the
   manifest and save; reinstall the app to the workspace when Slack asks (new scopes).
   The first time, the bot is still off and no deploy has written the file: generate it
   with the command above. Reinstalling keeps the bot token; Slack's `auth.test` with
   it answers `ok` and lists the granted scopes in its `x-oauth-scopes` header.
2. Under "Basic Information", "App-Level Tokens", generate one token named `socket-mode`
   with `connections:write` (xapp-), and revoke any other there
   ([multi-cluster.md](../deepops/multi-cluster.md#slack-from-several-clusters)).
3. Vault it in the site config as `slack_app_token`, in the group_vars file that holds
   `slack_bot_token`: `uv run scripts/deepops/vault_set.py slack_app_token --into
   config/group_vars/<file>.yml` asks for it twice and never shows it.
4. For the collaboration folders' requests, [the GitHub App](#the-github-app-for-project-requests): `cluster_bot_github_repo`,
   `cluster_bot_github_app_id`, `cluster_bot_github_installation_id`, and its private key
   vaulted as `cluster_bot_github_app_key`
   (`uv run ansible-vault encrypt_string --stdin-name cluster_bot_github_app_key < key.pem`: a file, whose lines the tool for a typed value does not take).
5. Name the administrators' user group (roles/slack_defaults): `slack_admin_group`, the
   @handle people tag in the help channel. Each deploy then asks Slack for its ID
   (`usergroups.list`, the manifest's usergroups:read), uses it for the run and says it;
   pin it as `slack_admin_group_id` to skip the lookup (a set ID always wins), and give it
   there wherever the bot serves nobody: its app has no scope to look one up. Slack
   notifies a group only by its ID; none found, the notices mention no one.
6. Set `slurm_enable_cluster_bot: true` and run `playbooks/generic/cluster-bot.yml` (it
   also authorizes its key on every host that offers a service: fail2ban's bans, the shared
   space's shared-data, and ends by proving each as the bot; a host deployed before the
   bot fails it with the playbook to run there). A deploy that still
   lacks a setting says which, by name; without both tokens people's side is installed but
   stopped. Invite the app to every channel `slack_channels` names: it posts and pins in them and keeps their guides.

A config the bot cannot use or a token Slack refuses exits at once with status 78 and
is not restarted: the unit stays failed and `HostSystemdUnitFailed` names it;
`journalctl -u cluster-bot` says why, and once that is fixed a deploy (or `systemctl
start cluster-bot`) starts it again. Any other failure (Slack unreachable at its start)
is restarted for as long as it lasts, with no start limit, so it recovers by itself: with
a growing delay (30 s up to 5 min) on systemd 254 and newer, once a minute on an older
one (Rocky 9's 252 has no `RestartSteps`). One that keeps coming back shows as
`HostServiceRestarted`.

Who the bot knows comes from the people roster: `cluster_bot_members` (each person's
`slack` attribute) and `cluster_bot_admins` (people with the `admin` role).

## Files

| Path | What |
|---|---|
| `/usr/local/sbin/cluster-bot` | The administrators' command (`sudo cluster-bot notices [--dry-run]`, `accounts waiting`, `unban <address>`): the bot's code as its user, with its unit's interpreter, path and config |
| `/etc/cluster-bot/config.json` | Channels, members, admins, feature settings (0640, the bot's group) |
| `/etc/cluster-bot/bot.token`, `app.token` | The tokens, read by the bot alone; never on a command line |
| `/etc/cluster-bot/github-app.pem` | The GitHub App's private key, read by the bot alone |
| `/etc/cluster-bot/known_hosts` | The host keys of the hosts it reaches, read from each host |
| `/var/lib/cluster-bot/` | Its SSH key, and its state where its host holds no database server: held requests, approved account requests, reminders sent, bans seen, shared data notices, docs notices posted and pinned, the channel guides' canvases and bookmarks (kept on removal) |
| Database `cluster_bot` | Its state where its host holds the cluster's database server (`is_db_host`): the same documents, a row each in `documents`, reached as the bot's account (unix_socket); the files there are moved in once. With the database on every failover host (`roles/galera`), the host that takes the bot over takes its state too |
| `/etc/systemd/system/cluster-bot-bans.*`, `cluster-bot-shared-data.*`, `cluster-bot-quota-increases.*`, `cluster-bot-docs-notices.*`, `cluster-bot-channel-guides.*` | The rounds that act on other hosts and those that keep the channels, each a oneshot and its timer (`cluster_bot.rounds`) |
| `/etc/cluster-bot-access/<service>.json` | On a host it acts on: a service offered to it |
| `/var/lib/cluster-bot/.ssh/authorized_keys` | On a host it acts on: its key, for the dispatcher only, and each other client's (`cluster_bot_access_clients`) for its services alone |
