"""Click-through scenarios for the six pages: capabilities, cron, profiles, memory, logs, messaging.

Every step is a real click or key press on a hit id from the app's ``--dump-state`` file;
every change is confirmed twice: in the app's model (``state.pages.<page>``) and by asking
the gateway again over REST (``Backend.rest``) or reading the temp home. The scenarios
share one backend; ``messaging`` restarts the gateway, so it runs on a backend of its own.
"""
from __future__ import annotations

import time
from urllib.parse import quote

import harness
from driver import App, ScenarioFailed, hit_ending

REST_TIMEOUT = 30
SOUL_MARK = "E2E-SOUL-EDIT"
MEMORY_MARK = "E2E-EDITED"
JOB = {"name": "Morning brief", "schedule": "every 2h", "prompt": "Summarize my inbox for the e2e run."}
SEED = '''
from gateway.pairing import PairingStore
from tools.memory_tool_store import MemoryStore
PairingStore().generate_code("telegram", "424242", "Alice Example")
store = MemoryStore()
store.load_from_disk()
store.add("memory", "# Deploy notes\\nThe staging gateway runs on port 8642.")
store.add("memory", "Tests always go through scripts/run_tests.sh.")
store.add("user", "Prefers concise answers with file paths.")
'''


def page_state(dump: dict, page: str) -> dict:
    return dump["state"]["pages"][page]


def open_page(app: App, page: str) -> None:
    app.click(f"nav.{page}")
    app.wait(f"the {page} page", lambda dump: dump["state"]["page"] == page, 10)


def type_into(app: App, widget: str, text: str, holds, what: str) -> None:
    """Click a field, type ``text`` key by key and wait until the model holds it."""
    app.click(widget)
    app.display.type_text(text)
    app.wait(what, holds, 10)


def rest_ok(app: App, path: str):
    status, body = app.backend.rest("GET", path)
    if status != 200:
        raise ScenarioFailed(f"GET {path} answered {status}: {str(body)[:200]}")
    return body


def rest_until(app: App, what: str, path: str, predicate, timeout: float = REST_TIMEOUT):
    """Ask the gateway until ``predicate(body)`` holds: for effects that land after the click's answer."""
    deadline = time.monotonic() + timeout
    while True:
        body = rest_ok(app, path)
        value = predicate(body)
        if value:
            return value
        if time.monotonic() >= deadline:
            raise ScenarioFailed(f"timed out after {timeout}s waiting for {what}; GET {path} -> {str(body)[:300]}")
        time.sleep(0.5)


def expect(condition, message: str) -> None:
    if not condition:
        raise ScenarioFailed(message)


def seed(app: App, ctx: dict) -> None:
    """Put a pairing request and three memory entries in the home, through Hermes's own stores."""
    if not ctx.get("seeded"):
        app.backend.python_snippet(SEED)
        ctx["seeded"] = True


# --------------------------------------------------------------------------- capabilities

def skill_row(dump: dict, name: str) -> dict:
    return next(row for row in page_state(dump, "capabilities")["skills"]["rows"]["value"] if row["id"] == name)


def toggle_skill(app: App, name: str, enabled: bool) -> None:
    app.click(f"capabilities.toggle.{name}")
    app.wait(f"{name} to read enabled={enabled}", lambda dump: (
        skill_row(dump, name)["enabled"] is enabled and name not in page_state(dump, "capabilities")["skills"]["pending"]))
    listed = {row["name"]: row["enabled"] for row in rest_ok(app, "/api/skills")}
    expect(listed.get(name) is enabled, f"GET /api/skills has {name} enabled={listed.get(name)}, expected {enabled}")


