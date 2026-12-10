import json
from pathlib import Path

from psycopg.types.json import Jsonb

from store import connect, digest

PROTOCOL_BYTES = Path(__file__).with_name("protocol.json").read_bytes()
PROTOCOL = json.loads(PROTOCOL_BYTES)
PROTOCOL_SHA = digest(PROTOCOL_BYTES)


def require(value, message):
    if not value:
        raise AssertionError(message)


def audit(conn, component, event, subject, details):
    conn.execute(
        "INSERT INTO m2.audit(component,event,subject,details) VALUES (%s,%s,%s,%s)",
        (component, event, str(subject), Jsonb(details)),
    )


def events(component):
    with connect() as conn:
        conn.read_only = True
        return conn.execute(
            "SELECT event,subject,details FROM m2.audit WHERE component=%s ORDER BY sequence", (component,),
        ).fetchall()
