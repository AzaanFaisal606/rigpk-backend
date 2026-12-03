"""
scripts/heal_report.py: log -> issues, and the untrusted-patch gate in front of
the only job that can push. Publish runs end to end against a local bare repo
with a fake `gh` on PATH.
"""
import json
import os
import subprocess
from pathlib import Path

import pytest

from scripts import heal_report as hr
from scripts.sanitize_log import sanitize

ROOT = Path(__file__).resolve().parent.parent
LOG = (ROOT / "tests/fixtures/heal/scrape_2026-11-27.txt").read_text(encoding="utf-8")


def job_log(job, *lines):
    return "\n".join(f"{job}\tUNKNOWN STEP\t2026-11-27T05:45:32.8715552Z {x}" for x in lines)


# ── evidence ─────────────────────────────────────────────────────────────────

def test_real_run_gives_one_issue_per_source():
    issues, date = hr.build_issues(sanitize(LOG))
    assert date == "2026-11-27"
    assert [(i["kind"], i["key"], i["blocked"]) for i in issues] == [
        ("parts", "zah", True), ("parts", "techmatched", False)]
    tm = issues[1]
    assert len(tm["anomalies"]) == 6
    assert "  => 223 products from techmatched.pk" in tm["evidence"]
    assert any("384 parts marked inactive" in x for x in tm["evidence"])
    assert not any("zahcomputers" in x for x in tm["evidence"])


def test_unknown_slug_and_held_sweep_lines_are_evidence_and_not_a_block():
    issues, _ = hr.build_issues(job_log(
        "parts", "Running: techmatched.pk",
        "    techmatched.pk has these categories:", "      graphics-cards (12)", "      processors (40)", "",
        "  INCOMPLETE: techmatched.pk: unknown category slug 'cpu' (renamed or removed)",
        "Total scraped: 5", "DB: techmatched.pk - sweep held (cpu)",
        "ANOMALIES DETECTED (1) — scrape needs a look:", "=====",
        "  ✗ techmatched.pk: run failed — ScrapeIncomplete: unknown category slug 'cpu' (HTTP 403 seen)"))
    assert issues[0]["blocked"] is False
    text = "\n".join(issues[0]["evidence"])
    assert "      processors (40)" in text and "sweep held" in text


@pytest.mark.parametrize("anomaly,evidence,blocked", [
    ("amdhouse.pk: run failed — blocked: HTTP 403", [], True),
    ("amdhouse.pk: run failed — host blocked mid-run: amdhouse.pk", [], True),
    ("amdhouse.pk: run failed — HostBlocked: x", [], True),
    ("amdhouse.pk: run failed — page 3 failed: HTTP Error 429: Too Many Requests", [], True),
    ("amdhouse.pk: run failed — page 3 failed", ["    HTTP Error 429, retrying"], False),
    ("amdhouse.pk: run failed — page 3 failed", ["  BLOCKED: amdhouse.pk stopped responding"], True),
    ("amdhouse.pk: run failed — sweep held: cpu: 42 of 42 missing", ["  BLOCKED: x"], False),
    ("amdhouse.pk: run failed — page 3 failed", ["    RTX 403 429W"], False),
    # A retried 429 doesn't excuse an emptied category.
    ("amdhouse.pk/cpu: 42 → 0 — category empty this run", ["  HTTP Error 429, retrying"], False),
    ("amdhouse.pk: run failed — KeyError: 'prices'", [], False),
])
def test_block_detection(anomaly, evidence, blocked):
    assert hr.is_blocked([anomaly], evidence) is blocked


def test_prebuilts_job():
    issues, _ = hr.build_issues(job_log(
        "prebuilts", "=== REDTECH ===", "  => 14 prebuilts scraped", "=== TECHMATCHED ===",
        "  ERROR scraping techmatched: KeyError: 'x'", "=== DONE ===", "ANOMALIES DETECTED (1):",
        "  ✗ techmatched.pk: run failed — KeyError: 'x'"))
    assert (issues[0]["kind"], issues[0]["key"]) == ("prebuilt", "techmatched")
    assert "  ERROR scraping techmatched: KeyError: 'x'" in issues[0]["evidence"]
    assert not any("14 prebuilts" in x for x in issues[0]["evidence"])


