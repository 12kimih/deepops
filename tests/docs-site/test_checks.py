"""scripts/docs/site/checks.py and docs_site.py: the fixture site, filled from config.example's
facts, passes every check; and each check fails the page it was written for (each check's
docstring says what went wrong on a site once)."""

import io
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sitekit  # noqa: E402
import blocks  # noqa: E402
import checks  # noqa: E402
import docs_site  # noqa: E402


def quiet(fn, *args, **kw):
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
        return fn(*args, **kw), err.getvalue()


class TheFixture(unittest.TestCase):
    def test_filled_it_passes_every_check(self):
        with sitekit.site() as root:
            self.assertEqual(checks.run(root), [])
            self.assertEqual(quiet(docs_site.check, root)[0], 0)

    def test_the_hook_fills_what_is_stale_and_fails_that_run_as_a_formatter_does(self):
        with sitekit.site(fill=False) as root:
            self.assertEqual(quiet(docs_site.check, root)[0], 1, "blocks empty, no workflow")
            self.assertEqual(quiet(docs_site.check, root, fix=True)[0], 1, "it wrote files")
            self.assertEqual((root / docs_site.WORKFLOW_AT).read_text(), docs_site.WORKFLOW.read_text())
            self.assertEqual(quiet(docs_site.check, root, fix=True)[0], 0, "nothing left to write")

    def test_a_workflow_or_readme_of_its_own_fails(self):
        with sitekit.site() as root:
            (root / docs_site.WORKFLOW_AT).write_text("name: mine\n")
            (root / "README.md").write_text("# mine\n")
            err = quiet(docs_site.check, root)[1]
            for path in (str(docs_site.WORKFLOW_AT), "README.md"):
                self.assertIn(f"{path}: not what deepops' toolkit keeps", err)
            self.assertNotIn("README.ko.md", err)

    def test_the_readmes_are_one_layout_written_from_the_sites_names(self):
        """2026-12-14: each site's README was typed by hand; one named the private
        configuration, another was missing. The toolkit writes the pair from the names."""
        import readme
        import readmes

        with sitekit.site() as root:
            for name in readme.FILES:
                text = (root / name).read_text()
                self.assertTrue(text.startswith("# lab-cluster-docs\n"), text[:40])
                self.assertNotIn("lab-cluster-config", text)
            self.assertIn("the Lab cluster", (root / "README.md").read_text())
            self.assertIn("`slack/`", (root / "README.md").read_text(), "the fixture has slack/")
            self.assertEqual(readmes.check(root), [], "the two languages agree")
            with self.assertRaises(ValueError):
                readme.texts(root, {**sitekit.data(), "names": {}})


class Interpreter(unittest.TestCase):
    def test_the_hook_declares_the_python_it_needs(self):
        """2026-12-14: a commit on a Rocky 9 host ran the docs-site hook with the host's
        Python 3.9, which has no tomllib: a hook runs as git starts it, by its shebang."""
        head = docs_site.__file__ and Path(docs_site.__file__).read_text().splitlines()[:5]
        self.assertEqual(head[0], "#!/usr/bin/env -S uv run --no-config --script")
        self.assertIn('# requires-python = ">=3.11"', head)
        self.assertTrue(any(line.startswith("# dependencies = [") and "pyyaml" in line for line in head))

    def test_the_sites_ci_runs_deepops_uv(self):
        """2026-12-14: the sites' CI installed the newest uv, which deepops' pinned one
        refused; the workflow runs the uv deepops requires."""
        import re
        import tomllib

        want = tomllib.loads((sitekit.ROOT / "pyproject.toml").read_text())["tool"]["uv"]["required-version"]
        got = re.search(r'version: "([^"]+)"', docs_site.WORKFLOW.read_text())
        self.assertEqual(f"=={got.group(1)}" if got else None, want)

    def test_the_sites_ci_runs_daily_as_well(self):
        """A site's CI that runs only on its own pushes leaves its pin behind deepops main;
        a daily run fails on a stale pin without a page edit."""
        import yaml

        on = yaml.safe_load(docs_site.WORKFLOW.read_text())[True]
        self.assertEqual(len(on.get("schedule", [])), 1, on)


