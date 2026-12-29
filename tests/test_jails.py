"""Offline checks of the exposure boundary. No daemon or live address is required."""

import json
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "status"))
import jail_counts as source
import jail_view as view


def snapshot(rows):
    return view.checked(source.counts(repr(rows).encode("ascii")))


class CountsTest(unittest.TestCase):
    def test_duplicate_sources_and_empty_jails(self):
        sample = snapshot([
            {"demo-ssh": ["192.0.2.10", "2001:db8::1"]},
            {"demo-login": ["::ffff:192.0.2.10"]},
            {"demo-http": []},
        ])
        self.assertEqual(sample, {
            "unique": 2, "jails": {"demo-auth": None, "demo-http": 0,
            "demo-login": 1, "demo-ssh": 2}, "other_jails": 0, "other_bans": 0,
        })
        self.assertTrue(all(n is None for n in snapshot([])["jails"].values()))

    def test_unreviewed_names_are_aggregated(self):
        sample = snapshot([{"private1": ["192.0.2.9"]}, {"private2": ["192.0.2.9"]}])
        self.assertEqual((sample["unique"], sample["other_jails"], sample["other_bans"]), (1, 2, 2))
        for value in ("private", "192.0.2.9"):
            self.assertNotIn(value, json.dumps(sample))

    def test_bad_input_is_never_published(self):
        for value in (b"", b"!", b"{}", b"['demo-ssh']", b"[{'demo-ssh':[]},{'demo-ssh':[]}]",
                      b"[{'demo-ssh':['malformed']}]", b"[{'demo-ssh':[42]}]", b"[{'demo-ssh': 'info'}]"):
            with self.subTest(value=value), self.assertRaises((SyntaxError, ValueError)):
                source.counts(value)
        for patch_ in ({"unique": True}, {"unique": 1}, {"jails": {}},
                       {"other_jails": -1}, {"other_bans": 1}, {"private": "extra"}):
            with self.assertRaises(ValueError):
                view.checked({**snapshot([]), **patch_})

    def test_aggregate_process_writes_only_checked_fields(self):
        with patch.object(source.subprocess, "run") as run, patch.object(source.os, "write") as output:
            run.side_effect = [SimpleNamespace(stdout=b"Server replied: pong\n"),
                               SimpleNamespace(stdout=b"[{'demo-ssh':['192.0.2.1']}]")]
            self.assertEqual(source.main(), 0)
            self.assertEqual([call.args[0][-1] for call in run.call_args_list], ["ping", "banned"])
            fd, data = output.call_args.args
            self.assertEqual(fd, 1)
            self.assertNotIn(b"192.0", data)
            self.assertEqual(view.checked(json.loads(data))["unique"], 1)
            output.reset_mock()
            run.side_effect = [SimpleNamespace(stdout=b"Server replied: pong\n"),
                               SimpleNamespace(stdout=b"sensitive error")]
            self.assertNotEqual(source.main(), 0)
            output.assert_not_called()

    def test_expired_counts_and_failures(self):
        current = [1000]
        with patch.object(view, "query") as read:
            read.side_effect = [snapshot([{"demo-ssh": ["192.0.2.20"]}]), TimeoutError(), snapshot([])]
            cache = view.JailView(read, lambda: current[0])
            self.assertEqual(cache.read()["summary"]["unique"], 1)
            current[0] += view.MAX_AGE - 1
            self.assertEqual(cache.read()["summary"]["unique"], 1)
            current[0] += 1
            self.assertIsNone(cache.read()["summary"])
            self.assertIsNone(cache.read()["summary"])
            current[0] += view.MAX_AGE
            self.assertEqual(cache.read()["summary"]["unique"], 0)
            self.assertEqual(read.call_count, 3)