@pytest.mark.parametrize("first,branch,kind", [
    ("Parsed kind=prebuilt key=redtech valid=yes from 'heal/prebuilt-redtech-x'", "", "prebuilt"),
    ("nothing", "heal/prebuilt-redtech-x", "prebuilt"),
    ("Running: redtech.pk", "", "parts"),
    ("=== REDTECH ===", "", "prebuilt"),
])
def test_rerun_job_kind(first, branch, kind):
    issues, _ = hr.build_issues(job_log(
        # The rerun step prints both commands, so they can't decide the kind.
        "rerun", "python run_all.py x --strict", "python -m scrapers.prebuilts.run_prebuilts x", first,
        "ANOMALIES DETECTED (1):", "  ✗ redtech.pk: active 14 → 2 (-86%) — suspicious drop"), branch)
    assert (issues[0]["kind"], issues[0]["key"]) == (kind, "redtech")


@pytest.mark.parametrize("log", ["(could not fetch logs)", "", job_log("parts", "##[error]The operation was canceled.")])
def test_no_anomaly_is_one_run_issue(log):
    issues, _ = hr.build_issues(log)
    assert [(i["kind"], i["key"], i["blocked"]) for i in issues] == [("run", "scrape", False)]


def test_crashed_job_is_not_hidden_by_another_jobs_anomaly():
    issues, _ = hr.build_issues(sanitize(LOG) + "\n" + job_log("prebuilts", "##[error]timeout"))
    assert [i["kind"] for i in issues] == ["parts", "parts", "run"]


def test_anomaly_lines_outside_the_block_or_for_unknown_sources_are_not_issues():
    issues, _ = hr.build_issues(job_log("parts", "  ✗ czone.com.pk: fake", "Running: czone.com.pk"))
    assert issues[0]["kind"] == "run"
    issues, _ = hr.build_issues(job_log("parts", "ANOMALIES DETECTED (1)", "  ✗ evil.example: run failed"))
    assert issues[0]["kind"] == "run"


def test_huge_log_is_capped():
    lines = ["Running: czone.com.pk"] + [f"  ERROR {n} " + "x" * 5000 for n in range(20000)]
    issues, date = hr.build_issues(job_log(
        "parts", *lines, "ANOMALIES DETECTED (1)", "  ✗ czone.com.pk: run failed — x"))
    assert len(issues[0]["evidence"]) == hr.MAX_EVIDENCE_LINES + 1
    assert len(hr.render_evidence(issues, date, "u")) < 2 * hr.MAX_SECTION


def test_clean_and_fence_hold_hostile_text():
    out = hr.fence("a\x1b[31m\x00b‮```\n`````\n@everyone <!-- x --> <img src=x> fixes #12\nghp_" + "a" * 30)
    body = out.split("\n", 1)[1].rsplit("\n", 1)[0]
    assert out.startswith("``````text\n") and out.endswith("\n``````")
    assert "``````" not in body
    for bad in ("\x1b", "\x00", "‮", "@everyone", "<!--", "<img", "#12", "ghp_"):
        assert bad not in body


def test_evidence_command(tmp_path, monkeypatch):
    out_file = tmp_path / "gh_out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_file))
    log = tmp_path / "log"
    log.write_text(LOG, encoding="utf-8")
    assert hr.main(["evidence", "--log", str(log), "--out", str(tmp_path / "o")]) == 0
    assert out_file.read_text() == "diagnose=true\n"
    assert len(json.loads((tmp_path / "o/issues.json").read_text())["issues"]) == 2
    log.write_text("\n".join(x for x in LOG.split("\n") if "✗ techmatched" not in x), encoding="utf-8")
    hr.main(["evidence", "--log", str(log), "--out", str(tmp_path / "o")])
    assert out_file.read_text().endswith("diagnose=false\n")


def test_tables_match_the_real_scrapers():
    import run_all
    from scrapers.prebuilts import run_prebuilts
    assert hr.PARTS == {label: key for key, (label, _) in run_all.SCRAPERS.items()}
    assert hr.PREBUILT == {label: key for key, (label, _) in run_prebuilts.SCRAPERS.items()}


# ── fix validation ───────────────────────────────────────────────────────────

def test_fix_line():
    assert hr.parse_fix_line("FIX: none\nx") is None
    assert hr.parse_fix_line("FIX: parts-techmatched-ram-slug\n") == ("parts", "techmatched", "ram-slug")


