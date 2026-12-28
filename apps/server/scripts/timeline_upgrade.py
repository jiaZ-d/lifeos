"""Upgrade a v2.10 period report, working browser draft, protected entries and local archive."""
import json
import shutil
from urllib.parse import urlencode

from playwright.sync_api import expect

from upgrade_browser import main

ACCOUNT = "handoff-210"
SECRET = "准备二次访谈时的私密手记"
PIN = "458372"
DRAFT = "修订后的年报，保留最后一次访谈。"
REPORTS = "/api/timeline/reports"


def seed(page, base, call, folder):
    from browser_ui import button, visit

    goal = call("/api/goals", {"title": "完成城市口述史"})
    call("/api/auth/pin/setup", {"pin": PIN})
    common = {"categories": ["study"], "content": "访谈录音待整理"}
    first = call("/api/entries", {**common, "title": "公开的口述史", "goal_id": goal["id"]})
    call("/api/entries", {**common, "title": "未授权的日程", "ai_allowed": False})
    call("/api/entries", {**common, "title": SECRET, "is_private": True, "pin": PIN})
    year = first["created_at"][:4]
    result = call(REPORTS + "/generate", {"period_type": "year", "period_key": year})
    assert result["source"] == "local" and result["facts"]["total_entries"] == 1
    visit(page, base, "timeline")
    button(page, "年").click()
    report = page.get_by_role("region", name="年报", exact=True)
    expect(report).to_contain_text("公开的口述史")
    button(report, "编辑").click()
    report.get_by_label("报告正文").fill(DRAFT)
    saved = page.evaluate("""year => {
        const [key, value] = Object.entries(localStorage).find(([k]) => k.endsWith(':report-year-' + year))
        return {key, value, windowId: sessionStorage.getItem('lifeos:window')}
    }""", year)
    assert DRAFT in saved["value"] and SECRET not in saved["value"]
    (folder / "draft.json").write_text(json.dumps({
        "draft": saved, "year": year, "content": result["content_md"],
    }), encoding="utf8")
    backup = call("/api/stats/backup-now", {})
    assert not backup["errors"] and len(backup["files"]) == 1
    shutil.copyfile(folder / "seed/data/backups" / backup["files"][0], folder / "archive.db")
    print("PASS v2.10 linked entry, excluded entry, private entry, local report, browser draft and archive created")


def check_original(call, year, content):
    path = REPORTS + "/year/" + year
    original = call(path)
    assert original["content_md"] == content and original["source"] == "local"
    sample = call(path + "/sample")
    assert sample["total_entries"] == 1 and sample["samples"] == [["study", "公开的口述史"]]
    data = call(f"/api/timeline?view=year&date={year}-01-01&limit=50")
    assert data["overview"]["entries"] == 3 and data["usable_entries"] == 1
    assert SECRET not in str(data) and SECRET not in content and "未授权的日程" not in content
    goal, = call("/api/goals")
    assert goal["title"] == "完成城市口述史"
    entries = call("/api/entries")
    linked, = [row for row in entries if row["goal_id"] == goal["id"]]
    assert linked["title"] == "公开的口述史"
    private, = [row for row in entries if row["is_private"]]
    assert private["title"] is None and private["content"] is None
    unlock = f"/api/entries/unlock/{private['id']}?" + urlencode({"entry_at": private["created_at"]})
    assert call(unlock, {"pin": PIN})["title"] == SECRET
    assert call("/api/stats/recovery-check", {})["ok"]


def recover(page, base, call, headers, folder, screens):
    from browser_ui import button, capture, visit

    stored = json.loads((folder / "draft.json").read_text(encoding="utf8"))
    path = REPORTS + "/year/" + stored["year"]
    login = call("/api/auth/login", {"username": ACCOUNT, "password": "Synthetic-2026"})
    headers["Authorization"] = "Bearer " + login["token"]
    check_original(call, stored["year"], stored["content"])
    print("PASS in-place report, eligibility, goal, original data and PIN retained on upgrade")
    # A different random origin needs a new login. Only move the test
    # window id and the actual draft saved by the v2.10 app.
    page.goto(base)
    page.evaluate("""o => {
        localStorage.setItem('lifeos_token', o.token)
        localStorage.setItem(o.draft.key, o.draft.value)
    }""", {"token": login["token"], "draft": stored["draft"]})
    visit(page, base, "timeline")
    button(page, "年").click()
    report = page.get_by_role("region", name="年报", exact=True)
    # A fresh navigation deliberately gets a distinct window id. Existing
    # drafts are discoverable but must not replace the new window's work.
    expect(report.locator(".draft-shelf summary")).to_contain_text("恢复其他窗口的本机草稿")
    expect(button(report, "继续编辑草稿")).to_have_count(0)
    print("PASS new window offers recovery without adopting another window's draft")
    page.evaluate("id => sessionStorage.setItem('lifeos:window', id)", stored["draft"]["windowId"])
    page.reload()
    button(page, "年").click()
    button(report, "继续编辑草稿").click()
    editor = report.get_by_label("报告正文")
    expect(editor).to_have_value(DRAFT)
    expect(editor).to_be_focused()
    expect(editor).to_be_in_viewport()
    box = editor.bounding_box()
    assert box["y"] > 0 and box["y"] + min(96, box["height"]) <= page.viewport_size["height"]
    print("PASS report editor receives focus in the mobile viewport after explicit resume")
    capture(page, screens, "migration-report")
    with page.expect_response(lambda r: r.url == base + path and r.request.method == "PUT") as saved:
        button(report, "保存修改").click()
    assert saved.value.status == 200 and saved.value.json()["content_md"] == DRAFT
    expect(report.get_by_label("报告正文")).to_have_count(0)
    expect(report.locator(".report-body")).to_contain_text(DRAFT)
    assert call(path)["content_md"] == DRAFT
    button(report, "恢复上一版").click()
    button(page.get_by_role("dialog"), "确认恢复").click()
    expect(report.locator(".report-body")).to_contain_text("公开的口述史")
    assert call(path)["content_md"] == stored["content"]
    print("PASS v2.10 browser draft resumed and saved, prior report restored")
    recipient = call("/api/auth/register", {"username": "recipient-211", "password": "Synthetic-2026"})
    headers["Authorization"] = "Bearer " + recipient["token"]
    archive = {"name": "old.db", "mimeType": "application/octet-stream", "buffer": (folder / "archive.db").read_bytes()}
    call("/api/stats/import?conflict=restore", method="POST", multipart={"file": archive})
    check_original(call, stored["year"], stored["content"])
    print("PASS v2.10 archive imported into a new account, report, scope, linked goal and original PIN verified")


if __name__ == "__main__":
    main(__file__, __doc__, "2.10", ACCOUNT, seed, recover)
