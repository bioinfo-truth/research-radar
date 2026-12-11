"""Offline checks for SQLite maintenance and the #21 upgrade path."""

import json
import os
import select
import signal
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep, time
from unittest.mock import patch

from .demo import DEMO
from .maintenance import SIDECARS, copy_database, reconcile, status
from .pubmed import BATCH_SIZE, Paper
from .store import SCHEMA_VERSION, Store
from .test_citations import FakeCitations, record
from .test_inbox import Provider
from .triage import VERSION
from .web import page
from .worker import Worker

FIXTURE = {
    "name": "Synthetic exercise and asthma inbox",
    "scope": "Exercise and asthma in patients",
    "criteria": "Human studies",
    "query": '"exercise"[tiab] AND "asthma"[tiab]',
    "start": "2020-01-01",
    "end": "2020-01-15",
}
OLD_ROOT = os.environ.get("RR_TEST_ISSUE21_OLD_ROOT")
CITATIONS_ROOT = os.environ.get("RR_TEST_ISSUE21_CITATIONS_ROOT")
TRIAGE_ROOT = os.environ.get("RR_TEST_ISSUE21_TRIAGE_ROOT")
FIRST = 900_300_000
EXAMPLES = {
    "900300062": ("Exercise for asthma in patients: a randomized trial", "优先阅读", "原始研究", "符合课题概念"),
    "900300063": ("Exercise and asthma: a systematic review", "背景", "综述或汇总", "可作背景阅读"),
    "900300064": ("Asthma outcomes over time", "待核", "类别待核", "题名未覆盖全部课题概念"),
}
NEW_CITATION = "900400000"

SEED_CITATIONS = """
import json
import sys
from inbox.store import Store

store = Store(sys.argv[1])
topic = json.loads(sys.argv[2])
store.save(dict(topic, criteria='First synthetic criteria'))
store.add_seed(dict(pmid='900300000', title='Synthetic tracked seed', direction='Synthetic', reason='Synthetic',
                    tracking=1, tracking_reason='Synthetic tracking'))
store.save(topic)
store.add_seed(dict(pmid='900300001', title='Synthetic untracked seed', direction='Synthetic', reason='Synthetic'))
store.enqueue_citation()
with store.connection(write=True) as db:
    db.execute("INSERT INTO work(title) VALUES ('Synthetic exercise and asthma trial')")
"""

SEED_TRIAGE = """
import json
import sys
from inbox.store import Store

store = Store(sys.argv[1])
topic = json.loads(sys.argv[2])
store.save(dict(topic, criteria='First synthetic criteria'))
with store.connection(write=True) as db:
    db.execute("INSERT INTO work(id,title) VALUES (1,'Synthetic exercise and asthma trial')")
store.refresh_triage(history=True)
store.decide(1, 'included')
store.revise_triage(1, 1, 'priority', 'Synthetic manual review')
store.save(topic)
store.refresh_triage(history=True)
"""

REHEARSE = """
interpreter=$3
failure=$4
launch_log=$5
python3() {
    case "$2:$3:$failure" in
        inbox.maintenance:upgrade:upgrade)
            "$interpreter" -m inbox.maintenance upgrade "$RUN/missing.sqlite3" "$5"
            return
            ;;
        inbox.maintenance:reconcile:reconcile)
            "$interpreter" -c 'import sqlite3, sys; db = sqlite3.connect(sys.argv[1]); db.execute("DELETE FROM triage_result"); db.commit(); db.close()' "$6" || return
            ;;
        inbox:--db:*)
            printf '%s\\n' "$4" >> "$launch_log"
            return
            ;;
    esac
    "$interpreter" "$@"
}
"""

# Run in an archive of 183bb285 using its real Store and migrations.
SEED_OLD = """
import json
import sys
from datetime import date
from inbox.pubmed import BATCH_SIZE, Paper
from inbox.store import Store

store = Store(sys.argv[1])
topic, titles = map(json.loads, sys.argv[2:])

def finish(run, ids, titles):
    store.claim()
    ids = [str(number) for number in ids]
    store.snapshot(run, ids, 'synthetic-search-sha')
    for offset in range(0, len(ids), BATCH_SIZE):
        papers = [Paper(pmid, titles.get(pmid, 'Synthetic article ' + pmid), '2020',
                        '2020-01-01', 'Synthetic journal') for pmid in ids[offset:offset+BATCH_SIZE]]
        store.stage(run, offset, papers, 'synthetic-summary-sha')
    store.complete(run)

store.save(dict(topic, criteria='First synthetic criteria'))
finish(store.enqueue('backfill'), [900300000], {})
store.save(topic)
finish(store.enqueue('backfill'), range(900300000, 900300062), {})
store.decide('900300000', 'included')
store.decide('900300001', 'skipped')
finish(store.enqueue('incremental', today=date(2020, 2, 1)),
       [*range(900300000, 900300008), *range(900300062, 900300065)],
       {'900300000': 'Updated synthetic title', **titles})
with store.connection(write=True) as db:
    db.execute('DELETE FROM discovery WHERE pmid=?', ('900300061',))
"""

SERVE_LOCAL = """
from unittest.mock import patch
from inbox.__main__ import main

with patch('socket.socket.connect', side_effect=AssertionError('outbound connection forbidden')):
    main()
"""

INTERRUPT_DUE_TOPIC = """
import os
import sys
from inbox.pubmed import BATCH_SIZE
from inbox.store import Store
from inbox.test_citations import FakeCitations
from inbox.test_inbox import Provider
from inbox.worker import Worker

store = Store(sys.argv[1])
save = store.stage
def save_then_exit(*args):
    save(*args)
    os._exit(73)
store.stage = save_then_exit
Worker(store, Provider(BATCH_SIZE + 1), 0.01, FakeCitations(), tracking_interval=0).run()
"""


class MaintenanceTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.source = self.directory / "source inbox.sqlite3"
        self.backup = self.directory / "backup.sqlite3"
        self.upgraded = self.directory / "upgrade.sqlite3"
        self.restored = self.directory / "restored.sqlite3"

    def cli(self, command, *paths, success=True):
        result = subprocess.run([sys.executable, "-m", "inbox.maintenance", command, *map(str, paths)],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr)
        return json.loads(result.stdout) if result.stdout else result.stderr

    def test_backup_includes_committed_wal_and_ignores_uncommitted_write(self):
        store = Store(self.source)
        store.save(DEMO)
        with closing(sqlite3.connect(self.source, isolation_level=None)) as writer:
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("UPDATE topic SET name='Committed in WAL'")
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE topic SET name='Uncommitted'")
            self.assertGreater(Path(str(self.source) + "-wal").stat().st_size, 32)
            self.assertEqual(self.cli("backup", self.source, self.backup), {"integrity": "ok"})
            self.assertTrue(reconcile(self.source, self.backup)["matches"])
            self.assertFalse(Path(str(self.backup) + "-wal").exists())
            with closing(sqlite3.connect(self.backup)) as db:
                self.assertEqual(db.execute("SELECT name FROM topic").fetchone()[0], "Committed in WAL")
            writer.rollback()

    def test_invalid_source_and_destination_leave_existing_files_intact(self):
        Store(self.source)
        self.backup.write_bytes(b"existing")
        self.assertIn("already exists", self.cli("backup", self.source, self.backup, success=False))
        self.assertEqual(self.backup.read_bytes(), b"existing")
        sidecar = Path(str(self.upgraded) + "-wal")
        sidecar.touch()
        self.assertIn("sidecar", self.cli("restore", self.source, self.upgraded, success=False))
        self.assertFalse(self.upgraded.exists())
        self.assertIn("unable to open", self.cli("backup", self.upgraded, self.restored, success=False))
        self.assertFalse(self.upgraded.exists())
        self.assertFalse(self.restored.exists())
        self.assertIn("not a database", self.cli("upgrade", self.backup, self.restored, success=False))
        self.assertFalse(self.restored.exists())
        self.assertFalse(list(self.directory.glob(".inbox-maintenance-*")))

    def test_source_sidecars_are_reserved_even_when_absent(self):
        store = Store(self.source)
        store.save(DEMO)
        source_bytes = self.source.read_bytes()
        directory_alias = self.directory / "alias"
        directory_alias.symlink_to(self.directory, target_is_directory=True)
        source_alias = self.directory / "linked.sqlite3"
        source_alias.symlink_to(self.source)
        hard_link = self.directory / "hard-linked.sqlite3"
        hard_link.hardlink_to(self.source)
        for suffix in SIDECARS:
            for source, base in ((self.source, self.source),
                                 (self.source, directory_alias / self.source.name),
                                 (source_alias, self.source), (self.source, source_alias),
                                 (hard_link, self.source)):
                destination = base.with_name(base.name + suffix)
                with self.subTest(source=source.name, destination=str(destination)):
                    self.assertFalse(destination.exists())
                    with patch("inbox.maintenance.source_connection") as open_source:
                        with self.assertRaisesRegex(ValueError, "reserved SQLite sidecar"):
                            copy_database(source, destination)
                        open_source.assert_not_called()
                    self.assertFalse(destination.exists())
            self.assertIn("reserved SQLite sidecar", self.cli(
                "backup", self.source, self.source.with_name(self.source.name + suffix), success=False))
        self.assertEqual(self.source.read_bytes(), source_bytes)
        self.assertFalse(list(self.directory.glob(".inbox-maintenance-*")))
        store.save(dict(DEMO, criteria="Writes still work after rejecting sidecars"))
        self.cli("backup", self.source, self.backup)
        self.assertTrue(self.cli("reconcile", self.source, self.backup)["matches"])

    def test_reconcile_detects_same_count_content_difference(self):
        Store(self.source).save(DEMO)
        copy_database(self.source, self.backup)
        with Store(self.backup).connection(write=True) as db:
            db.execute("UPDATE topic SET criteria='Changed criteria'")
        report = self.cli("reconcile", self.source, self.backup, success=False)
        self.assertFalse(report["matches"])
        self.assertEqual(report["tables"]["topic"],
                         {"before": 1, "after": 1, "removed": 1, "added": 1, "derived_added": 0})

    def test_reconcile_preserves_the_selected_saved_model(self):
        store = Store(self.source)
        store.save(FIXTURE)
        with store.connection(write=True) as db:
            db.execute("INSERT INTO work(title) VALUES ('Exercise and asthma')")
            db.execute("INSERT INTO topic_work(topic_id,work_id) SELECT 1,id FROM work")
            db.executemany(
                """INSERT INTO triage_result
                   SELECT id,1,?,title,identity,?,'direct','primary',?,'{}','','2001-01-01 00:00:00'
                   FROM work""",
                (("local-chat-test:older", "priority", "Synthetic priority"),
                 ("local-chat-test:middle", "review", "Synthetic secondary result"),
                 ("local-chat-test:newer", "background", "Synthetic background")),
            )

        self.cli("backup", self.source, self.backup)
        self.cli("restore", self.backup, self.restored)
        self.assertTrue(self.cli("reconcile", self.source, self.restored)["matches"])
        report = self.cli("upgrade", self.source, self.upgraded)
        self.assertEqual(report["tables"]["triage_result"]["derived_added"], 1)
        self.assertTrue(self.cli("reconcile", "--upgrade", self.source, self.upgraded)["matches"])
        self.assertIn("<strong>背景</strong> · 自动初筛 · Synthetic background",
                      page(Store(self.upgraded), "all", "test", history=True))

        for target, mode in ((self.restored, ()), (self.upgraded, ("--upgrade",))):
            with self.subTest(mode=mode):
                with closing(sqlite3.connect(target)) as db, db:
                    db.execute("UPDATE triage_result SET rowid=rowid+100 WHERE engine!=?", (VERSION,))
                    db.execute("UPDATE triage_result SET rowid=100 WHERE engine='local-chat-test:middle'")
                self.assertTrue(self.cli("reconcile", *mode, self.source, target)["matches"])
                with closing(sqlite3.connect(target)) as db, db:
                    db.execute("UPDATE triage_result SET rowid=rowid+100 WHERE engine='local-chat-test:older'")
                # Use an independent copy for rendering, since the ordinary restore has no rule yet.
                display = self.directory / f"display-{target.name}"
                self.cli("backup", target, display)
                self.assertIn("<strong>优先阅读</strong> · 自动初筛 · Synthetic priority",
                              page(Store(display), "all", "test", history=True))
                report = self.cli("reconcile", *mode, self.source, target, success=False)
                self.assertTrue(report["schema_matches"])
                self.assertEqual(report["tables"]["triage_result"]["removed"], 0)
                self.assertEqual(report["tables"]["triage_result"]["added"], 0)
                self.assertEqual(report["model_selection_changes"], 1)

    def test_resuming_pubmed_keeps_doi_ownership_after_analyze(self):
        store = Store(self.source)
        store.save(FIXTURE)
        run = store.enqueue("backfill")
        store.claim()
        pmids = ("900300001", "900300000")
        doi = "10.1234/synthetic"
        store.snapshot(run, pmids, "synthetic-search")
        store.stage(run, 0, [Paper(pmid, f"Synthetic {pmid}", "2020", "2020-01-01", "Synthetic", doi)
                             for pmid in pmids], "synthetic-batch")
        self.cli("backup", self.source, self.backup)
        self.cli("restore", self.backup, self.restored)
        with closing(sqlite3.connect(self.restored)) as db, db:
            db.execute("ANALYZE")
        self.assertTrue(self.cli("reconcile", self.source, self.restored)["matches"])

        for path in (self.source, self.restored):
            with self.subTest(path=path.name):
                resumed = Store(path)
                self.assertEqual(resumed.claim()["next_offset"], len(pmids))
                resumed.complete(run)
                with resumed.connection() as db:
                    owner = db.execute("""SELECT pmid.value FROM identifier doi JOIN identifier pmid USING(work_id)
                                          WHERE doi.kind='doi' AND pmid.kind='pmid'""").fetchone()[0]
                    self.assertEqual(owner, "900300000")
                    self.assertEqual(db.execute("SELECT count(*) FROM discovery").fetchone()[0], 2)

    def test_upgrade_reconcile_requires_current_schema_even_with_complete_triage(self):
        store = Store(self.source)
        store.save(FIXTURE)
        with store.connection(write=True) as db:
            db.execute("INSERT INTO work(title) VALUES ('Synthetic study')")
            db.execute("INSERT INTO topic_work(topic_id,work_id) SELECT 1,id FROM work")
        store.refresh_triage(history=True)
        self.cli("backup", self.source, self.backup)

        for version in (0, SCHEMA_VERSION - 1, SCHEMA_VERSION):
            with closing(sqlite3.connect(self.backup)) as db, db:
                db.execute(f"PRAGMA user_version={version}")
            expected = version == SCHEMA_VERSION
            for mode in (("--upgrade",), ()):
                with self.subTest(version=version, mode=mode):
                    report = self.cli("reconcile", *mode, self.source, self.backup, success=expected)
                    self.assertEqual(report["matches"], expected)
                    self.assertEqual(report["schema_matches"], expected)
                    self.assertEqual(report["after_user_version"], version)
                    self.assertEqual(report["triage_coverage"]["expected"], 1)
                    self.assertEqual(report["triage_coverage"]["missing"], 0)

        with closing(sqlite3.connect(self.backup)) as db, db:
            db.execute("CREATE INDEX synthetic_index ON work(title)")
        report = self.cli("reconcile", self.source, self.backup, success=False)
        self.assertFalse(report["schema_matches"])
        with closing(sqlite3.connect(self.backup)) as db, db:
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
        self.assertIn("Unsupported inbox database schema", self.cli(
            "reconcile", "--upgrade", self.source, self.backup, success=False))
        with closing(sqlite3.connect(self.backup)) as db, db:
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            db.execute("DROP TABLE triage_result")
        report = self.cli("reconcile", "--upgrade", self.source, self.backup, success=False)
        self.assertFalse(report["schema_matches"])
        self.assertFalse(report["triage_coverage"]["available"])
        self.assertEqual(report["triage_coverage"]["missing"], 1)
        self.assertEqual(report["tables"]["triage_result"]["removed"], 1)

    def test_current_version_requires_complete_structure_in_both_modes(self):
        store = Store(self.source)
        store.save(FIXTURE)
        with store.connection(write=True) as db:
            db.execute("INSERT INTO work(title) VALUES ('Synthetic study')")
            db.execute("INSERT INTO topic_work(topic_id,work_id) SELECT 1,id FROM work")
        store.refresh_triage(history=True)
        for idx, (name, statement) in enumerate((
            ("citation_schedule", "DROP TABLE citation_schedule"),
            ("citation_run", "ALTER TABLE citation_run DROP COLUMN scheduled_at"),
            ("citation_task", "ALTER TABLE citation_task DROP COLUMN tracking_reason"),
            ("run", "ALTER TABLE run DROP COLUMN search_sha"),
            ("one_active_run", "DROP INDEX one_active_run"),
            ("reader_intake", "DROP VIEW reader_intake"),
        )):
            with self.subTest(statement=statement):
                target = self.directory / f"partial-{idx}.sqlite3"
                self.cli("backup", self.source, target)
                with closing(sqlite3.connect(target)) as db, db:
                    if name == "citation_run":
                        db.execute("DROP VIEW reader_intake")
                        db.execute("DROP VIEW reader_first_events")
                    db.execute(statement)
                for before in (self.source, target):
                    for mode in (("--upgrade",), ()):
                        report = self.cli("reconcile", *mode, before, target, success=False)
                        self.assertFalse(report["schema_matches"])
                        self.assertIn(name, report["schema_changes"])
                        self.assertEqual(report["triage_coverage"]["missing"], 0)

    def test_restore_reconcile_rejects_an_extra_current_rule_result(self):
        store = Store(self.source)
        store.save(FIXTURE)
        with store.connection(write=True) as db:
            db.execute("INSERT INTO work(title) VALUES ('Synthetic study')")
            db.execute("INSERT INTO topic_work(topic_id,work_id) SELECT 1,id FROM work")
        self.cli("backup", self.source, self.backup)
        self.cli("restore", self.backup, self.restored)
        self.assertTrue(self.cli("reconcile", self.backup, self.restored)["matches"])

        restored = Store(self.restored)
        restored.refresh_triage(history=True)
        report = self.cli("reconcile", self.backup, self.restored, success=False)
        self.assertFalse(report["matches"])
        self.assertTrue(report["schema_matches"])
        self.assertEqual(report["tables"]["triage_result"],
                         {"before": 0, "after": 1, "removed": 0, "added": 1, "derived_added": 0})
        report = self.cli("reconcile", "--upgrade", self.backup, self.restored)
        self.assertEqual(report["tables"]["triage_result"],
                         {"before": 0, "after": 1, "removed": 0, "added": 0, "derived_added": 1})

        self.cli("backup", self.restored, self.upgraded)
        with closing(sqlite3.connect(self.upgraded)) as db, db:
            db.execute("UPDATE triage_result SET reason='Changed stored reason'")
        report = self.cli("reconcile", "--upgrade", self.restored, self.upgraded, success=False)
        self.assertEqual(report["tables"]["triage_result"],
                         {"before": 1, "after": 1, "removed": 1, "added": 1, "derived_added": 0})

        with restored.connection(write=True) as db:
            db.execute("""INSERT INTO triage_result
                          SELECT work_id,version,'synthetic-other-rule',title,identity,tier,relevance,
                                 category,reason,basis,error,created_at FROM triage_result""")
        report = self.cli("reconcile", "--upgrade", self.backup, self.restored, success=False)
        self.assertEqual(report["tables"]["triage_result"],
                         {"before": 0, "after": 2, "removed": 0, "added": 1, "derived_added": 1})

    def test_upgrade_validates_every_new_rule_payload_field(self):
        store = Store(self.source)
        store.save(FIXTURE)
        with store.connection(write=True) as db:
            db.execute("INSERT INTO work(title) VALUES ('Exercise for asthma in patients: a randomized trial')")
            db.execute("INSERT INTO topic_work(topic_id,work_id) SELECT 1,id FROM work")
        report = self.cli("upgrade", self.source, self.upgraded)
        self.assertEqual(report["tables"]["triage_result"]["derived_added"], 1)
        for column, value in (("tier", "background"), ("relevance", "outside"), ("category", "review"),
                              ("reason", "Changed synthetic reason"), ("basis", "{}"), ("error", "Synthetic error")):
            with self.subTest(column=column):
                with closing(sqlite3.connect(self.upgraded)) as db:
                    with db:
                        original = db.execute(f"SELECT {column} FROM triage_result").fetchone()[0]
                        self.assertNotEqual(original, value)
                        db.execute(f"UPDATE triage_result SET {column}=?", (value,))
                    report = self.cli("reconcile", "--upgrade", self.source, self.upgraded, success=False)
                    self.assertTrue(report["schema_matches"])
                    self.assertEqual(report["triage_coverage"]["missing"], 0)
                    self.assertEqual(report["tables"]["triage_result"],
                                     {"before": 0, "after": 1, "removed": 0, "added": 1, "derived_added": 0})
                    with db:
                        db.execute(f"UPDATE triage_result SET {column}=?", (original,))
        with closing(sqlite3.connect(self.upgraded)) as db, db:
            db.execute("UPDATE triage_result SET created_at='2001-01-01 00:00:00'")
        report = self.cli("reconcile", "--upgrade", self.source, self.upgraded)
        self.assertEqual(report["tables"]["triage_result"]["derived_added"], 1)
        self.cli("backup", self.upgraded, self.backup)
        with closing(sqlite3.connect(self.upgraded)) as db, db:
            db.execute("UPDATE triage_result SET created_at='2002-01-01 00:00:00'")
        report = self.cli("reconcile", "--upgrade", self.backup, self.upgraded, success=False)
        self.assertEqual(report["tables"]["triage_result"],
                         {"before": 1, "after": 1, "removed": 1, "added": 1, "derived_added": 0})

    def test_upgrade_requires_current_rule_keys_and_preserves_history(self):
        store = Store(self.source)
        store.save(FIXTURE)
        with store.connection(write=True) as db:
            db.execute("INSERT INTO work(id,title) VALUES (1,'Exercise and asthma: cohort study')")
            db.execute("INSERT INTO topic_work(topic_id,work_id) SELECT 1,id FROM work")
        store.refresh_triage(history=True)
        store.decide(1, "included")
        store.revise_triage(1, 1, "priority", "Synthetic review")
        store.save(dict(FIXTURE, criteria="Revised synthetic criteria"))
        with store.connection(write=True) as db:
            db.execute("""INSERT INTO triage_result
                          SELECT work_id,2,'historical-rule',title,identity,tier,relevance,category,
                                 reason,basis,error,created_at FROM triage_result WHERE version=1""")
            db.execute("""INSERT INTO triage_result
                          SELECT work_id,2,engine,'Earlier title','review',tier,relevance,category,
                                 reason,basis,error,created_at FROM triage_result WHERE version=1""")

        self.cli("backup", self.source, self.backup)
        self.cli("restore", self.backup, self.restored)
        report = self.cli("reconcile", self.source, self.restored)
        self.assertTrue(report["matches"])
        self.assertEqual(report["triage_coverage"], {"required": False, "available": True, "topic_version": 2,
                                                   "rule_version": VERSION, "expected": 1, "missing": 1})

        report = self.cli("upgrade", self.source, self.upgraded)
        self.assertEqual(report["tables"]["triage_result"],
                         {"before": 3, "after": 4, "removed": 0, "added": 0, "derived_added": 1})
        self.assertEqual(report["triage_coverage"]["missing"], 0)
        self.assertTrue(self.cli("reconcile", "--upgrade", self.source, self.upgraded)["matches"])
        with Store(self.upgraded).connection(write=True) as db:
            db.execute("DELETE FROM triage_result WHERE version=2 AND engine=? AND title!='Earlier title'", (VERSION,))
        report = self.cli("reconcile", "--upgrade", self.source, self.upgraded, success=False)
        self.assertEqual(report["triage_coverage"]["missing"], 1)
        self.assertEqual(report["tables"]["triage_result"]["removed"], 0)
        with Store(self.upgraded).connection(write=True) as db:
            db.execute("UPDATE work SET decision='skipped'")
            db.execute("UPDATE triage_revision SET reason='Tampered review'")
        report = self.cli("reconcile", "--upgrade", self.source, self.upgraded, success=False)
        for table in ("work", "triage_revision"):
            self.assertEqual(report["tables"][table]["removed"], 1)
            self.assertEqual(report["tables"][table]["added"], 1)

    def test_incomplete_upgrade_is_not_published_and_leaves_no_staging_files(self):
        Store(self.source).save(FIXTURE)
        with Store(self.source).connection(write=True) as db:
            db.execute("INSERT INTO work(title) VALUES ('Synthetic book')")
            db.execute("INSERT INTO topic_work(topic_id,work_id) SELECT 1,id FROM work")
        self.cli("backup", self.source, self.backup)
        with patch.object(Store, "refresh_triage"):
            with self.assertRaisesRegex(ValueError, "did not match"):
                copy_database(self.source, self.upgraded, upgrade=True)
        self.assertFalse(self.upgraded.exists())
        self.assertFalse(list(self.directory.glob(".inbox-maintenance-*")))
        self.assertTrue(reconcile(self.source, self.backup)["matches"])

    def test_documented_rehearsal_starts_only_after_upgrade_and_reconcile(self):
        store = Store(self.source)
        store.save(FIXTURE)
        with store.connection(write=True) as db:
            db.execute("INSERT INTO work(title) VALUES ('Synthetic book')")
            db.execute("INSERT INTO topic_work(topic_id,work_id) SELECT 1,id FROM work")
        documentation = Path(__file__).with_name("UPGRADE.md").read_text(encoding="utf-8")
        commands = documentation.split("```bash\n", 1)[1].split("```", 1)[0]
        commands = commands.replace("/path/to/authorized/inbox.sqlite3", '"$1"').replace(
            "/path/to/private/upgrade-work", '"$2"')
        launch_log = self.directory / "launches.txt"
        for scenario, expected in (("upgrade", 1), ("reconcile", 1), ("none", 0)):
            with self.subTest(scenario=scenario):
                existing = set(self.directory.glob("inbox-upgrade.*"))
                result = subprocess.run(["bash", "-c", REHEARSE + commands, "rehearse", str(self.source),
                                         str(self.directory), sys.executable, scenario, str(launch_log)],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, expected, result.stderr)
                run, = set(self.directory.glob("inbox-upgrade.*")) - existing
                if scenario == "upgrade":
                    self.assertIn("upgrade:", result.stderr)
                    self.assertFalse((run / "upgraded.sqlite3").exists())
                elif scenario == "reconcile":
                    self.assertIn('"matches": false', result.stdout)
                    self.assertTrue((run / "upgraded.sqlite3").is_file())
                if expected:
                    self.assertFalse(launch_log.exists())
                else:
                    self.assertEqual(launch_log.read_text().splitlines(), [str(run / "upgraded.sqlite3")])

    @unittest.skipUnless(CITATIONS_ROOT, "set RR_TEST_ISSUE21_CITATIONS_ROOT to the exported #15 merge tree")
    def test_issue15_seed_marking_without_scheduled_tracking(self):
        subprocess.run([sys.executable, "-c", SEED_CITATIONS, str(self.source), json.dumps(FIXTURE)],
                       cwd=CITATIONS_ROOT, check=True, timeout=10)
        before = self.cli("status", self.source)["tracking"]
        self.assertEqual(before, {"seed_marking_supported": True, "schedule_supported": False,
                                  "runtime_enabled": False, "active_version_seed_count": 2,
                                  "tracked_seeds": [{"id": 2, "pmid": "900300000", "doi": None}],
                                  "persisted_schedule": None, "latest_scheduled_run": None})
        report = self.cli("upgrade", self.source, self.upgraded)
        self.assertTrue(report["matches"])
        self.assertEqual(report["before_user_version"], 2)
        self.assertEqual(report["tables"]["triage_result"]["derived_added"], 1)
        self.assertTrue(self.cli("reconcile", "--upgrade", self.source, self.upgraded)["matches"])
        self.assertFalse(self.cli("reconcile", self.source, self.upgraded, success=False)["schema_matches"])
        after = self.cli("status", self.upgraded)["tracking"]
        self.assertEqual(after, dict(before, schedule_supported=True, runtime_enabled=None))
        with closing(sqlite3.connect(self.upgraded)) as db, db:
            db.execute("UPDATE citation_task SET tracking_reason='Unexpected new reason'")
            db.execute("INSERT INTO citation_schedule VALUES (1, 3600, 20)")
        report = self.cli("reconcile", "--upgrade", self.source, self.upgraded, success=False)
        self.assertTrue(report["schema_matches"])
        self.assertGreater(report["tables"]["citation_task"]["removed"], 0)
        self.assertGreater(report["tables"]["citation_task"]["added"], 0)
        self.assertEqual(report["tables"]["citation_schedule"]["added"], 1)

    @unittest.skipUnless(TRIAGE_ROOT, "set RR_TEST_ISSUE21_TRIAGE_ROOT to the exported #17 merge tree")
    def test_issue17_upgrade_preserves_older_triage_and_requires_current_topic(self):
        subprocess.run([sys.executable, "-c", SEED_TRIAGE, str(self.source), json.dumps(FIXTURE)],
                       cwd=TRIAGE_ROOT, check=True, timeout=10)
        self.cli("backup", self.source, self.backup)
        self.assertTrue(self.cli("reconcile", self.source, self.backup)["matches"])
        report = self.cli("reconcile", "--upgrade", self.source, self.backup, success=False)
        self.assertEqual(report["after_user_version"], 3)
        self.assertEqual(report["triage_coverage"]["expected"], 1)
        self.assertEqual(report["triage_coverage"]["missing"], 0)
        self.assertFalse(report["schema_matches"])
        with closing(sqlite3.connect(self.backup)) as db, db:
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        report = self.cli("reconcile", "--upgrade", self.source, self.backup, success=False)
        self.assertEqual(report["after_user_version"], SCHEMA_VERSION)
        self.assertEqual(report["triage_coverage"]["missing"], 0)
        self.assertFalse(report["schema_matches"])
        self.assertIn("citation_schedule", report["schema_changes"])
        with closing(sqlite3.connect(self.backup)) as db, db:
            db.execute("PRAGMA user_version=3")
        report = self.cli("upgrade", self.backup, self.restored)
        self.assertEqual(report["after_user_version"], SCHEMA_VERSION)
        self.assertEqual(report["tables"]["triage_result"]["derived_added"], 0)

        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("DELETE FROM triage_result WHERE version=2")
        report = self.cli("upgrade", self.source, self.upgraded)
        self.assertEqual(report["before_user_version"], 3)
        self.assertEqual(report["tables"]["triage_result"]["derived_added"], 1)
        self.assertTrue(self.cli("reconcile", "--upgrade", self.source, self.upgraded)["matches"])
        with Store(self.upgraded).connection(write=True) as db:
            db.execute("DELETE FROM triage_result WHERE version=2")
        report = self.cli("reconcile", "--upgrade", self.source, self.upgraded, success=False)
        self.assertEqual(report["triage_coverage"]["missing"], 1)
        self.assertEqual(report["tables"]["triage_result"]["removed"], 0)

        with closing(sqlite3.connect(self.source)) as db, db:
            db.executemany(
                """INSERT INTO triage_result
                   SELECT work_id,version,?,title,identity,?,relevance,category,reason,basis,error,created_at
                   FROM triage_result WHERE version=1 AND engine=?""",
                (("local-chat-test:older", "priority", VERSION),
                 ("local-chat-test:newer", "background", VERSION)),
            )
        migrated = self.directory / "issue17-models.sqlite3"
        self.cli("upgrade", self.source, migrated)
        with closing(sqlite3.connect(migrated)) as db, db:
            db.execute("UPDATE triage_result SET rowid=rowid+100 WHERE engine='local-chat-test:older'")
        report = self.cli("reconcile", "--upgrade", self.source, migrated, success=False)
        self.assertEqual(report["model_selection_changes"], 1)

        migrate_schema = Store.migrate_schema

        def migrate_with_reordered_models(db):
            migrate_schema(db)
            with db:
                db.execute("UPDATE triage_result SET rowid=rowid+100 WHERE engine='local-chat-test:older'")

        # The same mistake in both the upgrade and its migration baseline must still fail.
        target = self.directory / "incorrect-migration.sqlite3"
        with patch.object(Store, "migrate_schema", side_effect=migrate_with_reordered_models):
            with self.assertRaisesRegex(ValueError, "migration changed the selected saved model"):
                copy_database(self.source, target, upgrade=True)
        self.assertFalse(target.exists())

    @contextmanager
    def serve(self, root, db, port=0, *, offline):
        command = [sys.executable, "-c", SERVE_LOCAL, "--db", str(db), "--port", str(port)]
        if offline:
            command.append("--offline")
        with subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              text=True) as process:
            try:
                self.assertTrue(select.select([process.stdout], [], [], 5)[0], "inbox did not start")
                line = process.stdout.readline()
                self.assertTrue(line.startswith("Research Radar: http://127.0.0.1:"), line)
                yield int(line.strip().rsplit(":", 1)[1].rstrip("/"))
            finally:
                if process.poll() is None:
                    process.send_signal(signal.SIGINT)
                    process.wait(timeout=5)

    def get(self, port, path="/"):
        with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as client:
            client.request("GET", path)
            response = client.getresponse()
            self.assertEqual(response.status, 200)
            return response.read().decode()

    @unittest.skipUnless(OLD_ROOT, "set RR_TEST_ISSUE21_OLD_ROOT to the exported 183bb285 tree")
    def test_old_inbox_upgrade_restore_and_offline_due_run(self):
        titles = {pmid: example[0] for pmid, example in EXAMPLES.items()}
        subprocess.run([sys.executable, "-c", SEED_OLD, str(self.source), json.dumps(FIXTURE), json.dumps(titles)],
                       cwd=OLD_ROOT, check=True, timeout=10)
        original = self.cli("status", self.source)
        self.assertEqual(original["topic_versions"], [1, 2])
        self.assertEqual(original["works"], 65)
        self.assertEqual(original["decisions"], {"included": 1, "pending": 63, "skipped": 1})
        self.assertEqual(original["latest_run"]["hits"], 11)
        self.assertEqual(original["latest_run"]["fetched"], 11)
        self.assertEqual(original["latest_run"]["new_count"], 3)
        self.assertEqual(original["latest_run"]["changed_count"], 1)
        self.assertEqual(original["checkpoints"], [{"version": 1, "end": "2020-01-16"},
                                                    {"version": 2, "end": "2020-02-01"}])
        self.assertEqual(original["tracking"], {"seed_marking_supported": False, "schedule_supported": False,
                                                "runtime_enabled": False, "active_version_seed_count": 0,
                                                "tracked_seeds": [], "persisted_schedule": None,
                                                "latest_scheduled_run": None})

        with self.serve(OLD_ROOT, self.source, offline=False) as port:
            self.assertIn(FIXTURE["name"], self.get(port))
            self.cli("backup", self.source, self.backup)
        migrate_legacy = Store._migrate_legacy

        def change_legacy_decision(db):
            migrate_legacy(db)
            db.execute("UPDATE work SET decision='pending' WHERE decision='included'")

        with patch.object(Store, "_migrate_legacy", side_effect=change_legacy_decision):
            with self.assertRaisesRegex(ValueError, "changed original PMID records"):
                copy_database(self.backup, self.upgraded, upgrade=True)
        self.assertFalse(self.upgraded.exists())
        report = self.cli("upgrade", self.backup, self.upgraded)
        self.assertTrue(report["matches"])
        self.assertEqual(report["rule_version"], VERSION)
        self.assertEqual(report["tables"]["triage_result"]["derived_added"], 65)
        self.assertTrue(self.cli("reconcile", "--upgrade", self.backup, self.upgraded)["matches"])
        self.assertFalse(self.cli("reconcile", self.backup, self.upgraded, success=False)["schema_matches"])
        partial = self.directory / "partial.sqlite3"
        self.cli("backup", self.upgraded, partial)
        with Store(partial).connection(write=True) as db:
            db.execute("DELETE FROM triage_result WHERE work_id=(SELECT max(id) FROM work)")
        report = self.cli("reconcile", "--upgrade", self.backup, partial, success=False)
        self.assertEqual(report["triage_coverage"]["missing"], 1)
        Store(partial).refresh_triage(history=True)
        with closing(sqlite3.connect(partial)) as db, db:
            db.execute("""UPDATE work SET first_observation_unknown=0
                          WHERE id=(SELECT work_id FROM identifier WHERE kind='pmid' AND value='900300061')""")
        report = self.cli("reconcile", "--upgrade", self.backup, partial, success=False)
        self.assertEqual(report["triage_coverage"]["missing"], 0)
        self.assertEqual(report["tables"]["paper"]["removed"], 1)
        self.assertEqual(report["tables"]["paper"]["added"], 1)
        self.cli("restore", self.backup, self.restored)
        self.assertEqual(self.cli("status", self.restored), original)
        previous = self.source.rename(self.directory / "original.sqlite3")
        self.restored.rename(self.source)
        with self.serve(OLD_ROOT, self.source, port, offline=False) as restored_port:
            self.assertEqual(restored_port, port)
            self.assertIn("Updated synthetic title", self.get(restored_port))
        self.assertTrue(self.cli("reconcile", previous, self.source)["matches"])
        self.source.rename(self.restored)
        self.upgraded.rename(self.source)

        def verify_inbox(url_port):
            self.assertEqual(url_port, port)
            html = self.get(url_port)
            self.assertIn(FIXTURE["name"], html)
            for pmid, (title, tier, category, reason) in EXAMPLES.items():
                article = next(row for row in html.split('<li class="paper">') if f"PMID {pmid}" in row)
                for expected in (title, tier, category, reason, VERSION, "PubMed 检索 · 增量检查"):
                    self.assertIn(expected, article)
                self.assertNotIn("PubMed 回溯", article)
            history = self.get(url_port, "/?scope=history")
            pathless = next(row for row in history.split('<li class="paper">') if "PMID 900300061" in row)
            self.assertIn("发现路径待核", pathless)
            self.assertIn("首次入题 未知", pathless)

        baseline = self.cli("status", self.source)
        self.assertEqual(baseline["tracking"], dict(original["tracking"], seed_marking_supported=True,
                                                    schedule_supported=True, runtime_enabled=None))
        for _ in range(2):
            with self.serve(None, self.source, port, offline=True) as url_port:
                verify_inbox(url_port)
            self.assertEqual(self.cli("status", self.source), baseline)
            self.assertTrue(self.cli("reconcile", "--upgrade", self.backup, self.source)["matches"])

        self.exercise_due_run()
        with self.serve(None, self.source, port, offline=True) as url_port:
            verify_inbox(url_port)
            self.assertIn("PubMed 检索 · 增量检查", self.get(url_port, "/?arrival=topic"))
            self.assertIn("定期跟踪 · Europe PMC · 前向引用", self.get(url_port, "/?arrival=tracking"))

    def exercise_due_run(self):
        store = Store(self.source)
        marked, unmarked = str(FIRST), str(FIRST + 1)
        store.add_seed({"pmid": marked, "title": "Synthetic tracked seed", "direction": "Synthetic",
                        "reason": "Test periodic tracking", "tracking": 1, "tracking_reason": "Test seed"})
        store.add_seed({"pmid": unmarked, "title": "Synthetic untracked seed", "direction": "Synthetic",
                        "reason": "Test filter"})
        interval = 3600
        store.schedule_tracking(interval, now=time() - 2 * interval)
        before = status(self.source)
        self.assertEqual([seed["pmid"] for seed in before["tracking"]["tracked_seeds"]], [marked])
        self.assertTrue(before["tracking"]["schedule_supported"])
        self.assertIsNone(before["tracking"]["runtime_enabled"])
        today_at_start = datetime.now(UTC).date().isoformat()
        child = subprocess.run([sys.executable, "-c", INTERRUPT_DUE_TOPIC, str(self.source)], timeout=10)
        self.assertEqual(child.returncode, 73)
        interrupted = status(self.source)
        self.assertEqual(interrupted["tracking"], before["tracking"])
        self.assertEqual(interrupted["checkpoints"], before["checkpoints"])
        self.assertEqual(interrupted["decisions"], before["decisions"])
        self.assertEqual(interrupted["latest_run"]["state"], "running")
        self.assertEqual(interrupted["latest_run"]["fetched"], BATCH_SIZE)
        self.assertEqual(interrupted["latest_run"]["hits"], BATCH_SIZE + 1)
        self.assertIn(interrupted["latest_run"]["end"], (today_at_start, datetime.now(UTC).date().isoformat()))

        store = Store(self.source)
        topic = Provider(BATCH_SIZE + 1)
        citations = FakeCitations()
        citations.add(marked, "europepmc", "forward", [{
            "total": 1, "records": (record("europepmc", "MED:synthetic", pmid=NEW_CITATION,
                                           title="Exercise and asthma in patients: cohort study"),),
        }])
        worker = Worker(store, topic, 60, citations, tracking_interval=interval)
        thread = Thread(target=worker.run, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 5
            while monotonic() < deadline:
                with store.connection() as db:
                    screened = db.execute("""SELECT count(*) FROM triage_result JOIN identifier USING(work_id)
                                            WHERE engine=? AND kind='pmid' AND value IN (?,?)""",
                                          (VERSION, topic.ids[-1], NEW_CITATION)).fetchone()[0]
                if screened == 2:
                    break
                sleep(0.02)
            else:
                self.fail("due topic and citation candidates were not automatically triaged")
        finally:
            worker.stop.set()
            worker.wake.set()
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual([(endpoint, params["id"]) for endpoint, params in topic.calls],
                         [("esummary.fcgi", topic.ids[-1])])
        self.assertEqual({(source, seed, direction) for source, seed, direction, _ in citations.calls},
                         {("europepmc", marked, "forward"), ("openalex", marked, "forward")})

        after = status(self.source)
        expected_end = interrupted["latest_run"]["end"]
        self.assertEqual(after["checkpoints"][-1], {"version": 2, "end": expected_end})
        self.assertEqual(after["runs"], before["runs"] + 1)
        self.assertEqual(after["latest_run"]["state"], "complete")
        self.assertEqual(after["latest_run"]["new_count"], BATCH_SIZE + 1)
        self.assertEqual(after["latest_run"]["start"], "2020-01-25")
        self.assertEqual(after["decisions"], {"included": 1, "pending": 115, "skipped": 1})
        citation, = store.citation_runs()
        schedule = before["tracking"]["persisted_schedule"]
        self.assertEqual(citation["scheduled_at"],
                         datetime.fromtimestamp(schedule["next_due"], UTC).isoformat(timespec="milliseconds"))
        self.assertEqual(citation["new_count"], 1)
        self.assertEqual(citation["state"], "complete")
        last_tracking = after["tracking"]["latest_scheduled_run"]
        self.assertEqual(last_tracking["scheduled_at"], citation["scheduled_at"])
        self.assertEqual([seed["pmid"] for seed in last_tracking["frozen_seeds"]], [marked])
        _, _, papers, _, paths, _ = store.view("all")
        for pmid, expected in ((topic.ids[-1], ("topic", "pubmed")), (NEW_CITATION, ("tracking", "citation"))):
            paper = next(row for row in papers if row["pmid"] == pmid)
            self.assertEqual((paper["arrival"], paths[paper["id"]][0]["kind"]), expected)
            self.assertEqual(paper["triage"]["auto"]["engine"], VERSION)
        Store(self.source)
        self.assertEqual(status(self.source), after)
        scheduled = self.directory / "scheduled.sqlite3"
        self.cli("backup", self.source, scheduled)
        for mode in (("--upgrade",), ()):
            self.assertTrue(self.cli("reconcile", *mode, self.source, scheduled)["matches"])
        with closing(sqlite3.connect(scheduled)) as db, db:
            db.execute("DELETE FROM citation_schedule")
            db.execute("UPDATE citation_run SET scheduled_at='2001-01-01'")
        for mode in (("--upgrade",), ()):
            report = self.cli("reconcile", *mode, self.source, scheduled, success=False)
            self.assertEqual(report["tables"]["citation_schedule"]["removed"], 1)
            self.assertEqual(report["tables"]["citation_run"]["removed"], 1)
            self.assertEqual(report["tables"]["citation_run"]["added"], 1)