def capabilities(app: App, ctx: dict) -> None:
    """(m) S8 capabilities: switch a skill off and on, visit Toolsets and MCP, search narrows the list"""
    open_page(app, "capabilities")
    app.wait("the skill list", lambda dump: page_state(dump, "capabilities")["skills"]["rows"]["state"] == "ready")
    name = hit_ending(app, "capabilities.toggle.").removeprefix("capabilities.toggle.")
    expect(skill_row(app.dump(), name)["enabled"] is True, f"{name} should start enabled in a fresh home")
    toggle_skill(app, name, False)
    app.shot("capabilities-skill-off")
    ctx["extra_shots"] = ["capabilities-skill-off"]
    toggle_skill(app, name, True)

    app.click("capabilities.tab.toolsets")
    toolsets = app.wait("the toolset list", lambda dump: (
        page_state(dump, "capabilities")["tab"] == "toolsets"
        and page_state(dump, "capabilities")["toolsets"]["rows"]["state"] == "ready"
        and page_state(dump, "capabilities")["toolsets"]["rows"]["value"]))
    served = rest_ok(app, "/api/tools/toolsets")
    expect(len(served) == len(toolsets), f"the page lists {len(toolsets)} toolsets, the gateway {len(served)}")
    if len(toolsets) > 3:
        app.click("capabilities.action.next")
        app.wait("more toolsets", lambda dump: page_state(dump, "capabilities")["offset"] > 0)
        app.click("capabilities.action.prev")
        app.wait("first toolsets", lambda dump: page_state(dump, "capabilities")["offset"] == 0)
    app.click("capabilities.tab.mcp")
    app.wait("the MCP tab", lambda dump: page_state(dump, "capabilities")["tab"] == "mcp", 10)
    app.click("capabilities.tab.skills")
    app.wait("the skills tab", lambda dump: page_state(dump, "capabilities")["tab"] == "skills", 10)

    total = len(page_state(app.dump(), "capabilities")["skills"]["rows"]["value"])
    type_into(app, "capabilities.search", "codex",
              lambda dump: page_state(dump, "capabilities")["query"] == "codex", "the search text")

    def narrowed(dump: dict):
        rows = [key.removeprefix("capabilities.row.") for key in dump["hit"] if key.startswith("capabilities.row.")]
        return rows if rows and all("codex" in row for row in rows) else None

    rows = app.wait("only rows matching the search", narrowed, 10)
    expect("codex" in rows, f"searching for codex left {rows}")
    app.shot("capabilities-search")
    ctx["extra_shots"].append("capabilities-search")
    app.click("capabilities.search")
    app.display.key("a", modifiers=("Control_L",))
    app.display.key("BackSpace")
    app.wait("the search cleared", lambda dump: page_state(dump, "capabilities")["query"] == "", 10)
    ctx["detail"] = f"skill: {name}; {len(toolsets)} toolsets; search 'codex' -> {len(rows)} of {total} skills"


# --------------------------------------------------------------------------- cron

def cron_job(dump: dict, job_id: str) -> dict:
    return next(job for job in page_state(dump, "cron")["jobs"]["value"] if job["id"] == job_id)


def cron_settled(dump: dict, job_id: str) -> bool:
    """No request for the job is in flight. ``pending`` holds ``{id, before}`` rows, ``busy`` plain ids:
    Pause and Resume change the row at once, so only this says the gateway has answered."""
    page = page_state(dump, "cron")
    return all(row["id"] != job_id for row in page["pending"]) and job_id not in page["busy"]


def cron_create(app: App, ctx: dict) -> tuple:
    """Open the page and create ``JOB`` with the form: ``(profile, jobs_path, job_id)``."""
    open_page(app, "cron")
    profile = app.wait("the job list", lambda dump: (
        page_state(dump, "cron")["jobs"]["state"] == "ready" and page_state(dump, "cron")["profile"]))
    jobs_path = f"/api/cron/jobs?profile={quote(profile)}"
    expect(rest_ok(app, jobs_path) == [], "the fresh home already has scheduled jobs")

    app.click("cron.action.new")
    app.wait("the new-job form", lambda dump: page_state(dump, "cron")["form"]["open"], 10)
    for field_name in ("name", "schedule", "prompt"):
        type_into(app, f"cron.form.{field_name}", JOB[field_name],
                  lambda dump, key=field_name: page_state(dump, "cron")["form"][key] == JOB[key],
                  f"the form's {field_name}")
    app.shot("cron-form")
    ctx["extra_shots"] = ["cron-form"]
    app.click("cron.action.create")
    job_id = app.wait("the created job, selected", lambda dump: (
        not page_state(dump, "cron")["form"]["open"] and page_state(dump, "cron")["jobs"]["value"]
        and page_state(dump, "cron")["selected"]))
    served = rest_ok(app, jobs_path)
    expect([job["name"] for job in served] == [JOB["name"]] and served[0]["id"] == job_id
           and served[0]["enabled"] is True, f"GET {jobs_path} after create: {str(served)[:300]}")
    return profile, jobs_path, job_id


