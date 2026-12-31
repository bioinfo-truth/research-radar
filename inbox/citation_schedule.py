"""Read the project-bound systemd user timer for a single forward-citation seed."""

import json
import re
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import file_digest
from pathlib import Path
from zoneinfo import ZoneInfo

BUS = "org.freedesktop.systemd1"
RUNTIME = "org.freedesktop.DBus.Properties"
MANAGER = "/org/freedesktop/systemd1"
UNIT_STARTING = "7d4958e842da4a758f6c1cdc7b36dcc5"
DAILY = re.compile(r"\*-\*-\* ((?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]) ([\w/+\-]+)")
READ_ERRORS = (AttributeError, RuntimeError, OSError, ValueError, LookupError, TypeError, OverflowError, subprocess.SubprocessError)


def read_command(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=1).stdout


def bus_call(path, interface, method, *args):
    return json.loads(read_command("busctl", "--user", "--json=short", "--auto-start=no",
                                   "call", BUS, path, interface, method, *args))["data"][0]


def unit_path(name):
    return bus_call(MANAGER, BUS + ".Manager", "GetUnit", "s", name)


def properties(path, interface):
    return {key: value["data"] for key, value in
            bus_call(path, RUNTIME, "GetAll", "s", BUS + "." + interface).items()}


def matches_unit(unit, expected):
    """Require the canonical name and an independent, well-formed name list."""
    names = unit["Names"]
    return (unit["Id"] == expected and isinstance(names, list)
            and all(isinstance(name, str) for name in names) and expected in names
            and unit["NeedDaemonReload"] is False)


@dataclass(frozen=True)
class NaturalRun:
    run_id: int
    started_at: int
    logged_at: int