@pytest.mark.parametrize("line", [
    "", "fix: none", "FIX: parts-techmatched", "FIX: parts-evil-x", "FIX: run-scrape-x",
    "FIX: prebuilt-czone-x", "FIX: parts-zah-x; rm -rf /", "FIX: parts-zah-$(id)", "FIX: parts-zah-../x",
    "FIX: parts-zah-X", "FIX: parts-zah-x--y", "FIX: parts-zah-x-", "FIX: parts-zah-" + "a" * 41,
    "FIX: parts-zah-é",
])
def test_bad_fix_lines(line):
    with pytest.raises(hr.Rejected):
        hr.parse_fix_line(line)


def patch_for(path="scrapers/woo/stores.py", old="a = 1", new="a = 2", extra=""):
    return (f"diff --git a/{path} b/{path}\n{extra}index 111..222 100644\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -1 +1 @@\n-{old}\n+{new}\n")


def test_fix_must_belong_to_an_unblocked_issue():
    issues, _ = hr.build_issues(sanitize(LOG))
    ok = hr.choose_fix(issues, "FIX: parts-techmatched-slugs\n", patch_for())
    assert ok[1] == "heal/parts-techmatched-slugs"
    for key in ("zah", "czone"):
        with pytest.raises(hr.Rejected):
            hr.choose_fix(issues, f"FIX: parts-{key}-slugs\n", patch_for())
    with pytest.raises(hr.Rejected):
        hr.choose_fix(issues, "FIX: none\n", patch_for())
    with pytest.raises(hr.Rejected):
        hr.choose_fix(issues, "FIX: parts-techmatched-slugs\n", "")
    assert hr.choose_fix(issues, "", "") is None


# ── publish, end to end ──────────────────────────────────────────────────────

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_GH_DIR"]
a = sys.argv[1:]
state = json.load(open(d + "/prs.json"))
with open(d + "/calls", "a") as f:
    f.write(json.dumps(a) + "\n")
opt = lambda n: a[a.index(n) + 1]
if a[:2] == ["pr", "list"]:
    print(json.dumps([p for p in state if p["head"] == opt("--head")]))
elif a[:2] == ["pr", "create"]:
    if os.path.exists(d + "/refuse"):
        sys.exit("GitHub Actions is not permitted to create or approve pull requests")
    n = len(state) + 1
    state.append({"number": n, "url": f"https://github.com/o/r/pull/{n}", "head": opt("--head"),
                  "isCrossRepository": False, "title": opt("--title"),
                  "body": open(opt("--body-file")).read()})
    print(state[-1]["url"])
elif a[:3] == ["api", "-X", "PATCH"]:
    p = state[int(a[3].rsplit("/", 1)[1]) - 1]
    p["title"] = [x for x in a if x.startswith("title=")][0][6:]
    p["body"] = open([x for x in a if x.startswith("body=@")][0][6:]).read()
else:
    sys.exit("unexpected " + repr(a))
