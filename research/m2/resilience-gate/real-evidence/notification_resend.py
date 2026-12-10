"""Real Resend notification check: one logical message, one send, delivery proven.

The local receiver in notification.py is a fixture and cannot produce a provider
message id or a delivery event. This entry talks to api.resend.com with a test
identity and a synthetic body, retries once with the same Idempotency-Key and
the same bytes, and then reads the message back to separate acceptance from
delivery.

    python3 notification_resend.py --check
    python3 notification_resend.py --run --out receipt.json

--check reads configuration only and sends nothing. --run requires
RESEND_API_KEY and refuses any recipient outside the approved test addresses.
Exit codes: 0 delivered, 2 accepted but not delivered, 3 configuration blocked,
4 unexpected provider or transport failure.
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

API = "https://api.resend.com/emails"
ALLOWED = re.compile(r"^delivered(\+[a-z0-9-]+)?@resend\.dev$")
DEFAULTS = {"from": "Research Radar <onboarding@resend.dev>",
            "to": "delivered+rr-m2@resend.dev"}
IDEMPOTENCY_KEY = "rr-m2-notification-20261210"
SUBJECT = "Research Radar M2 notification check (synthetic)"
BODY = ("Synthetic message for the M2 notification check. No personal data, no links, "
        "no tracking. Safe to ignore.")
POLL_SECONDS = 20
POLL_ATTEMPTS = 6


def utc():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def digest(value):
    return sha256(value).hexdigest()


def configuration():
    return {"api_key": os.getenv("RESEND_API_KEY", ""),
            "sender": os.getenv("RESEND_FROM", DEFAULTS["from"]),
            "recipient": os.getenv("RESEND_TO", DEFAULTS["to"]),
            "webhook_secret": os.getenv("RESEND_WEBHOOK_SECRET", "")}


def check(config):
    problems = []
    if not config["api_key"]:
        problems.append("RESEND_API_KEY is not set")
    elif not config["api_key"].startswith("re_"):
        problems.append("RESEND_API_KEY does not look like a Resend key")
    if not ALLOWED.match(config["recipient"]):
        problems.append("RESEND_TO is not an approved test address")
    return problems


def payload(config):
    return json.dumps({"from": config["sender"], "to": [config["recipient"]],
                       "subject": SUBJECT, "text": BODY,
                       "headers": {"X-RR-Entity": "m2-notification",
                                   "X-RR-Run": IDEMPOTENCY_KEY}},
                      ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


class Transport:
    def post(self, body, key):
        request = urllib.request.Request(
            API, data=body, method="POST",
            headers={"Authorization": f"Bearer {os.environ['RESEND_API_KEY']}",
                     "Content-Type": "application/json", "Idempotency-Key": key})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")
        except (urllib.error.URLError, TimeoutError) as error:
            return None, {"error": type(error).__name__}

    def status(self, email_id):
        request = urllib.request.Request(
            f"{API}/{email_id}", headers={"Authorization": f"Bearer {os.environ['RESEND_API_KEY']}"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")


def run(config, transport, out_path):
    body = payload(config)
    receipt = {"idempotency_key": IDEMPOTENCY_KEY, "payload_sha256": digest(body),
               "sender": config["sender"], "recipient": config["recipient"],
               "attempts": [], "accepted_ids": [], "delivery": None, "verdict": "pending"}
    for attempt in (1, 2):
        started = utc()
        status, response = transport.post(body, IDEMPOTENCY_KEY)
        receipt["attempts"].append({"attempt": attempt, "utc": started, "status": status,
                                    "response": {k: response.get(k) for k in ("id", "error", "message")}})
        email_id = response.get("id")
        if email_id and email_id not in receipt["accepted_ids"]:
            receipt["accepted_ids"].append(email_id)
        if status == 200 and email_id:
            break
        if attempt == 1 and status in (None, 429, 500, 502, 503, 504):
            time.sleep(5)
            continue
        break
    if len(receipt["accepted_ids"]) > 1:
        receipt["verdict"] = "failed_multiple_accepts"
    elif not receipt["accepted_ids"]:
        receipt["verdict"] = "rejected"
    else:
        email_id = receipt["accepted_ids"][0]
        for _ in range(POLL_ATTEMPTS):
            status, payload_status = transport.status(email_id)
            last = payload_status.get("last_event")
            receipt["delivery"] = {"email_id": email_id, "status": status, "last_event": last, "utc": utc()}
            if last == "delivered":
                receipt["verdict"] = "delivered"
                break
            if last in ("bounced", "complained", "failed"):
                receipt["verdict"] = f"failed_{last}"
                break
            time.sleep(POLL_SECONDS)
        else:
            receipt["verdict"] = "accepted_not_delivered"
    Path(out_path).write_text(json.dumps(receipt, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    return receipt


class FakeTransport:
    """Offline self-test: the server deduplicates by key and reports delivery."""

    def __init__(self):
        self.messages = {}
        self.by_key = {}
        self.fail_first = True

    def post(self, body, key):
        if self.fail_first:
            self.fail_first = False
            return None, {"error": "TimeoutError"}
        key_hash = digest(body + key.encode())
        if key_hash in self.by_key:
            return 200, {"id": self.by_key[key_hash]}
        email_id = f"fake-{len(self.messages) + 1}"
        self.messages[email_id] = body
        self.by_key[key_hash] = email_id
        return 200, {"id": email_id}

    def status(self, email_id):
        return 200, {"id": email_id, "last_event": "delivered"}


def self_test():
    config = {"api_key": "re_test", "sender": DEFAULTS["from"],
              "recipient": DEFAULTS["to"], "webhook_secret": ""}
    receipt = run(config, FakeTransport(), "/tmp/self-test-receipt.json")
    assert receipt["verdict"] == "delivered", receipt
    assert len(receipt["accepted_ids"]) == 1, receipt
    assert len(receipt["attempts"]) == 2, receipt
    assert receipt["attempts"][0]["status"] is None and receipt["attempts"][1]["status"] == 200
    assert "re_test" not in json.dumps(receipt), "secret leaked into receipt"
    print(json.dumps({"self_test": "passed", "attempts": len(receipt["attempts"]),
                      "accepted_ids": len(receipt["accepted_ids"]), "verdict": receipt["verdict"]}))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--out", default="notification-live-receipt.json")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    config = configuration()
    problems = check(config)
    if args.check:
        print(json.dumps({"configured": not problems, "problems": problems,
                          "sender": config["sender"], "recipient": config["recipient"],
                          "has_webhook_secret": bool(config["webhook_secret"]),
                          "sends_attempted": 0}, ensure_ascii=False, indent=1))
        return 0 if not problems else 3
    if not args.run:
        raise SystemExit("choose --check, --run or --self-test")
    if problems:
        print(json.dumps({"blocked": problems, "sends_attempted": 0}, ensure_ascii=False, indent=1))
        return 3
    receipt = run(config, Transport(), args.out)
    print(json.dumps(receipt, ensure_ascii=False, indent=1, sort_keys=True))
    if receipt["verdict"] == "delivered":
        return 0
    if receipt["verdict"] in ("accepted_not_delivered", "pending"):
        return 2
    return 4


if __name__ == "__main__":
    sys.exit(main())
