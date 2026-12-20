"""Measure visible ticket messaging and verify honest-client recovery in a local browser."""
import argparse
import json
import math
from pathlib import Path
import statistics
import time
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from sso import PORTAL, open_portal, ready


FIELDS = "id ticketId author body createdAt"
SEND = "mutation ($ticket: ID!, $key: ID!, $body: String!) { sendMessage(ticketId: $ticket, requestId: $key, body: $body) { " + FIELDS + " } }"
HISTORY = "query ($ticket: ID!) { messages(ticketId: $ticket, limit: 100) { " + FIELDS + " } }"
SUBSCRIBE = "subscription ($ticket: ID!, $after: ID!) { messageAdded(ticketId: $ticket, after: $after) { " + FIELDS + " } }"


def gql(page, query, variables, origin=PORTAL):
    response = page.request.post(PORTAL + "/graphql", headers={"Origin": origin},
                                 data={"query": query, "variables": variables})
    assert response.ok, (response.status, response.text())
    return response.json()


def send(page, ticket, body, key=None):
    return gql(page, SEND, {"ticket": ticket, "key": key or str(uuid4()), "body": body})


def denied(payload):
    return any(item.get("extensions", {}).get("code") == "FORBIDDEN"
               for item in payload.get("errors", []))


def panel(page, title, *, permitted=True):
    page.reload()
    page.get_by_role("button").filter(has_text=title).click()
    expect(page.get_by_role("heading", name=title, exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="Private messages")).to_be_visible()
    status = "Live connection." if permitted else "You do not have access to this thread."
    expect(page.get_by_text(status, exact=True)).to_be_visible(timeout=8000)
    return page.get_by_role("log", name="Ticket messages")


def subscription_error(page, ticket):
    return page.evaluate("""({ ticket, query }) => new Promise((resolve, reject) => {
      const socket = new WebSocket(location.origin.replace(/^http/, "ws") + "/graphql", "graphql-transport-ws");
      const timeout = setTimeout(() => { socket.close(); reject("subscription timed out"); }, 6000);
      socket.onopen = () => socket.send(JSON.stringify({type: "connection_init"}));
      socket.onmessage = ({data}) => {
        const event = JSON.parse(data);
        if (event.type === "connection_ack") {
          socket.send(JSON.stringify({ id:"no-access", type:"subscribe", payload:{query,variables:{ticket,after:"0"}}}));
        }
        if (event.type === "error" || event.type === "next") {
          clearTimeout(timeout);
          socket.close();
          resolve(event);
        }
      };
    })""", {"ticket": ticket, "query": SUBSCRIBE})