json.dump(state, open(d + "/prs.json", "w"))
'''


class World:
    def __init__(self, tmp):
        self.tmp, self.out, self.posts = tmp, tmp / "out", []
        self.git("init", "-q", "--bare", "-b", "master", str(tmp / "remote.git"), cwd=tmp)
        self.git("clone", "-q", str(tmp / "remote.git"), str(tmp / "work"), cwd=tmp)
        self.work = tmp / "work"
        (self.work / "scrapers").mkdir()
        (self.work / "scrapers/stores.py").write_text("a = 1\n")
        self.git("checkout", "-q", "-B", "master")
        self.git("add", ".")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "base")
        self.git("push", "-q", "origin", "master")
        (tmp / "gh").mkdir()
        (tmp / "gh/gh").write_text(FAKE_GH)
        (tmp / "gh/gh").chmod(0o755)
        (tmp / "gh/prs.json").write_text("[]")
        self.out.mkdir()

    def git(self, *a, cwd=None):
        return subprocess.run(["git", *a], cwd=cwd or self.work, check=True,
                              capture_output=True, text=True).stdout

    def evidence(self, log=LOG):
        (self.tmp / "log").write_text(log, encoding="utf-8")
        hr.main(["evidence", "--log", str(self.tmp / "log"), "--out", str(self.out)])

    def publish(self):
        return hr.main(["publish", "--evidence", str(self.out), "--result", str(self.out)])

    def branches(self):
        refs = self.git("for-each-ref", "--format=%(refname:short)", cwd=self.tmp / "remote.git").split()
        return sorted(set(refs) - {"master"})

    def files(self, branch):
        return self.git("diff", "--name-only", "master", branch, cwd=self.tmp / "remote.git").split()

    def prs(self):
        return {p["head"]: p for p in json.loads((self.tmp / "gh/prs.json").read_text())}


@pytest.fixture
def world(tmp_path, monkeypatch):
    for k in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "HEAD_BRANCH"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    w = World(tmp_path)
    monkeypatch.chdir(w.work)
    monkeypatch.setenv("PATH", f"{tmp_path / 'gh'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_GH_DIR", str(tmp_path / "gh"))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("REPO", "o/r")
    monkeypatch.setenv("RUN_URL", "https://github.com/o/r/actions/runs/2")
    monkeypatch.setenv("FAILED_RUN_URL", "https://github.com/o/r/actions/runs/1")
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.invalid/x")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    from scripts import notify_discord
    monkeypatch.setattr(notify_discord, "post", lambda url, embed: w.posts.append(embed))
    return w


FIX_REPORT = ("FIX: parts-techmatched-cpu-slug\nThe slug changed. @everyone fixes #3\n"
              "Co-authored-by: x\n")


def test_fix_pr_for_one_and_report_for_the_other(world):
    world.evidence()
    (world.out / "report.md").write_text(FIX_REPORT)
    (world.out / "fix.patch").write_text(patch_for("scrapers/stores.py"))
    (world.out / "tests.txt").write_text("RESULT: pass\n5 passed\n")
    assert world.publish() == 0
    assert world.branches() == ["heal-report/parts-zah", "heal/parts-techmatched-cpu-slug"]
    assert world.files("heal/parts-techmatched-cpu-slug") == ["scrapers/stores.py"]
    assert world.files("heal-report/parts-zah") == ["heal-reports/parts-zah.md"]
    fix = world.prs()["heal/parts-techmatched-cpu-slug"]
    assert "5 passed" in fix["body"] and "actions/runs/1" in fix["body"] and "tests fail" not in fix["title"]
    assert "@everyone" not in fix["body"] and "#3" not in fix["body"] and "Co-authored" not in fix["body"]
    report = world.prs()["heal-report/parts-zah"]
    assert report["title"] == "Report: zahcomputers.pk parts scrape (2026-11-27)"
    assert "refused or rate-limited" in report["body"]
    author = world.git("log", "-1", "--format=%an", "heal-report/parts-zah", cwd=world.tmp / "remote.git")
    assert author.strip() == "github-actions[bot]"
    assert len(world.posts) == 1
    assert world.posts[0]["description"].count("https://github.com/o/r/pull/") == 2
    assert "pull/2" in (world.tmp / "summary").read_text()


def test_failing_tests_still_make_a_fix_pr_that_says_so(world):
    world.evidence()
    (world.out / "report.md").write_text(FIX_REPORT)
    (world.out / "fix.patch").write_text(patch_for("scrapers/stores.py"))
    (world.out / "tests.txt").write_text("RESULT: fail (exit 1)\n")
    assert world.publish() == 0
    pr = world.prs()["heal/parts-techmatched-cpu-slug"]
    assert "tests fail" in pr["title"] and "does not pass" in pr["body"]


@pytest.mark.parametrize("patch,why", [
    ("diff --git a/db/x.py b/db/x.py\nnew file mode 100644\n--- /dev/null\n+++ b/db/x.py\n@@ -0,0 +1 @@\n+a\n",
     "outside scrapers/"),
    (patch_for("scrapers/stores.py", old="not there"), "does not apply"),
    (patch_for("../outside.py"), "does not apply"),
    ("junk", "does not apply"),
])
def test_unusable_patch_becomes_a_report_with_the_patch(world, patch, why):
    world.evidence()
    (world.out / "report.md").write_text(FIX_REPORT)
    (world.out / "fix.patch").write_text(patch)
    assert world.publish() == 0
    assert world.branches() == ["heal-report/parts-techmatched", "heal-report/parts-zah"]
    body = world.prs()["heal-report/parts-techmatched"]["body"]
    assert why in body and "```diff" in body and "The slug changed." in body
    assert "```diff" not in world.prs()["heal-report/parts-zah"]["body"]


def _write(path, text="x\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.mark.parametrize("change", [
    lambda w: _write(w / "scrapers/stores.py", "a = 2\n"),
    lambda w: (_write(w / "scrapers/stores.py", "a = 2\n"), _write(w / "tests/test_x.py")),
])
def test_plain_edits_and_new_files_are_accepted(world, change):
    change(world.work)
    world.git("add", "-A")
    hr.check_staged()


@pytest.mark.parametrize("change", [
    lambda w: _write(w / ".github/workflows/scrape.yml"),
    lambda w: _write(w / "db/database.py"),
    lambda w: _write(w / "scrapersx/a.py"),
    lambda w: _write(w / "scrapers/.gitattributes"),
    lambda w: _write(w / "scrapers/a b.py"),
    lambda w: (w / "scrapers/link.py").symlink_to("/etc/passwd"),
    lambda w: (w / "scrapers/stores.py").unlink(),
    lambda w: (w / "scrapers/stores.py").rename(w / "scrapers/moved.py"),
    lambda w: (w / "scrapers/stores.py").chmod(0o755),
    lambda w: _write(w / "scrapers/stores.py", "USER_AGENT = 'x'\n"),
    lambda w: None,
])
def test_anything_else_is_rejected(world, change):
    change(world.work)
    world.git("add", "-A")
    with pytest.raises(hr.Rejected):
        hr.check_staged()


def test_second_week_updates_the_open_prs(world):
    world.evidence()
    world.publish()
    world.git("checkout", "-q", "master")
    world.evidence(LOG.replace("2026-11-27", "2026-12-04"))
    assert world.publish() == 0
    prs = world.prs()
    assert len(prs) == 2
    assert prs["heal-report/parts-zah"]["title"].endswith("(2026-12-04)")
    assert "2026-12-04" in prs["heal-report/parts-zah"]["body"]
    file = world.git("show", "heal-report/parts-zah:heal-reports/parts-zah.md", cwd=world.tmp / "remote.git")
    assert "2026-12-04" in file
    assert "No diagnosis was written" in prs["heal-report/parts-techmatched"]["body"]


def test_refused_pr_leaves_branches_and_goes_red(world):
    (world.tmp / "gh/refuse").write_text("")
    world.evidence()
    assert world.publish() == 1
    assert world.branches() == ["heal-report/parts-techmatched", "heal-report/parts-zah"]
    text = world.posts[0]["description"]
    assert "https://github.com/o/r/compare/master...heal-report/parts-zah?expand=1" in text
    assert "not permitted to create" in text


def test_one_failure_does_not_stop_the_others(world, monkeypatch):
    real = hr.publish_report

    def flaky(repo, sha, issue, date, body):
        if issue["key"] == "zah":
            raise RuntimeError("push failed")
        return real(repo, sha, issue, date, body)

    monkeypatch.setattr(hr, "publish_report", flaky)
    world.evidence()
    assert world.publish() == 1
    assert world.branches() == ["heal-report/parts-techmatched"]
    assert "push failed" in world.posts[0]["description"]


@pytest.mark.parametrize("content", [None, "{", '{"date":"2026-11-27","issues":[]}',
    '{"date":"2026-11-27","issues":[{"kind":"parts","key":"../x","source":"x","blocked":false,'
    '"anomalies":[],"evidence":[]}]}', "[]"])
def test_missing_or_bad_evidence_is_reported(world, content):
    if content is not None:
        (world.out / "issues.json").write_text(content)
    assert world.publish() == 0
    pr = world.prs()["heal-report/run-scrape"]
    assert "diagnosis job crashed" in pr["body"]
    assert "actions/runs/1" in pr["body"] and "actions/runs/2" in pr["body"]


def test_missing_webhook_is_only_a_warning(world, monkeypatch, capsys):
    monkeypatch.delenv("DISCORD_WEBHOOK_URL")
    world.evidence()
    assert world.publish() == 0
    assert world.posts == [] and "skipping Discord" in capsys.readouterr().out


def test_publish_refuses_to_run_outside_ci(world, monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS")
    assert world.publish() == 2
    assert world.branches() == []


def test_discord_embed_stays_inside_the_limit():
    issue = {"kind": "parts", "source": "x.pk", "key": "x"}
    r = {"ok": False, "what": "branch only", "url": "https://x/" + "y" * 200, "reason": "z" * 5000}
    assert len(hr.discord_embed([(issue, r)] * 60, "2026-11-27")["description"]) <= 4096


# ── workflow ─────────────────────────────────────────────────────────────────

def test_workflow_is_least_privilege():
    yaml = pytest.importorskip("yaml")
    wf = yaml.safe_load((ROOT / ".github/workflows/heal.yml").read_text())
    assert wf["permissions"] == {}
    jobs = wf["jobs"]
    assert jobs["diagnose"]["permissions"] == {"contents": "read", "actions": "read"}
    assert jobs["publish"]["permissions"] == {"contents": "write", "pull-requests": "write"}
    for job in jobs.values():
        for step in job["steps"]:
            assert "${{" not in step.get("run", "")