class EachCheck(unittest.TestCase):
    """Each check on the fixture with one page changed: the problem it names."""

    def problems(self, check, page, text, append=True):
        with sitekit.site() as root:
            path = root / page
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text((path.read_text() if append and path.exists() else "") + text)
            return check(root, sitekit.data())

    def assertNames(self, check, page, text, needle, append=True):
        found = self.problems(check, page, text, append)
        self.assertTrue(any(needle in p for p in found), f"{check.__name__}: {needle!r} not in {found}")

    def test_the_site_is_called_by_the_clusters_names(self):
        with sitekit.site() as root:
            data = {**sitekit.data(), "names": {"guide": "Other 클러스터 사용 가이드"}}
            found = " ".join(checks.site_title(root, data))
            self.assertIn("is not 'Other 클러스터 사용 가이드'", found)
            self.assertEqual(checks.site_title(root, sitekit.data()), [], "the fixture's own name")
        self.assertNames(checks.site_title, "docs/index.md", "# Another title\n", "is not '# ", append=False)

    def test_every_block_the_data_cannot_give_is_named_at_once(self):
        """2026-12-22: a new site started from another's pages stopped at the first block
        its data lacked (a KeyError, a traceback), one run a block. Every such block is a
        problem with every other check's; the page is left as it is, not half filled."""
        text = (
            "\n<!-- BEGIN GENERATED: storage:/nowhere:seq -->x<!-- END GENERATED: storage:/nowhere:seq -->\n"
        )
        text += "\n<!-- BEGIN GENERATED: chat:nothing -->\n<!-- END GENERATED: chat:nothing -->\n"
        found = self.problems(checks.unrenderable_blocks, "docs/guide/index.md", text)
        self.assertEqual(len(found), 2, found)
        self.assertIn(
            "docs/guide/index.md: storage:/nowhere:seq: storage:/nowhere: the site measured no such",
            " ".join(found),
        )
        self.assertIn("docs/guide/index.md: chat:nothing: unknown generated block", " ".join(found))
        with sitekit.site() as root:
            page = root / "docs/guide/index.md"
            page.write_text(page.read_text() + text)
            before = page.read_text()
            self.assertNotIn(
                Path("docs/guide/index.md"), blocks.stale_pages(sitekit.data(), root, write=True)
            )
            self.assertEqual(page.read_text(), before, "left as it is")
            self.assertEqual(quiet(docs_site.check, root)[0], 1, "a problem, not a traceback")

    def test_an_export_that_cannot_be_made_is_a_problem(self):
        """2026-12-22: a channel guide's link to a page the site lacks raised out of the
        exports check, every later check unrun."""
        found = self.problems(checks.exports, "slack/status.md", "\n[x](news/none.md)\n")
        self.assertTrue(any(p.startswith("channels.json: cannot be made: ") for p in found), found)

    def test_a_mark_the_writing_rules_refuse(self):
        self.assertNames(checks.typography, "docs/guide/index.md", "\n그리고… 끝.\n", "an ellipsis")
        self.assertNames(checks.typography, "docs/guide/index.md", "\nA — B\n", "an em dash")
        found = self.problems(checks.typography, "docs/guide/index.md", "\n`a…b`\n\n```\nx — y\n```\n")
        self.assertEqual(found, [], "code is as it is")

    def test_the_private_repository_is_never_named(self):
        """2026-12-14: a site's README named its private config repository."""
        with sitekit.site() as root:
            data = {**sitekit.data(), "names": {"name": "lab-cluster"}}
            self.assertEqual(checks.private_repository(root, data), [])
            (root / "README.md").write_text("settings: Lab-Cluster-Config\n")
            subprocess.run(["git", "add", "README.md"], cwd=root, check=True)
            self.assertIn(
                "README.md: names the private repository", " ".join(checks.private_repository(root, data))
            )

    def test_what_every_site_states_alike(self):
        with sitekit.site() as root:
            self.assertEqual(checks.site_settings(root, sitekit.data()), [], "the fixture's own")
            (root / "pyproject.toml").write_text('[project]\nname = "x"\ndescription = "Docs"\n')
            (root / ".pre-commit-config.yaml").write_text(
                "repos:\n- repo: x\n  hooks:\n  - id: sensitive-guard\n  - id: docs-site\n"
            )
            found = " ".join(checks.site_settings(root, sitekit.data()))
            self.assertIn("description 'Docs' is not 'User guide of lab-cluster'", found)
            self.assertIn("hook sensitive-guard runs without --site-public", found)
            self.assertNotIn("docs-site runs", found)
            project = root / "zensical.toml"
            project.write_text(project.read_text().replace("사용법, 규정, 공지", "모든 것"))
            self.assertIn("site_description", " ".join(checks.site_settings(root, sitekit.data())))

    def test_the_clusters_name_is_never_typed(self):
        page = "docs/guide/index.md"
        with sitekit.site() as root:
            data = {**sitekit.data(), "names": {"title_ko": "Lab 클러스터", "title": "Lab cluster"}}
            (root / page).write_text((root / page).read_text() + "\nLab 클러스터를 씁니다.\n")
            self.assertIn("Lab 클러스터: render it", " ".join(checks.typed_values(root, data)))
            self.assertEqual(blocks.body(data, "name:title_ko"), "Lab 클러스터\n")
            with self.assertRaises(SystemExit):
                blocks.body(data, "name:guide")

    def test_a_particle_that_does_not_fit_the_value(self):
        block = "<!-- BEGIN GENERATED: x:y -->{}<!-- END GENERATED: x:y -->{} "
        page = "docs/guide/index.md"
        self.assertNames(checks.particles, page, "\n" + block.format("12시간", "로"), "write '으로'")
        self.assertNames(checks.particles, page, "\n" + block.format("**하루**", "으로"), "write '로'")
        self.assertNames(checks.particles, page, "\n" + block.format("3", "를"), "write '을'")
        for value, particle in (
            ("12시간", "으로"),
            ("하루", "로"),
            ("파일", "로"),
            ("1", "로"),
            ("2", "가"),
            ("`usage storage`", "로"),
            ("80%", "를"),
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    self.problems(checks.particles, page, "\n" + block.format(value, particle)), []
                )
        self.assertEqual(
            self.problems(checks.particles, page, "\n" + block.format("12시간", "이하")),
            [],
            "a word that starts as a particle does is not one",
        )

    def test_a_date_outside_the_notices(self):
        self.assertNames(
            checks.dates_outside_news, "docs/guide/index.md", "\n2026-12-09부터 바뀝니다.\n", "a date outside"
        )

    def test_a_stale_block(self):
        self.assertNames(checks.stale_blocks, "docs/guide/index.md",
                         "\n<!-- BEGIN GENERATED: command:usage -->`old`<!-- END GENERATED: command:usage -->\n",
                         "differs from data/site.json")  # fmt: skip

    def test_a_rule_whose_heading_is_gone(self):
        text = (sitekit.FIXTURE / "docs/policy/rules.md").read_text().replace("{ #gpu-idle }", "{ #idle }")
        self.assertNames(
            checks.rule_anchors, "docs/policy/rules.md", text, "has no heading { #gpu-idle }", append=False
        )

    def test_a_rule_the_cluster_does_not_run_needs_no_heading_and_says_nothing(self):
        data = sitekit.data()
        for rule in data["rules"]:
            rule["active"] = rule["active"] and rule["id"] != "tunnel"
        with sitekit.site() as root:
            self.assertEqual([p for p in checks.rule_anchors(root, data) if p.startswith("tunnel:")], [])
            page = root / "docs/policy/rules.md"
            page.write_text(
                page.read_text()
                + "\n<!-- BEGIN GENERATED: rule:tunnel -->\n<!-- END GENERATED: rule:tunnel -->\n"
            )
            self.assertEqual(
                checks.rules_not_run(root, data),
                ["docs/policy/rules.md: rule:tunnel says nothing, as the cluster does not run it; "
                 "take it and its heading off the page"],
            )  # fmt: skip
            news = root / "docs/news/posts/2026-01-05-example.md"
            news.write_text(
                news.read_text()
                + "\n<!-- BEGIN GENERATED: rule:tunnel -->\n<!-- END GENERATED: rule:tunnel -->\n"
            )
            self.assertEqual(len(checks.rules_not_run(root, data)), 1, "a notice tells of its day")

    def test_a_retired_command(self):
        self.assertNames(checks.retired_commands, "docs/guide/index.md", "\n`disk-usage`로 보세요.\n",
                         "disk-usage -> usage storage")  # fmt: skip
        self.assertEqual(self.problems(checks.retired_commands, "docs/news/posts/2026-01-05-example.md",
                                       "\n그때는 `disk-usage`였습니다.\n"), [], "a notice is history")  # fmt: skip

    def test_a_rule_told_by_what_does_not_happen(self):
        self.assertNames(
            checks.direct_rules, "docs/guide/index.md", "\n잡을 종료하지는 않습니다.\n", "say what happens"
        )

    def test_a_value_typed_by_hand(self):
        self.assertNames(checks.typed_values, "docs/guide/index.md", "\n2시간 동안 쓰지 않은 GPU\n", "2시간")

    def test_a_period_is_the_datas_only_where_its_rule_runs(self):
        """The account end's grace is typed nowhere, since its setting can change; a period
        of a rule the cluster does not run is a site's own words."""
        data = sitekit.data()
        data["policy"]["leave_grace_days"] = 14
        for rule in data["rules"]:
            rule["active"] = rule["active"] or rule["id"] == "disk"
        with sitekit.site() as root:
            page = root / "docs/guide/index.md"
            page.write_text(
                page.read_text() + "\n종료일 14일 뒤 로그인이 막힙니다. 예외는 최대 60일입니다.\n"
            )
            found = " ".join(checks.typed_values(root, data))
            self.assertIn("14일: render it", found)
            self.assertIn("60일: render it", found, "the disk rule's stale days")
            for rule in data["rules"]:
                rule["active"] = rule["active"] and rule["id"] not in ("disk", "membership-end")
            self.assertEqual(checks.typed_values(root, data), [])

    def test_a_limit_of_none_is_no_value(self):
        """A quota of sizes alone (inode limits 0): "0개" in a page is no limit typed by hand."""
        data = {**sitekit.data(), "quota": {"/data": {"block_hard_bytes": 2**40, "block_warn_bytes": 0,
                                                      "inode_hard": 0, "inode_warn": 0}}}  # fmt: skip
        forms = checks.typed_forms(data)
        self.assertIn("1 TiB", forms)
        self.assertNotIn("0개", forms)
        self.assertNotIn("0 B", forms)

    def test_a_variable_the_cluster_sets(self):
        self.assertNames(checks.environment_by_hand, "docs/guide/index.md", "\n```\nexport UV_CACHE_DIR=/x\n```\n",
                         "the cluster sets it")  # fmt: skip

    def test_a_stand_in_for_what_the_cluster_knows(self):
        self.assertNames(
            checks.stand_ins, "docs/guide/index.md", "\n`ssh <대시보드 주소>`\n", "<대시보드 주소>"
        )
        self.assertEqual(self.problems(checks.stand_ins, "docs/guide/index.md", "\n`scancel <JOBID>`\n"), [])

    def test_a_claim_true_for_a_while(self):
        self.assertNames(checks.time_bound, "docs/guide/index.md", "\n대시보드는 준비 중입니다.\n", "준비 중")

    def test_what_administrators_have(self):
        self.assertNames(
            checks.privilege, "docs/guide/index.md", "\nDocker는 관리자 전용입니다.\n", "관리자 전용"
        )

    def test_how_to_stay_clear_of_a_rule(self):
        for line, said in (
            ("그사이 한 장이라도 쓰면 시간은 처음부터 다시 셉니다.", "그사이 한 장이라도"),
            ("GPU 사용률이 5% 이하이면 쓰지 않는 것으로 봅니다.", "쓰지 않는 것으로 봅니다"),
        ):
            with self.subTest(line=line):
                self.assertNames(checks.evasion, "docs/guide/index.md", f"\n{line}\n", said)
        for line in ("선점된 잡은 처음부터 다시 실행됩니다.", "접속에 성공하면 실패 횟수를 초기화한다."):
            with self.subTest(line=line):
                self.assertEqual(self.problems(checks.evasion, "docs/guide/index.md", f"\n{line}\n"), [])

    def test_a_shared_path_the_cluster_does_not_have(self):
        data = sitekit.data()
        with sitekit.site() as root:
            (root / "docs/guide/index.md").write_text(
                (root / "docs/guide/index.md").read_text() + "\n`ls /sw`\n"
            )
            self.assertEqual(checks.shared_paths(root, data), [])
            data["paths"]["software"] = "/opt/sw"
            self.assertTrue(checks.shared_paths(root, data))

    def test_a_feature_the_cluster_does_not_run(self):
        """2026-12-15: a cluster with no shared space, no bot and nobody told in Slack had
        pages naming shared data, collaboration folders and DMs."""
        data = sitekit.data()  # config.example: no bot, no shared space, no job notices
        text = ("\n공유 데이터는 봇에게 `/lab-cluster data`로, 공동작업 폴더는 홈 탭에서 신청합니다.\n"
                "잡 알림은 Slack DM으로 갑니다.\n")  # fmt: skip
        with sitekit.site() as root:
            page = root / "docs/guide/index.md"
            page.write_text(page.read_text() + text)
            found = checks.features_off(root, data)
            self.assertEqual(
                sorted({line.split(": ")[1] for line in found}),
                sorted(["공유 데이터", "봇", "/lab-cluster", "공동작업 폴더", "잡 알림"]),
            )
            data["services"].update(slack=False)
            self.assertEqual(
                {line.split(": ")[1] for line in checks.features_off(root, data)}
                - {line.split(": ")[1] for line in found},
                {"Slack", "DM"},
            )
            data["services"].update(slack=True, bot=True, shared_space=True, job_notices=True)
            self.assertEqual(checks.features_off(root, data), [], "each runs: the page may name it")
            self.assertEqual(
                checks.features_off(root, sitekit.data() | {"services": dict(data["services"], bot=False)}),
                ["docs/guide/index.md: 봇: the cluster does not run bot (site.json services); take it off the page",
                 "docs/guide/index.md: /lab-cluster: the cluster does not run bot (site.json services); "
                 "take it off the page"],
            )  # fmt: skip
            page.write_text(
                page.read_text().replace(
                    text, "\n문서는 https://x.example/lab-cluster-docs/ 에 있고 로봇은 없습니다.\n"
                )
            )
            data["services"].update(bot=False, slack=False, shared_space=False, job_notices=False)
            self.assertEqual(checks.features_off(root, data), [], "a word inside another is not the name")
            news = root / "docs/news/posts/2026-01-05-example.md"
            news.write_text(news.read_text() + "\n봇이 생겼습니다.\n")
            self.assertEqual(checks.features_off(root, data), [], "a notice tells of its day")

    def test_a_guide_of_the_administrators_channel_names_slack_and_a_page_does_not(self):
        data = sitekit.data()
        data["services"].update(slack=False, bot=False)
        data["chat"] = {"kept": ["help"]}
        with sitekit.site() as root:
            page, guide = root / "docs/guide/index.md", root / "slack/help.md"
            guide.write_text("Slack 앱(봇)이 이 채널을 갱신합니다.\n")
            before = checks.features_off(root, data)
            self.assertEqual([line for line in before if line.startswith("slack/")], [])
            guide.write_text("봇이 DM으로 알립니다: `/lab-cluster unban`\n")
            page.write_text(page.read_text() + "\nSlack 채널\n")
            found = {tuple(line.split(": ")[:2]) for line in checks.features_off(root, data)}
            self.assertLessEqual({("slack/help.md", "DM"), ("slack/help.md", "/lab-cluster"),
                                  ("docs/guide/index.md", "Slack")}, found)  # fmt: skip
            self.assertNotIn(("slack/help.md", "봇"), found)
            shutil.rmtree(root / "slack")
            self.assertIn("no guide here", " ".join(checks.channel_guides(root, data)))

    def test_a_date_no_page_announces(self):
        data = dict(sitekit.data(), dates={"limits_from": "2026-12-09"})
        with sitekit.site() as root:
            self.assertIn("limits_from", " ".join(checks.dates_used(root, data)))
            shutil.rmtree(root / "docs/news")  # a site that keeps no notices announces none
            self.assertEqual(checks.dates_used(root, data), [])

    def test_a_refused_word_and_a_title_ending_a_sentence(self):
        self.assertNames(checks.terms, "docs/guide/index.md", "\n유휴 GPU를 정리합니다.\n", "GPU 유휴 잡")
        self.assertNames(
            checks.terms, "docs/guide/index.md", "\n## 잡을 제출합니다\n\n본문\n", "ends a sentence"
        )

    def test_a_parenthesis_in_a_heading(self):
        """A heading holds no English gloss or aside in parentheses."""
        page = "docs/guide/index.md"
        for heading in ("## Slurm이란 (노드에 바로 접속하지 않는 이유)", "### 체크포인트（선점）",
                        "# 제목 (`sq`)", "## 한도 { #x } (끝)"):  # fmt: skip
            with self.subTest(heading=heading):
                self.assertNames(checks.heading_parentheses, page, f"\n{heading}\n", "holds a parenthesis")
        for fine in ("## `Invalid generic resource (gres) specification`", "## [규정](rules.md#a) 보기",
                     "## 한도 { #disk }", "```bash\n# 주석 (괄호)\n```", "본문 (괄호)은 됩니다."):  # fmt: skip
            with self.subTest(fine=fine):
                self.assertEqual(self.problems(checks.heading_parentheses, page, f"\n{fine}\n"), [])

    def test_a_partition_or_qos_the_cluster_does_not_have(self):
        """A hand-written page may not tell people to submit to a partition the cluster
        does not have."""
        data = {
            **sitekit.data(),
            "partitions": [{"name": "batch"}],
            "qos": [{"name": "low"}, {"name": "high"}],
        }
        cases = {
            "#SBATCH --partition=old-gpu": "partition old-gpu",
            "sbatch -p batch,old-gpu run.sh": "partition old-gpu",
            "squeue -q normal": "qos normal",
            "`--qos=normal`": "qos normal",
        }
        fine = ("#SBATCH --partition=batch", "sbatch --qos=high run.sh", "mkdir -p logs && sbatch run.sh",
                "ssh -p 2222 host", "grep -q x f", "--partition=NAME", "--qos=<QoS>")  # fmt: skip
        with sitekit.site() as root:
            page = root / "docs/guide/index.md"
            base = page.read_text()
            for line, needle in cases.items():
                with self.subTest(line=line):
                    page.write_text(f"{base}\n```bash\n{line}\n```\n")
                    self.assertIn(needle, " ".join(checks.slurm_names(root, data)))
            page.write_text(base + "\n```bash\n" + "\n".join(fine) + "\n```\n")
            self.assertEqual(checks.slurm_names(root, data), [])
            self.assertEqual(
                checks.slurm_names(root, {**data, "partitions": [], "qos": []}), [], "kept private"
            )

    def test_a_parenthesis_in_a_generated_heading(self):
        """A heading a block writes is checked as the page shows it, filled: a rule's title
        from the register, and a block that writes headings of its own."""
        data = sitekit.data()
        for rule in data["rules"]:
            if rule["id"] == "gpu-idle":
                rule["title"] = "GPU 유휴 잡 (Idle)"
        with sitekit.site() as root:
            page = root / "docs/guide/index.md"
            page.write_text(
                page.read_text()
                + "\n## <!-- BEGIN GENERATED: rule:gpu-idle:title --><!-- END GENERATED: rule:gpu-idle:title -->\n"
            )
            blocks.stale_pages(data, root, write=True)
            found = checks.heading_parentheses(root, data)
            self.assertTrue(any("docs/guide/index.md" in p for p in found), found)

    def test_no_generator_writes_a_heading_with_a_parenthesis(self):
        """Every block of the fixture, filled from config.example's facts, and every rule's
        title of the register, as a heading would carry it."""
        data = sitekit.data()
        with sitekit.site() as root:
            self.assertEqual(checks.heading_parentheses(root, data), [])
        for rule in data["rules"]:
            self.assertIsNone(checks.PARENS.search(rule["title"]), rule["title"])
        for name in ("options:all", "submit:refusals", "threads:section", "bot:section", "quota:section"):
            text = blocks.body(
                dict(data, policy=dict(data["policy"], submit_holds=True, submit_holds_disk=True)), name
            )
            for line in text.splitlines():
                words = checks.heading_words(line)
                self.assertFalse(words and checks.PARENS.search(words), f"{name}: {line}")

    def test_the_agent_rules_carry_the_conduct(self):
        """The agent rules say that holding GPUs or gaming the scheduler is forbidden, and
        that the user answers for the agent."""
        text = blocks.body(sitekit.data(), "agents:conduct")
        for needle in ("엄격히 금지", "제재 대상", "인위적인 부하", "전적으로 그 에이전트를 실행한 사용자"):
            self.assertIn(needle, text)
        page = "docs/policy/ai-agents.md"
        stripped = (sitekit.FIXTURE / page).read_text().replace("agents:conduct", "agents:none")
        with sitekit.site() as root:
            self.assertEqual(checks.agent_conduct(root, sitekit.data()), [])
            (root / page).write_text(stripped)
            self.assertIn("carry no agents:conduct", " ".join(checks.agent_conduct(root, sitekit.data())))

    def test_a_horizontal_rule(self):
        self.assertNames(
            checks.layout, "docs/guide/index.md", "\n---\n\n## 다음\n", "a heading parts a section"
        )

    def test_a_build_without_a_page_is_refused(self):
        """2026-12-26: "0 pages checked, 0 broken links" passed, and its exports were published."""
        with sitekit.site() as root:
            (root / "site").mkdir()
            said = io.StringIO()
            with redirect_stderr(said), redirect_stdout(io.StringIO()):
                self.assertEqual(docs_site.build(root), 1)
            self.assertIn("holds no page", said.getvalue())
            self.assertEqual(list((root / "site").iterdir()), [], "nothing is exported")

    def test_a_section_without_its_index(self):
        with sitekit.site() as root:
            toml = root / "zensical.toml"
            toml.write_text(toml.read_text().replace('    "guide/index.md",\n', '    "guide/other.md",\n'))
            self.assertIn("guide/index.md", " ".join(checks.navigation(root, sitekit.data())))

    def test_a_notice_the_bot_cannot_post(self):
        page = "docs/news/posts/2026-01-05-example.md"
        text = (sitekit.FIXTURE / page).read_text().replace("대상: 모든 사용자", "대상: *모든* 사용자")
        self.assertNames(checks.exports, page, text, "notices.json", append=False)

    def test_a_broken_notice_and_a_broken_channel_guide(self):
        self.assertNames(
            checks.notice_format, "docs/news/posts/2026-01-06-bad.md", "no front matter\n", "front matter"
        )
        self.assertNames(checks.channel_guides, "slack/help.md", "\n[[nobody]]\n", "unknown placeholder")


class ASiteWithoutAChat(unittest.TestCase):
    """A cluster that tells people by email has no Slack channels: no channel guide, no
    notices.json, and the rule sentences say how it does tell them."""

    def test_no_chat_no_exports_of_it_and_the_rules_say_email(self):
        import json

        import blocks

        with sitekit.site(fill=False) as root:
            data = sitekit.data()
            data["chat"]["channels"] = {}
            data["services"]["notify"] = "email"
            (root / "data/site.json").write_text(json.dumps(data, ensure_ascii=False))
            (root / "slack/help.md").unlink()
            (root / "slack").rmdir()
            quiet(docs_site.check, root, fix=True)
            self.assertEqual(checks.run(root), [])
            self.assertEqual(blocks.told(data), "메일로")
            alone = dict(data, rules=[dict(r, admins_after_seconds=None) if r["id"] == "container-outside-slurm" else r
                                      for r in data["rules"]])  # fmt: skip
            self.assertIn("본인에게 메일로", blocks.body(alone, "rule:container-outside-slurm"))
            self.assertNotIn("Slack", blocks.body(data, "quota:section"))


if __name__ == "__main__":
    unittest.main()
