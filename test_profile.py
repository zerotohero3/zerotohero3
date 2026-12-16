"""Offline invariants for the artwork and the daily GitHub update."""

import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

import contributions as oss
import render


class ProfileTests(unittest.TestCase):
    @patch.object(oss, "api")
    def test_daily_build_publishes_new_merges_and_applied_patches(self, api):
        sha = "c" * 40
        items = [
            dict(repository_url="https://api.github.com/repos/new/project", number=1,
                 title="Add feature", pull_request=dict(merged_at="2026-12-04")),
            dict(repository_url="https://api.github.com/repos/curl/curl", number=2,
                 title="Apply patch", pull_request=dict(merged_at=None)),
            dict(repository_url="https://api.github.com/repos/new/project", number=3,
                 title="Declined patch", pull_request=dict(merged_at=None)),
        ]
        api.side_effect = [
            dict(incomplete_results=False, total_count=len(items), items=items),
            [dict(event="closed", commit_id=sha, created_at="2026-12-03")],
            {"author": {"login": oss.USER}}, {"default_branch": "main"},
            {"status": "ahead"}, [dict(event="closed", commit_id=None)], [],
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "assets"
            out.mkdir()
            old = dict(repo="curl/curl", number=1, title="First patch", merged="2025", via="merge")
            (out / "oss.json").write_text(json.dumps({"prs": [old]}))
            (root / "README.md").write_text(f"Intro\n{render.START}\n{render.END}\n")
            with patch.object(render, "ROOT", root), patch.object(render, "OUT", out):
                updated = render.build(refresh=True)
                self.assertEqual(updated, render.build())
            self.assertIn("3 contributions to 2 projects", updated)
            self.assertIn("/new/project/pull/1", updated)
            self.assertIn("Add feature", updated)
            self.assertIn(f'applied&nbsp;as&nbsp;<a href="https://github.com/curl/curl/commit/{sha}">{sha[:7]}</a>', updated)
            self.assertLess(updated.index("/curl/curl/pull/2"), updated.index("/curl/curl/pull/1"))
            self.assertNotIn("Declined patch", updated)
            self.assertIn("3 contributions to 2 projects", (out / "upstream.dark.svg").read_text())

    def test_artwork(self):
        for theme in render.THEMES:
            svg = render.hero(theme).svg()
            root = ET.fromstring(svg)
            self.assertIn("precision requires rupture.", root.attrib["aria-label"])
            self.assertIn("prefers-reduced-motion", svg)
            for char in "zh":
                loops = root.findall(f".//{{*}}g[@class='ring-{char}']/{{*}}use")
                self.assertEqual(2 * len(loops), ord(char))
            ids = {element.get("id") for element in root.iter()}
            for use in root.findall(".//{*}use"):
                self.assertIn(use.get("href")[1:], ids)

    def test_readme_round_trip(self):
        prs = json.loads((render.OUT / "oss.json").read_text())["prs"]
        groups = oss.groups(prs)
        source = (render.ROOT / "README.md").read_text()
        alt = render.heading("dark", sum(map(len, groups.values())), len(groups)).title
        updated = render.readme(source, groups, alt)
        self.assertEqual(render.readme(updated, groups, alt), updated)
        for repo, rows in groups.items():
            for pr in rows:
                self.assertEqual(updated.count(f'/{repo}/pull/{pr["number"]}"'), 1)
                if pr["via"] == "commit":
                    self.assertIn(f'/{repo}/commit/{pr["sha"]}"', updated)
        with self.assertRaises(ValueError):
            render.readme("no markers", groups, alt)

    def test_new_title_is_plain_text(self):
        row = dict(repo="example/project", number=23, via="merge", title="\n</p><img src=x> & more")
        line = oss.entry(row)
        self.assertNotIn("<img", line)
        self.assertIn("&lt;img src=x&gt; &amp; more", line)

    @patch.object(oss, "api")
    def test_incomplete_search_fails(self, api):
        api.return_value = dict(incomplete_results=True)
        with self.assertRaises(RuntimeError):
            oss.discover([])

    @patch.object(oss, "pages")
    def test_archive_survives_search_gaps_and_mirrors(self, pages):
        repo = oss.MIRRORS[0]
        old = dict(repo="other/lib", number=1, title="older", merged="2025", via="merge")
        commit = dict(sha="a"*40, commit=dict(message="Patch (#3)", committer=dict(date="2026")))
        pages.side_effect = [[], [commit]]
        saved = oss.discover([old])
        self.assertEqual(saved[0]["via"], "commit")
        self.assertIn(old, saved)
        pr = dict(repository_url=f"https://api.github.com/repos/{repo}", title="Patch",
                  number=3, pull_request=dict(merged_at="2026"))
        closed = dict(pr, pull_request=dict(merged_at=None))
        pages.side_effect = [[closed], [], [commit]]
        self.assertEqual(oss.discover([old]), saved)
        pages.side_effect = [[pr], [commit]]
        refreshed = oss.discover(saved)
        self.assertEqual(len(refreshed), 2)
        self.assertEqual(refreshed[0]["via"], "merge")

    @patch.object(oss, "api")
    def test_closed_alone_does_not_count(self, api):
        event = dict(event="closed", commit_id="a"*40, created_at="2026")
        api.side_effect = [[event], {"author": {"login": "someone-else"}}]
        self.assertIsNone(oss.landed("example/lib", 1))
        api.side_effect = [[event], {"author": {"login": oss.USER}}, {"default_branch": "main"},
                           {"status": "diverged"}]
        self.assertIsNone(oss.landed("example/lib", 1))