def cron(app: App, ctx: dict) -> None:
    """(n) S9 scheduled jobs: create with the form -> pause -> resume -> run now -> delete with confirm"""
    profile, jobs_path, job_id = cron_create(app, ctx)
    app.click("cron.action.pause")
    app.wait("the job paused", lambda dump: cron_job(dump, job_id)["enabled"] is False and cron_settled(dump, job_id))
    served = rest_ok(app, jobs_path)
    expect(served[0]["enabled"] is False and served[0]["state"] == "paused", f"after Pause: {str(served)[:300]}")
    app.shot("cron-paused")
    ctx["extra_shots"].append("cron-paused")
    app.click("cron.action.resume")
    app.wait("the job resumed", lambda dump: cron_job(dump, job_id)["enabled"] is True and cron_settled(dump, job_id))
    expect(rest_ok(app, jobs_path)[0]["enabled"] is True, "the gateway still has the job paused after Resume")

    asked = len(app.backend.mock.requests)
    app.click("cron.action.run")
    app.wait("Run now accepted", lambda dump: cron_settled(dump, job_id) and page_state(dump, "cron")["flash"])
    expect(not page_state(app.dump(), "cron")["flash"]["error"],
           f"Run now was refused: {page_state(app.dump(), 'cron')['flash']['text']}")
    runs_path = f"/api/cron/jobs/{quote(job_id)}/runs?profile={quote(profile)}&limit=10"
    rest_until(app, "the run to be recorded", runs_path, lambda body: body, 90)
    prompts = [row["prompt"] for row in app.backend.mock.requests[asked:]]
    expect(any(JOB["prompt"] in (prompt or "") for prompt in prompts),
           f"the run did not reach the model with the job's prompt; the mock saw {prompts}")

    app.click("cron.action.delete")
    app.wait("the delete confirmation", lambda dump: page_state(dump, "cron")["confirm_delete"] == job_id, 10)
    app.click("cron.action.confirm_delete")
    app.wait("the job gone", lambda dump: (
        page_state(dump, "cron")["jobs"]["state"] == "ready" and not page_state(dump, "cron")["jobs"]["value"]))
    expect(rest_ok(app, jobs_path) == [], "the gateway still lists the deleted job")


# --------------------------------------------------------------------------- profiles

def create_profile(app: App, name: str) -> None:
    app.click("profiles.action.new")
    app.wait("the new-profile form", lambda dump: page_state(dump, "profiles")["form"]["open"], 10)
    type_into(app, "profiles.form.name", name,
              lambda dump: page_state(dump, "profiles")["form"]["name"] == name, "the profile name")
    app.click("profiles.action.create")


def profiles(app: App, ctx: dict) -> None:
    """(o) S10 profiles: create `research`, a duplicate name is refused, edit and save SOUL.md"""
    open_page(app, "profiles")
    own = app.wait("the profile list", lambda dump: (
        page_state(dump, "profiles")["profiles"]["state"] == "ready" and page_state(dump, "profiles")["own"]))
    if len(page_state(app.dump(), "profiles")["profiles"]["value"]) == 1:
        app.click(f"profiles.row.{own}")
        app.rect("profiles.soul", 10)
        app.click("profiles.action.back")
        app.wait("agent directory", lambda dump: not page_state(dump, "profiles")["details"])
    create_profile(app, "research")
    app.wait("research in the list", lambda dump: (
        not page_state(dump, "profiles")["form"]["open"]
        and "research" in [row["name"] for row in page_state(dump, "profiles")["profiles"]["value"]]))
    served = {row["name"]: row["path"] for row in rest_ok(app, "/api/profiles")["profiles"]}
    expect("research" in served and (app.backend.home / "profiles" / "research").is_dir(),
           f"GET /api/profiles after create: {sorted(served)}")

    create_profile(app, "research")
    error = app.wait("the duplicate to be refused", lambda dump: (
        not page_state(dump, "profiles")["form"]["saving"] and page_state(dump, "profiles")["form"]["error"]))
    expect(page_state(app.dump(), "profiles")["form"]["open"], "the form closed on a refused name")
    app.shot("profiles-duplicate")
    ctx["extra_shots"] = ["profiles-duplicate"]
    app.click("profiles.action.cancel")
    app.wait("the form closed", lambda dump: not page_state(dump, "profiles")["form"]["open"], 10)
    expect(len(rest_ok(app, "/api/profiles")["profiles"]) == len(served), "the refused create added a profile")

    app.click(f"profiles.row.{own}")
    app.wait("the own profile's SOUL", lambda dump: (
        page_state(dump, "profiles")["selected"] == own and page_state(dump, "profiles")["soul"]["state"] == "ready"))
    type_into(app, "profiles.soul", f" {SOUL_MARK} ",
              lambda dump: SOUL_MARK in (page_state(dump, "profiles")["draft"] or ""), "the SOUL draft")
    app.click("profiles.action.save")
    app.wait("the SOUL saved", lambda dump: (
        not page_state(dump, "profiles")["saving"] and page_state(dump, "profiles")["draft"] is None
        and SOUL_MARK in page_state(dump, "profiles")["soul"]["value"]["content"]))
    soul = rest_ok(app, f"/api/profiles/{quote(own)}/soul")
    expect(SOUL_MARK in soul["content"], "GET .../soul does not have the edit")
    expect(SOUL_MARK in (app.backend.home / "SOUL.md").read_text(encoding="utf-8"), "SOUL.md on disk lacks the edit")
    ctx["detail"] = f"refused duplicate: {error[:80]}"