def run(browser, count, axe):
    unique = uuid4().hex[:10]
    title = "Live thread " + unique
    with browser.new_context() as owner_context, browser.new_context() as reader_context, browser.new_context() as observer_context:
        owner = owner_context.new_page()
        reader = reader_context.new_page()
        observer = observer_context.new_page()
        for page in (owner, reader, observer):
            page.set_default_timeout(8000)
        routing = {"blocked": False, "current": None}

        def route(ws):
            if routing["blocked"]:
                ws.close(code=1013, reason="Local offline fixture")
            else:
                ws.connect_to_server()
                routing["current"] = ws

        reader.route_web_socket("**/graphql", route)
        open_portal(owner, "agent")
        open_portal(reader, "supervisor")
        open_portal(observer, "observer")
        owner.get_by_label("Subject").fill(title)
        owner.get_by_role("button", name="Create ticket").click()
        expect(owner.get_by_role("heading", name=title, exact=True)).to_be_visible()
        item = next(row for row in owner.request.get(PORTAL + "/api/tickets").json()["items"] if row["title"] == title)
        ticket = str(item["id"])
        log = panel(reader, title)
        panel(observer, title, permitted=False)

        assert denied(gql(observer, HISTORY, {"ticket": ticket}))
        assert denied(send(observer, ticket, "Denied test message"))
        ws_denied = subscription_error(observer, ticket)
        assert ws_denied["type"] == "error" and denied({"errors": ws_denied["payload"]}), ws_denied
        assert observer.get_by_role("button", name="Send message").count() == 0

        # Assignment permits the reader, and changing it revokes a live subscription.
        patch = PORTAL + "/api/tickets/" + ticket
        updated = reader.request.patch(patch, headers={"Origin": PORTAL},
                                       data={"version": item["version"], "assignee": "observer", "status": "open"})
        assert updated.ok, updated.text()
        assert not gql(observer, HISTORY, {"ticket": ticket}).get("errors")
        panel(observer, title)
        changed = reader.request.patch(patch, headers={"Origin": PORTAL},
                                       data={"version": updated.json()["version"], "assignee": "", "status": "open"})
        assert changed.ok, changed.text()
        expect(observer.get_by_text("You do not have access to this thread.", exact=True)).to_be_visible(timeout=8000)

        # Operate the real composer using the keyboard.
        composer = owner.get_by_role("textbox", name="Message")
        composer.focus()
        owner.keyboard.type("Keyboard fixture " + unique)
        owner.keyboard.press("Tab")
        expect(owner.get_by_role("button", name="Send message")).to_be_focused()
        owner.keyboard.press("Enter")
        expect(log.get_by_text("Keyboard fixture " + unique, exact=True)).to_be_visible()
        expect(owner.get_by_role("log", name="Ticket messages")).to_have_attribute("aria-relevant", "additions")
        owner.add_script_tag(path=str(axe))
        results = owner.evaluate("""async () => (await axe.run({include:[[".thread"]]},
          {runOnly:{type:"tag",values:["wcag2a","wcag2aa","wcag21a","wcag21aa"]}})).violations""")
        assert not results, [violation["id"] for violation in results]

        key = str(uuid4())
        body = "Duplicate fixture " + unique
        repeated = owner.evaluate("""async ({query, variables}) => await Promise.all(
          Array.from({length: 20}, async () => {
            const response = await fetch("/graphql", {method:"POST",headers:{"Content-Type":"application/json"},
                body:JSON.stringify({query,variables})});
            return response.json();
          })
        )""", {"query": SEND, "variables": {"ticket": ticket, "key": key, "body": body}})
        assert len({row["data"]["sendMessage"]["id"] for row in repeated}) == 1
        assert send(owner, ticket, body + " changed", key)["errors"][0]["extensions"]["code"] == "CONFLICT"
        expect(log.get_by_text(body, exact=True)).to_have_count(1)

        timings = []
        for index in range(count):
            label = f"Latency fixture {unique} {index}"
            started = time.perf_counter()
            assert send(owner, ticket, label)["data"]["sendMessage"]["body"] == label
            expect(log.get_by_text(label, exact=True)).to_be_visible(timeout=8000)
            timings.append((time.perf_counter() - started) * 1000)

        routing["blocked"] = True
        routing["current"].close(code=1012, reason="Local recovery fixture")
        expect(reader.get_by_text("Connection lost. Reconnecting…", exact=True)).to_be_visible(timeout=8000)
        backlog = [f"Offline fixture {unique} {index}" for index in range(5)]
        for body in backlog:
            assert send(owner, ticket, body)["data"]["sendMessage"]["body"] == body
        assert log.get_by_text(backlog[-1], exact=True).count() == 0
        started = time.perf_counter()
        routing["blocked"] = False
        expect(log.get_by_text(backlog[-1], exact=True)).to_be_visible(timeout=12_000)
        recovery = round(time.perf_counter() - started, 3)
        for body in backlog:
            expect(log.get_by_text(body, exact=True)).to_have_count(1)
        ids = log.locator("li").evaluate_all("(nodes) => nodes.map(node => node.dataset.messageId)")
        assert ids == sorted(set(ids), key=int), ids
        history = gql(reader, HISTORY, {"ticket": ticket})["data"]["messages"]
        assert len(history) == count + 7, len(history)
        assert [row["body"] for row in history].count("Duplicate fixture " + unique) == 1

    return {
        "delivery_samples": count, "p95_delivery_ms": round(sorted(timings)[math.ceil(count * .95) - 1], 2),
        "median_delivery_ms": round(statistics.median(timings), 2), "delivery_ms": [round(ms, 2) for ms in timings],
        "duplicate_submissions": len(repeated), "unique_messages_from_duplicates": 1,
        "changed_payload_rejected": True, "unauthorized_history_send_and_subscription_denied": True,
        "assignment_granted_access": True, "live_access_revoked": True,
        "messages_recovered": len(backlog), "reconnect_seconds": recovery,
        "keyboard_composer_passed": True, "axe_violations": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=40)
    parser.add_argument("--channel")
    args = parser.parse_args()
    if not 5 <= args.samples <= 65:
        parser.error("Use 5 to 65 delivery samples")
    axe_path = Path("web/node_modules/axe-core/axe.min.js").resolve()
    if not axe_path.is_file():
        parser.error("Run npm ci in web before running the accessibility check")
    ready()
    with sync_playwright() as playwright, playwright.chromium.launch(channel=args.channel) as browser:
        print(json.dumps(run(browser, args.samples, axe_path), indent=2, ensure_ascii=True))