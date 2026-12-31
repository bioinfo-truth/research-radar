"""Check the guest export without opening a socket."""
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from .guest import build


class GuestExport(unittest.TestCase):
    def test_reproducible_public_files(self):
        with TemporaryDirectory() as directory:
            a, b = (Path(directory) / name for name in ("first", "second"))
            build(a)
            build(b)
            for folder in (a, b):
                self.assertEqual({p.name for p in folder.iterdir()},
                                 {"index.html", "style.css", "theme.js", "guest.js"})
            for path in a.iterdir():
                self.assertEqual(path.read_bytes(), (b / path.name).read_bytes())
                self.assertNotRegex(path.read_text(encoding="utf-8"),
                                    r"(?i)https?://|localhost|/subscriptions|/home/|csrf|token|@import|url\(")
            html = (a / "index.html").read_text(encoding="utf-8")
            self.assertIn("default-src 'none'", html)
            self.assertIn("form-action 'none'", html)
            for field in ("create-topic", "topic-name", "topic-query", "topic-start", "topic-end", "save-topic"):
                self.assertEqual(html.count(f'id="{field}"'), 1)
            for url in re.findall(r'(?:href|src)="([^"]+)"', html):
                if not url.startswith("#"):
                    self.assertIn(url, ("style.css", "theme.js", "guest.js"))
                elif url != "#":
                    self.assertEqual(html.count(f'<template id="{url[1:]}">'), 1)

    def test_refuses_existing_directory(self):
        with TemporaryDirectory() as directory:
            with self.assertRaises(FileExistsError):
                build(Path(directory))