# --------------------------------------------------------------------------- memory

def memory_entries(dump: dict) -> list:
    return page_state(dump, "memory")["entries"]["value"]


def memory(app: App, ctx: dict) -> None:
    """(p) S12 memory: seeded entries listed -> edit one -> delete one -> reset everything"""
    seed(app, ctx)
    open_page(app, "memory")
    app.wait("the entry list", lambda dump: page_state(dump, "memory")["entries"]["state"] == "ready")
    if len(memory_entries(app.dump())) < 3:
        app.click("memory.action.refresh")
    app.wait("the three seeded entries", lambda dump: len(memory_entries(dump)) == 3)
    files = rest_ok(app, "/api/memory")["builtin_files"]
    expect(files["memory"] > 0 and files["user"] > 0, f"GET /api/memory: {files}")

    type_into(app, "memory.search", "deploy",
              lambda dump: page_state(dump, "memory")["query"] == "deploy", "memory search")
    app.wait("one matching entry", lambda dump: sum(key.startswith("memory.row.") for key in dump["hit"]) == 1)
    app.click("memory.clear")
    app.wait("memory search cleared", lambda dump: not page_state(dump, "memory")["query"])
    app.click(hit_ending(app, "memory.row.memory."))
    old = app.wait("the entry open", lambda dump: (
        page_state(dump, "memory")["open"]["content"] and page_state(dump, "memory")["open"]["id"]))
    app.click("memory.action.edit")
    type_into(app, "memory.edit.input", f" {MEMORY_MARK} ",
              lambda dump: MEMORY_MARK in (page_state(dump, "memory")["open"]["draft"] or ""), "the edit draft")
    app.shot("memory-edit")
    ctx["extra_shots"] = ["memory-edit"]
    app.click("memory.action.save")
    new = app.wait("the entry saved under its new id", lambda dump: (
        not page_state(dump, "memory")["open"]["saving"] and page_state(dump, "memory")["open"]["id"] != old
        and page_state(dump, "memory")["open"]["id"]))
    node = rest_ok(app, f"/api/learning/node?id={quote(new, safe='')}")
    expect(MEMORY_MARK in str(node), f"GET /api/learning/node lacks the edit: {str(node)[:200]}")
    memory_file = app.backend.home / "memories" / "MEMORY.md"
    expect(MEMORY_MARK in memory_file.read_text(encoding="utf-8"), "MEMORY.md on disk lacks the edit")

    app.click(hit_ending(app, "memory.row.profile."))
    app.wait("the USER.md entry open", lambda dump: (
        page_state(dump, "memory")["open"]["id"].startswith("memory:profile:") and page_state(dump, "memory")["open"]["content"]))
    app.click("memory.action.delete")
    app.wait("the delete confirmation", lambda dump: page_state(dump, "memory")["confirm"]["kind"] == "delete", 10)
    app.click("memory.action.confirm_delete")
    app.wait("the entry deleted", lambda dump: (
        len(memory_entries(dump)) == 2 and not page_state(dump, "memory")["deleting"]))
    expect(rest_ok(app, "/api/memory")["builtin_files"]["user"] == 0, "USER.md still has content after the delete")

    app.click("memory.action.reset")
    app.wait("the reset choices", lambda dump: page_state(dump, "memory")["confirm"]["kind"] == "reset", 10)
    app.shot("memory-reset-confirm")
    ctx["extra_shots"].append("memory-reset-confirm")
    app.click("memory.action.reset_all")
    app.wait("everything erased", lambda dump: (
        not page_state(dump, "memory")["resetting"] and page_state(dump, "memory")["entries"]["state"] == "ready"
        and not memory_entries(dump)))
    files = rest_ok(app, "/api/memory")["builtin_files"]
    expect(files == {"memory": 0, "user": 0}, f"GET /api/memory after reset: {files}")
    expect(rest_ok(app, "/api/learning/graph")["nodes"] == [], "the learning graph still has memory nodes")