def natural_receipt(service, trigger, monotonic_trigger):
    """Correlate the timer trigger, service start, and a newly queued round in one invocation."""
    second = trigger // 1_000_000
    output = read_command(
        "journalctl", "--user", "--user-unit", service, "--no-pager", "--output=json",
        "--output-fields=MESSAGE,MESSAGE_ID,USER_INVOCATION_ID,_SYSTEMD_INVOCATION_ID,_SYSTEMD_USER_UNIT",
        "--since", f"@{second - 10}", "--until", f"@{second + 120}", "--lines=64",
    )
    events = [json.loads(line) for line in output.splitlines()]
    if len(events) >= 64:
        return None
    starts = [entry for entry in events if entry.get("MESSAGE_ID") == UNIT_STARTING]
    if len(starts) != 1:
        return None
    start = starts[0]
    started = int(start["__REALTIME_TIMESTAMP"])
    invocation = start.get("USER_INVOCATION_ID", "")
    if (not trigger <= started <= trigger + 10_000_000 or not re.fullmatch(r"[0-9a-f]{32}", invocation)
            or monotonic_trigger and not monotonic_trigger <= int(start["__MONOTONIC_TIMESTAMP"])
            <= monotonic_trigger + 10_000_000):
        return None
    queued = []
    for entry in events:
        if (entry.get("_SYSTEMD_USER_UNIT") != service or entry.get("_SYSTEMD_INVOCATION_ID") != invocation
                or entry["_BOOT_ID"] != start["_BOOT_ID"] or not started <= int(entry["__REALTIME_TIMESTAMP"]) <= trigger + 120_000_000):
            continue
        match = re.fullmatch(r"Queued ([1-9][0-9]{0,18})", str(entry.get("MESSAGE", "")))
        if match and int(match[1]) < 2**63:
            queued.append(NaturalRun(int(match[1]), started // 1_000_000,
                                     int(entry["__REALTIME_TIMESTAMP"]) // 1_000_000))
    return queued[0] if len(queued) == 1 else None


@dataclass(frozen=True)
class ScheduleStatus:
    state: str
    cadence: str = ""
    next_due: datetime | None = None
    last_trigger: int | None = None
    natural_run: NaturalRun | None = None


@dataclass(frozen=True)
class CitationTimer:
    topic_id: int
    pmid: str
    timer: str
    service: str
    runner_sha256: str

    @classmethod
    def parse(cls, topic, pmid, timer, service, runner_sha256):
        if (not re.fullmatch(r"[1-9][0-9]{0,18}", topic) or int(topic) >= 2**63
                or not re.fullmatch(r"[1-9][0-9]*", pmid)
                or not re.fullmatch(r"[a-zA-Z0-9_@.-]+\.timer", timer)
                or not re.fullmatch(r"[a-zA-Z0-9_@.-]+\.service", service)
                or not re.fullmatch(r"[0-9a-f]{64}", runner_sha256)):
            raise ValueError("invalid citation timer binding")
        return cls(int(topic), pmid, timer, service, runner_sha256)

    def service_matches(self, database):
        path = unit_path(self.service)
        unit = properties(path, "Unit")
        service = properties(path, "Service")
        if (not matches_unit(unit, self.service) or unit["LoadState"] != "loaded"
                or unit["UnitFileState"] not in ("static", "enabled", "enabled-runtime", "disabled", "indirect")
                or service["Type"] != "oneshot"
                or service["RootDirectory"] != "" or service["RootImage"] != ""
                or any(service[key] != [] for key in ("EnvironmentFiles", "UnsetEnvironment", "ExecCondition",
                                                      "ExecStartPre", "BindPaths", "BindReadOnlyPaths"))
                or not isinstance(service["Environment"], list)
                or not isinstance(service["ExecStart"], list)):
            return False
        start, = service["ExecStart"]
        executable, argv = start[:2]
        database_vars = [value.removeprefix("RADAR_DB=") for value in service["Environment"]
                         if value.startswith("RADAR_DB=")]
        if (not isinstance(argv, list) or len(argv) != 2 or argv[0] != executable
                or not re.fullmatch(r"python3(?:\.\d+)?", Path(executable).name)
                or len(database_vars) != 1 or not Path(database_vars[0]).is_absolute()
                or Path(database_vars[0]).resolve() != database.resolve()
                or not Path(argv[1]).is_absolute() or not Path(argv[1]).is_file()):
            return False
        with Path(argv[1]).open("rb") as runner:
            return file_digest(runner, "sha256").hexdigest() == self.runner_sha256

    def read(self, database, *, eligible):
        try:
            return self._read(database, eligible)
        except READ_ERRORS:
            return ScheduleStatus("unavailable")

    def _read(self, database, eligible):
        units = bus_call(MANAGER, BUS + ".Manager", "ListUnitsByPatterns", "asas", "0", "1", self.timer)
        if not isinstance(units, list):
            return ScheduleStatus("unavailable")
        if not units:
            file_state = bus_call(MANAGER, BUS + ".Manager", "GetUnitFileState", "s", self.timer)
            return ScheduleStatus("unavailable" if file_state == "bad" else "disabled")
        unit_info, = units
        if unit_info[0] != self.timer:
            return ScheduleStatus("unavailable")
        path = unit_info[6]
        unit = properties(path, "Unit")
        if not matches_unit(unit, self.timer):
            return ScheduleStatus("unavailable")
        if unit["LoadState"] == "masked":
            return ScheduleStatus("disabled")
        if unit["LoadState"] != "loaded":
            return ScheduleStatus("unavailable")
        stopped = unit["ActiveState"] in ("inactive", "deactivating")
        timer = properties(path, "Timer")
        try:
            matched = timer["Unit"] == self.service and self.service_matches(database)
        except READ_ERRORS:
            matched = False
        if not matched:
            return ScheduleStatus("disabled" if stopped else "unavailable")
        trigger = timer["LastTriggerUSec"]
        if not 0 <= trigger <= datetime.now(UTC).timestamp() * 1_000_000:
            trigger = None
        natural = None
        if trigger:
            try:
                natural = natural_receipt(self.service, trigger, timer["LastTriggerUSecMonotonic"])
            except READ_ERRORS:
                pass
        if stopped:
            return ScheduleStatus("disabled", last_trigger=trigger, natural_run=natural)
        if (unit["ActiveState"] != "active" or timer["Result"] != "success"
                or unit["UnitFileState"] not in ("enabled", "enabled-runtime")):
            return ScheduleStatus("unavailable", last_trigger=trigger, natural_run=natural)
        if not eligible:
            return ScheduleStatus("ineligible", last_trigger=trigger, natural_run=natural)

        calendar = timer["TimersCalendar"]
        if (not isinstance(calendar, list) or len(calendar) != 1
                or not isinstance(calendar[0], list) or len(calendar[0]) != 3
                or calendar[0][0] != "OnCalendar" or type(calendar[0][2]) is not int
                or type(timer["NextElapseUSecRealtime"]) is not int
                or timer["TimersMonotonic"] != [] or timer["OnClockChange"] is not False
                or timer["OnTimezoneChange"] is not False):
            return ScheduleStatus("unavailable", last_trigger=trigger, natural_run=natural)
        match = DAILY.fullmatch(calendar[0][1])
        if not match:
            return ScheduleStatus("unavailable", last_trigger=trigger, natural_run=natural)
        clock, tz = match.groups()
        zone = ZoneInfo(tz)
        next_usec = timer["NextElapseUSecRealtime"]
        cadence = f"每日 {clock.removesuffix(':00')}（{tz}）"
        now = datetime.now(UTC)
        next_due = None
        if 0 < next_usec < 2**63:
            next_due = datetime.fromtimestamp(next_usec / 1_000_000, zone)
        if unit["SubState"] != "waiting" or next_due is None or next_due <= now:
            return ScheduleStatus("no_future", cadence, last_trigger=trigger, natural_run=natural)
        # Do not combine a stale calendar with a different future deadline.
        if calendar[0][2] != next_usec or next_due.strftime("%H:%M:%S") != clock:
            return ScheduleStatus("unavailable", last_trigger=trigger, natural_run=natural)
        return ScheduleStatus("active", cadence, next_due, trigger, natural)
