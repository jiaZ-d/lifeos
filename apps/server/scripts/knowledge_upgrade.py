"""Exercise a local v2.9 build, then open its data, archived copy and browser draft on the current build."""
import json
import shutil

from playwright.sync_api import expect

from upgrade_browser import main

NOTES = "/api/knowledge"
ACCOUNT = "handoff-29"
TEST_PASSWORD = "Synthetic-2026"
DRAFT_TITLE = "城市手记第二版"
DRAFT_CONTENT = "旧窗口本机草稿里的最后一句"


def payload(folder, goal):
    return {"title": "还未定稿", "content_md": "第一版正文\n", "goal_id": goal,
            "folder_id": folder, "request_id": "42" * 16}


def bookdata(call):
    lib = call(NOTES + "/library")
    assert len(lib["domains"]) == 1 and lib["total"] == 1
    domain = lib["domains"][0]
    book = domain["folders"][0]
    assert domain["name"] == "读书" and book["name"] == "手记" and book["count"] == 1
    note = call(f"{NOTES}/notes/{lib['notes'][0]['id']}")
    goal = call("/api/goals")[0]
    assert note["goal_id"] == goal["id"] and goal["title"] == "城市读本"
    return domain, book, note


def seed(page, base, call, folder):
    from browser_ui import button, visit

    goal = call("/api/goals", {"title": "城市读本"})
    domain = call(NOTES + "/domains", {"name": "读书"})
    book = call(f"{NOTES}/domains/{domain['id']}/folders", {"name": "手记"})
    call(NOTES + "/notes", payload(book["id"], goal["id"]))
    _, old, _ = bookdata(call)
    assert "created_at" not in old
    visit(page, base, "notes")
    page.locator(".kb-note-open", has_text="还未定稿").click()
    button(page, "编辑笔记").click()
    editor = page.locator(".vditor [contenteditable=true]:visible").first
    editor.wait_for()
    page.get_by_label("笔记标题", exact=True).fill(DRAFT_TITLE)
    editor.fill(DRAFT_CONTENT)
    page.wait_for_function("""body => Object.entries(localStorage).some(
        ([k,v]) => k.endsWith(':knowledge') && v.includes(body))""", arg=DRAFT_CONTENT)
    saved = page.evaluate("""() => {
      const [key, value] = Object.entries(localStorage).find(([k]) => k.endsWith(':knowledge'))
      return {key, value, windowId: sessionStorage.getItem('lifeos:window')}
    }""")
    assert "folder_created_at" not in saved["value"]
    (folder / "draft.json").write_text(json.dumps(saved), encoding="utf8")
    backup = call("/api/stats/backup-now", {})
    assert not backup["errors"] and len(backup["files"]) == 1
    shutil.copy2(folder / "seed/data/backups" / backup["files"][0], folder / "archive.db")
    print("PASS v2.9 real unversioned browser draft, original goal-linked note and local backup generated")


def recover(page, base, call, headers, folder, screens):
    from browser_ui import button, capture, visit

    login = call("/api/auth/login", {"username": ACCOUNT, "password": TEST_PASSWORD})
    headers["Authorization"] = "Bearer " + login["token"]
    domain, book, note = bookdata(call)
    assert domain["created_at"] and book["created_at"] and note["folder_created_at"] == book["created_at"]
    assert note["content_md"] == "第一版正文\n"
    original = note["id"]
    for kind, item in (("domains", domain), ("folders", book)):
        call(f"{NOTES}/{kind}/{item['id']}", method="DELETE", code=428)
    replay = call(NOTES + "/notes", payload(book["id"], note["goal_id"]))
    assert replay["id"] == original and call(NOTES + "/library")["total"] == 1
    print("PASS in-place v2.9 library and linked goal intact, stale calls rejected twice, receipt replay did not duplicate")

    # The two isolated servers have different random ports. Transfer only the
    # actual synthetic draft and window identifier. Authenticate again on this origin.
    page.goto(base)
    page.evaluate("token => localStorage.setItem('lifeos_token', token)", login["token"])
    visit(page, base, "notes")
    draft = json.loads((folder / "draft.json").read_text(encoding="utf8"))
    page.evaluate("""o => {
        sessionStorage.setItem('lifeos:window', o.windowId)
        localStorage.setItem(o.key, o.value)
    }""", draft)
    page.reload()
    expect(page.get_by_label("笔记标题", exact=True)).to_have_value(DRAFT_TITLE)
    expect(page.locator(".vditor [contenteditable=true]:visible").first).to_contain_text(DRAFT_CONTENT)
    expect(button(page, "保存笔记")).to_be_disabled()
    selector = page.locator(".kb-compose-fields select").last
    expect(selector).to_have_value("")
    capture(page, screens, "migration-restored")
    selector.select_option(str(book["id"]))
    button(page, "保存笔记").click()
    expect(page.locator(".kb-article")).to_contain_text(DRAFT_CONTENT)
    capture(page, screens, "migration-saved")
    _, _, saved = bookdata(call)
    assert saved["id"] == original and saved["title"] == DRAFT_TITLE and DRAFT_CONTENT in saved["content_md"]
    print("PASS genuine v2.9 draft restored, explicit notebook choice required, existing note updated exactly once")

    headers.clear()
    recipient = call("/api/auth/register", {"username": "recipient-210", "password": TEST_PASSWORD})
    headers["Authorization"] = "Bearer " + recipient["token"]
    archive = {"name": "old.db", "mimeType": "application/octet-stream", "buffer": (folder / "archive.db").read_bytes()}
    call("/api/stats/import?conflict=restore", method="POST", multipart={"file": archive})
    _, target, copy = bookdata(call)
    assert copy["title"] == "还未定稿" and copy["content_md"] == "第一版正文\n" and copy["id"] != original
    replay = call(NOTES + "/notes", payload(target["id"], copy["goal_id"]))
    assert replay["id"] == copy["id"] and call(NOTES + "/library")["total"] == 1
    assert call("/api/stats/recovery-check", {})["ok"]
    print("PASS v2.9 backup imported to a new account with goal, original content and remapped submission receipt")


if __name__ == "__main__":
    main(__file__, __doc__, "2.9", ACCOUNT, seed, recover,
         ("knowledge_domains", "knowledge_folders", "knowledge_notes"))