# --------------------------------------------------------------------------- logs

def log_lines(dump: dict) -> list:
    return page_state(dump, "logs")["lines"]["value"]


def logs_applied(dump: dict, key: str, value: str) -> bool:
    page = page_state(dump, "logs")
    return page["applied"][key] == value and not page["reading"] and page["lines"]["state"] == "ready"


def logs(app: App, ctx: dict) -> None:
    """(q) S13 logs: following shows a prompt's lines, level and text filters narrow, System tab loads"""
    open_page(app, "logs")
    app.wait("the log tail", lambda dump: page_state(dump, "logs")["lines"]["state"] == "ready" and log_lines(dump))
    expect(page_state(app.dump(), "logs")["follow"] is True, "following should be on by default")
    client = app.backend.connect()
    try:
        session = harness.open_session(client)
        expect(not any(session in line for line in log_lines(app.dump())), "the new session is already in the tail")
        started = time.monotonic()
        harness.run_turn(client, session, "hello from the log watcher")
    finally:
        client.close()
    app.wait("the turn's lines to arrive by following", lambda dump: any(session in line for line in log_lines(dump)))
    seen_after = round(time.monotonic() - started, 1)
    app.shot("logs-follow")
    ctx["extra_shots"] = ["logs-follow"]

    everything = len(log_lines(app.dump()))
    app.click("logs.filter.level.warning")
    app.wait("the warning filter applied", lambda dump: logs_applied(dump, "level", "warning"))
    warnings = log_lines(app.dump())
    served = rest_ok(app, "/api/logs?file=agent&lines=500&level=WARNING")
    served_lines = served["lines"] if isinstance(served, dict) else served
    expect(len(warnings) < everything, f"the warning filter kept {len(warnings)} of {everything} lines")
    expect(not any(" INFO " in line or " DEBUG " in line for line in warnings), "INFO lines survive the warning filter")
    expect(abs(len(served_lines) - len(warnings)) <= 2,
           f"the page shows {len(warnings)} warning lines, the gateway {len(served_lines)}")
    app.click("logs.filter.level.all")
    app.wait("all levels again", lambda dump: logs_applied(dump, "level", "all"))

    needle = "conversation turn"
    type_into(app, "logs.filter.text", needle, lambda dump: page_state(dump, "logs")["search"] == needle,
              "the text filter")
    matched = app.wait("only matching lines", lambda dump: (
        not page_state(dump, "logs")["reading"] and log_lines(dump)
        and all(needle in line.lower() for line in log_lines(dump)) and log_lines(dump)))
    expect(any(session in line for line in matched), "the text filter lost the turn's own line")
    app.shot("logs-filter")
    ctx["extra_shots"].append("logs-filter")
    app.click("logs.filter.clear")
    app.wait("the text filter cleared", lambda dump: page_state(dump, "logs")["search"] == "", 10)

    app.click("logs.tab.system")
    app.wait("the System tab", lambda dump: (
        page_state(dump, "logs")["tab"] == "system" and page_state(dump, "logs")["gateway"]["state"] == "ready"
        and page_state(dump, "logs")["usage"]["state"] == "ready"))
    status = rest_ok(app, "/api/status")
    shown = page_state(app.dump(), "logs")["gateway"]["value"]
    expect(shown["version"] == status["version"] and shown["pid"] == status["gateway_pid"],
           f"System shows version {shown['version']} pid {shown['pid']}; /api/status has "
           f"{status.get('version')} / {status.get('gateway_pid')}")
    ctx["detail"] = (f"turn seen {seen_after}s after submit; warning filter {everything} -> {len(warnings)} lines; "
                     f"text filter -> {len(matched)}")


# --------------------------------------------------------------------------- messaging

