import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from common import PROTOCOL, audit, events, require
from store import canonical_json, connect

CASES = PROTOCOL["notification"]["cases"]
URL = "http://notification:8080/send"


def init_outbox():
    with connect() as conn:
        for name, case in CASES.items():
            conn.execute("INSERT INTO m2.outbox(name,supports_key,message_key) VALUES (%s,%s,%s)",
                         (name, case["supports_key"], f"fixture-{name}"))


def receive(name, wire_key):
    case = CASES[name]
    require(wire_key == (f"fixture-{name}" if case["supports_key"] else None), "wrong notification envelope")
    with connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"receiver/{name}",))
        attempt = conn.execute("SELECT count(*)+1 AS next FROM m2.receiver_attempt WHERE name=%s", (name,)).fetchone()["next"]
        payload = {"name": name, "wire_key": wire_key}
        if attempt == 1 and case["fault"] == "reject":
            outcome = "explicit_reject"
            status = 503
            payload["outcome"] = "rejected_before_acceptance"
        else:
            previous = None
            if wire_key is not None:
                previous = conn.execute(
                    "SELECT receipt FROM m2.receiver_delivery WHERE name=%s AND wire_key=%s", (name, wire_key),
                ).fetchone()
            if previous:
                receipt = previous["receipt"]
                outcome = "duplicate_acknowledged"
            else:
                receipt = f"accepted-{name}-{attempt}"
                conn.execute("INSERT INTO m2.receiver_delivery VALUES (%s,%s,%s)", (name, receipt, wire_key))
                outcome = "accepted_response_lost" if attempt == 1 and case["fault"] == "ack_lost" else "accepted"
            status = None if outcome == "accepted_response_lost" else 200
            payload.update(outcome="accepted", receipt=receipt)
        conn.execute("INSERT INTO m2.receiver_attempt VALUES (%s,%s,%s,%s)", (name, attempt, outcome, wire_key))
    return status, payload


class Receiver(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            self.reply(200, {"healthy": True})
        else:
            self.reply(404, {})

    def do_POST(self):
        if self.path != "/send":
            self.reply(404, {})
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        status, response = receive(request["name"], self.headers.get("Idempotency-Key"))
        if status is None:
            self.close_connection = True
            return
        self.reply(status, response)

    def reply(self, status, payload):
        body = canonical_json(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def serve():
    ThreadingHTTPServer(("0.0.0.0", 8080), Receiver).serve_forever()


def transport(name, wire_key):
    headers = {"Content-Type": "application/json"}
    if wire_key is not None:
        headers["Idempotency-Key"] = wire_key
    request = Request(URL, data=canonical_json({"name": name}), headers=headers)
    try:
        try:
            with urlopen(request, timeout=3) as response:
                status, body = response.status, json.load(response)
        except HTTPError as error:
            with error:
                status, body = error.code, json.load(error)
    except (OSError, URLError, ValueError):
        return "unconfirmed", None
    if not isinstance(body, dict) or body.get("name") != name or body.get("wire_key") != wire_key:
        return "unconfirmed", None
    if status == 503 and body.get("outcome") == "rejected_before_acceptance":
        return "rejected", None
    receipt = body.get("receipt")
    if status == 200 and body.get("outcome") == "accepted" and isinstance(receipt, str) and receipt:
        return "acknowledged", receipt
    return "unconfirmed", None


def dispatch(name):
    with connect(autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (f"dispatcher/{name}",))
        with conn.transaction():
            row = conn.execute("SELECT * FROM m2.outbox WHERE name=%s FOR UPDATE", (name,)).fetchone()
            if row["state"] == "delivered" or (row["state"] == "pending_confirmation" and not row["supports_key"]):
                return
            attempt = conn.execute("SELECT count(*)+1 AS next FROM m2.send_attempt WHERE name=%s", (name,)).fetchone()["next"]
            require(attempt <= 3, "fixture retry budget exhausted")
            conn.execute("INSERT INTO m2.send_attempt VALUES (%s,%s,'unconfirmed',NULL)", (name, attempt))
            conn.execute("UPDATE m2.outbox SET state='pending_confirmation' WHERE name=%s", (name,))
            audit(conn, "sender", "attempt", name, {"attempt": attempt})

        classification, receipt = transport(name, row["message_key"] if row["supports_key"] else None)
        new_state = {"unconfirmed": "pending_confirmation", "rejected": "retryable", "acknowledged": "delivered"}[classification]
        with conn.transaction():
            conn.execute("UPDATE m2.send_attempt SET classification=%s,receipt=%s WHERE name=%s AND attempt=%s",
                         (classification, receipt, name, attempt))
            conn.execute("UPDATE m2.outbox SET state=%s,receipt=%s WHERE name=%s", (new_state, receipt, name))
            audit(conn, "sender", classification, name, {"attempt": attempt, "state": new_state, "receipt": receipt})


def dispatch_round():
    for name in CASES:
        dispatch(name)


def snapshot():
    with connect() as conn:
        conn.read_only = True
        report = {}
        for item in conn.execute("SELECT name,state,receipt FROM m2.outbox ORDER BY name"):
            name = item.pop("name")
            item["sender_attempts"] = conn.execute(
                "SELECT attempt,classification,receipt FROM m2.send_attempt WHERE name=%s ORDER BY attempt", (name,),
            ).fetchall()
            item["receiver_attempts"] = conn.execute(
                "SELECT attempt,outcome,wire_key FROM m2.receiver_attempt WHERE name=%s ORDER BY attempt", (name,),
            ).fetchall()
            item["receiver_deliveries"] = conn.execute(
                "SELECT receipt,wire_key FROM m2.receiver_delivery WHERE name=%s ORDER BY receipt", (name,),
            ).fetchall()
            report[name] = item
    return report


def verify_first(report):
    for name, case in CASES.items():
        row = report[name]
        reject = case["fault"] == "reject"
        require(row["state"] == ("retryable" if reject else "pending_confirmation"), f"incorrect sender knowledge for {name}")
        require(row["receipt"] is None and len(row["sender_attempts"]) == len(row["receiver_attempts"]) == 1,
                f"premature receipt or wrong attempt count for {name}")
        require(len(row["receiver_deliveries"]) == int(not reject), f"first logical deliveries wrong for {name}")
        require(row["receiver_attempts"][0]["outcome"] == ("explicit_reject" if reject else "accepted_response_lost"),
                f"the intended HTTP fault did not occur for {name}")


def verify_final(report):
    for name, case in CASES.items():
        row = report[name]
        require(row["state"] == case["sender_final"], f"sender terminal state wrong for {name}")
        require(len(row["sender_attempts"]) == len(row["receiver_attempts"]) == case["attempts"], f"retry count wrong for {name}")
        require(len(row["receiver_deliveries"]) == case["deliveries"], f"duplicate or missing effect for {name}")
        key = f"fixture-{name}" if case["supports_key"] else None
        require(all(entry["wire_key"] == key for entry in row["receiver_attempts"]), f"idempotency envelope changed for {name}")
        if case["sender_final"] == "delivered":
            require(row["receipt"] == row["receiver_deliveries"][0]["receipt"], f"confirmation does not match receiver for {name}")
        else:
            require(row["receipt"] is None, f"unknown result was marked as delivered for {name}")
    require(report["lost_key"]["receiver_attempts"][-1]["outcome"] == "duplicate_acknowledged", "idempotency retry was not observed")
    return events("sender")
