"""Exercise browser SSO, server-side authorization and Keycloak restart recovery."""
import argparse
import json
import math
import re
import statistics
import subprocess
import time
from urllib.error import URLError
from urllib.request import urlopen
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

PORTAL = "http://localhost:18112"
VIEWER = "http://localhost:18113"
DISCOVERY = "http://localhost:18114/realms/support-sla/.well-known/openid-configuration"
COOKIE_NAMES = re.compile(r"^(support_oidc|support_saml)$")


def ready(seconds=120):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with urlopen(DISCOVERY, timeout=2) as response:
                if response.status == 200:
                    return
        except (URLError, OSError):
            time.sleep(0.5)
    raise RuntimeError("Keycloak did not return its discovery document")


def open_portal(page, role, *, measure=False):
    page.goto(PORTAL)
    page.locator("#username").fill(role)
    page.locator("#password").fill(role + "-local-only")
    start = time.perf_counter()
    page.locator("#kc-login").click()
    expect(page.get_by_role("heading", name="Support Desk", exact=True)).to_be_visible(timeout=15_000)
    expect(page.locator(".identity").get_by_text(role, exact=True)).to_be_visible()
    elapsed = (time.perf_counter() - start) * 1000
    return elapsed if measure else None


def no_password_sso(page, destination, role):
    prompts = []
    def observe(frame):
        if frame == page.main_frame and "/login-actions/authenticate" in frame.url:
            prompts.append(frame.url)
    page.on("framenavigated", observe)
    try:
        page.goto(destination)
        if destination == VIEWER:
            expect(page.get_by_role("heading", name="SLA Viewer")).to_be_visible(timeout=15_000)
            expect(page.get_by_text(f"Signed in as {role} via SAML.", exact=True)).to_be_visible()
        else:
            expect(page.locator(".identity").get_by_text(role, exact=True)).to_be_visible(timeout=15_000)
        assert not prompts and page.locator("#username").count() == 0
    finally:
        page.remove_listener("framenavigated", observe)


def verify_roles(browser, agent_context, agent):
    subject = "SSO verification " + uuid4().hex[:10]
    agent.get_by_label("Subject").fill(subject)
    agent.get_by_role("button", name="Create ticket").click()
    expect(agent.get_by_text("Ticket created.", exact=True)).to_be_visible()
    expect(agent.get_by_text("A supervisor can assign or update this ticket.")).to_be_visible()
    assert agent.get_by_role("button", name="Save changes").count() == 0
    ticket = next(row for row in agent_context.request.get(PORTAL + "/api/tickets").json()["items"]
                  if row["title"] == subject)
    url = PORTAL + "/api/tickets/" + str(ticket["id"])
    payload = {"version": 1, "status": "in_progress", "assignee": "SLA operator"}
    forbidden = agent_context.request.patch(url, headers={"Origin": PORTAL}, data=payload)
    assert forbidden.status == 403
    assert agent_context.request.get(url).json()["version"] == 1

    with browser.new_context() as supervisor_context:
        supervisor = supervisor_context.new_page()
        open_portal(supervisor, "supervisor")
        supervisor.get_by_role("button").filter(has_text=subject).click()
        expect(supervisor.get_by_role("heading", name=subject)).to_be_visible()
        assert supervisor_context.request.patch(url, data=payload).status == 403
        supervisor.get_by_label("Assignee").fill(payload["assignee"])
        supervisor.locator(".detail select").select_option("in_progress")
        supervisor.get_by_role("button", name="Save changes").click()
        expect(supervisor.get_by_text("Changes saved.", exact=True)).to_be_visible()
        saved = supervisor_context.request.get(url).json()
        assert saved["version"] == 2 and saved["assignee"] == payload["assignee"]


def restart_keycloak(compose):
    container = subprocess.check_output(compose + ["ps", "-q", "keycloak"], text=True, timeout=20).strip()
    assert container
    subprocess.run(["docker", "kill", container], check=True, timeout=20, stdout=subprocess.DEVNULL)
    try:
        urlopen(DISCOVERY, timeout=2).close()
    except (URLError, OSError):
        pass
    else:
        raise AssertionError("Keycloak still responded after stopping the process")
    start = time.perf_counter()
    subprocess.run(["docker", "start", container], check=True, timeout=25, stdout=subprocess.DEVNULL)
    ready()
    return start


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default="supportsso")
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--channel")
    args = parser.parse_args()
    if not 3 <= args.samples <= 100:
        parser.error("Use 3 to 100 login samples")
    compose = ["docker", "compose", "-p", args.project, "-f", "compose.yaml", "-f", "compose.sso.yml"]
    ready()
    with sync_playwright() as pw, pw.chromium.launch(channel=args.channel) as browser:
        with browser.new_context() as anonymous:
            assert anonymous.request.get(PORTAL + "/api/tickets").status == 401
            assert anonymous.request.get(VIEWER + "/api/tickets", max_redirects=0).status == 404
        with browser.new_context() as agent_context:
            agent = agent_context.new_page()
            open_portal(agent, "agent")
            no_password_sso(agent_context.new_page(), VIEWER, "agent")
            verify_roles(browser, agent_context, agent)

            recovered_at = restart_keycloak(compose)
            # Keep only the Keycloak login state; prove both app sessions are recreated.
            agent_context.clear_cookies(name=COOKIE_NAMES)
            no_password_sso(agent_context.new_page(), PORTAL, "agent")
            no_password_sso(agent_context.new_page(), VIEWER, "agent")
            recovery = round(time.perf_counter() - recovered_at, 3)

        with browser.new_context() as viewer_context:
            first = viewer_context.new_page()
            first.goto(VIEWER)
            first.locator("#username").fill("agent")
            first.locator("#password").fill("agent-local-only")
            first.locator("#kc-login").click()
            expect(first.get_by_text("Signed in as agent via SAML.", exact=True)).to_be_visible(timeout=15_000)
            assert viewer_context.request.get(PORTAL + "/api/tickets").status == 401
            no_password_sso(viewer_context.new_page(), PORTAL, "agent")

        timings = []
        for _ in range(args.samples):
            with browser.new_context() as sample:
                timings.append(open_portal(sample.new_page(), "agent", measure=True))
        p95 = sorted(timings)[math.ceil(0.95 * len(timings)) - 1]
        print(json.dumps({
            "login_samples": len(timings), "login_p95_ms": round(p95, 2),
            "login_median_ms": round(statistics.median(timings), 2),
            "samples_ms": [round(timing, 2) for timing in timings],
            "oidc_to_saml_sso": True, "saml_to_oidc_sso": True,
            "anonymous_denied": True, "agent_edit_denied": True,
            "supervisor_edit_allowed": True, "missing_origin_denied": True,
            "app_session_isolation": True, "keycloak_restart_sso_recovered": True,
            "recovery_to_both_apps_seconds": recovery,
        }, indent=2))


if __name__ == "__main__":
    main()