def pairing(dump: dict) -> dict:
    return page_state(dump, "messaging")["pairing"]["value"]


def messaging(app: App, ctx: dict) -> None:
    """(r) S11 messaging: status header, platform detail, approve a pairing request, restart and reconnect"""
    seed(app, ctx)
    open_page(app, "messaging")
    shown = app.wait("the gateway status", lambda dump: (
        page_state(dump, "messaging")["gateway"]["state"] == "ready"
        and page_state(dump, "messaging")["platforms"]["state"] == "ready"
        and page_state(dump, "messaging")["pairing"]["state"] == "ready"
        and page_state(dump, "messaging")["gateway"]["value"]))
    status = rest_ok(app, "/api/status")
    expect(shown["pid"] == status["gateway_pid"] and shown["version"] == status["version"],
           f"the header shows pid {shown['pid']}, /api/status has {status.get('gateway_pid')}")
    old_pid = shown["pid"]

    type_into(app, "messaging.search", "TELE",
              lambda dump: page_state(dump, "messaging")["query"] == "TELE", "platform filter")
    app.rect("messaging.row.telegram", 10)
    expect("messaging.row.discord" not in app.dump()["hit"], "Discord survived Telegram search")
    app.click("messaging.clear")
    app.wait("platform filter cleared", lambda dump: not page_state(dump, "messaging")["query"])
    app.click("messaging.row.telegram")
    app.wait("the Telegram detail card", lambda dump: page_state(dump, "messaging")["selected"] == "telegram", 10)
    app.rect("messaging.action.check", 10)
    app.shot("messaging-detail")
    ctx["extra_shots"] = ["messaging-detail"]
    app.click("messaging.action.close")
    app.wait("the detail card closed", lambda dump: page_state(dump, "messaging")["selected"] is None, 10)

    if not pairing(app.dump())["pending"]:
        app.click("messaging.action.refresh")
    request = app.wait("the seeded pairing request", lambda dump: pairing(dump)["pending"])[0]
    app.click(f"messaging.action.approve.{request['request_id']}")
    app.wait("the request approved", lambda dump: (
        not pairing(dump)["pending"] and not page_state(dump, "messaging")["approving"]
        and [user["user_id"] for user in pairing(dump)["approved"]] == [request["user_id"]]))
    served = rest_ok(app, "/api/pairing")
    expect(served["pending"] == [] and [user["user_id"] for user in served["approved"]] == [request["user_id"]],
           f"GET /api/pairing after Approve: {served}")
    app.shot("messaging-approved")
    ctx["extra_shots"].append("messaging-approved")

    app.click("messaging.action.restart")
    app.wait("the restart confirmation", lambda dump: page_state(dump, "messaging")["confirm"]["kind"] == "restart", 10)
    app.click("messaging.action.cancel")
    app.wait("the confirmation dismissed", lambda dump: page_state(dump, "messaging")["confirm"] is None, 10)
    expect(rest_ok(app, "/api/status")["gateway_pid"] == old_pid, "Cancel restarted the gateway")
    app.click("messaging.action.restart")
    app.wait("the restart confirmation", lambda dump: page_state(dump, "messaging")["confirm"]["kind"] == "restart", 10)
    started = time.monotonic()
    app.click("messaging.action.confirm")
    app.wait("the connection to drop", lambda dump: dump["state"]["connection"]["state"] != "ready", 60)
    app.wait("the app to reconnect", lambda dump: dump["state"]["connection"]["state"] == "ready", 120)
    seconds = round(time.monotonic() - started, 1)
    app.backend.refresh()
    new_pid = rest_ok(app, "/api/status")["gateway_pid"]
    expect(new_pid != old_pid, f"the gateway pid is still {old_pid} after the restart")
    served = rest_ok(app, "/api/pairing")
    expect([user["user_id"] for user in served["approved"]] == [request["user_id"]],
           "the approval did not survive the restart")
    ctx["detail"] = f"gateway pid {old_pid} -> {new_pid}, reconnected {seconds}s after Confirm"


# `memory` runs after `profiles` on purpose: with a second profile the gateway refuses
# destructive calls that do not name one, which is how most real homes look.
SCENARIOS = {"capabilities": capabilities, "cron": cron, "profiles": profiles, "memory": memory, "logs": logs}
# Restarts the gateway, so it gets a backend of its own.
GATEWAY_SCENARIOS = {"messaging": messaging}
