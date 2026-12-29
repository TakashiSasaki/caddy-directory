"""DNS failure modes using local fixtures. Do not alter real DNS for these tests."""

import ipaddress
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dns"))
import dns_status as dns  # noqa: E402

NAME = "www.example.test"
ALIAS = "web.example.test"
GOOD = ipaddress.ip_address("1.1.1.1")
OTHER = ipaddress.ip_address("8.8.8.8")
HIT = dns.Answer("answer", frozenset({GOOD}))
ABSENT = dns.Answer("nodata")
NX = dns.Answer("nxdomain")


def summary(a=HIT, aaaa=ABSENT, alternate=None):
    return dns.summarize(
        {
            "google": {"A": a, "AAAA": aaaa},
            "cloudflare": alternate or {"A": a, "AAAA": aaaa},
        },
        {GOOD},
        [NAME, ALIAS],
    )


def reply(records, code=0):
    return {
        "Question": [{"name": NAME + ".", "type": 1}],
        "TC": False,
        "Status": code,
        "Answer": records,
        "Authority": [{"type": 6}],
    }


def rr(name, kind, data):
    return {"name": name, "type": kind, "data": data}


class DNS(unittest.TestCase):
    def test_ipv4_only(self):
        self.assertEqual(summary()["status"], "match")
        self.assertTrue(summary()["resolved"])
        self.assertEqual(summary()["families"], ["A"])
        self.assertNotIn(str(GOOD), json.dumps(summary()))

    def test_negative_and_partial(self):
        for a, aaaa, status in [
            (NX, NX, "nxdomain"),
            (ABSENT, ABSENT, "nodata"),
            (HIT, NX, "disagree"),
            (HIT, dns.Answer("timeout"), "partial"),
            (dns.Answer("refused"), dns.Answer("servfail"), "unknown"),
        ]:
            self.assertEqual(summary(a, aaaa)["status"], status)
        self.assertFalse(summary(NX, NX)["resolved"])
        self.assertIsNone(summary(alternate={"A": NX, "AAAA": NX})["resolved"])
        self.assertEqual(summary(alternate={"A": NX, "AAAA": NX})["status"], "disagree")

    def test_wrong_and_extra(self):
        bad = dns.Answer("answer", frozenset({OTHER}))
        self.assertEqual(summary(bad)["status"], "different")
        self.assertTrue(summary(bad)["resolved"])
        v6 = dns.Answer("answer", frozenset({ipaddress.ip_address("2001:db8::1")}))
        self.assertEqual(summary(HIT, v6)["status"], "mixed")
        self.assertEqual(
            summary(alternate={"A": bad, "AAAA": ABSENT})["status"], "disagree"
        )

    def test_cname(self):
        chain = [
            rr(NAME, 5, ALIAS + "."),
            rr(ALIAS, 1, str(GOOD)),
            rr("unrelated.example", 1, str(OTHER)),
        ]
        result = dns.parse(reply(chain), NAME, "A")
        self.assertEqual(result.addresses, {GOOD})
        self.assertEqual(result.aliases, (ALIAS,))
        self.assertEqual(result.public({GOOD}, [NAME])["via"], [None])
        self.assertEqual(result.public({GOOD}, [NAME, ALIAS])["via"], [ALIAS])
        with self.assertRaises(ValueError):
            dns.parse(reply([rr(NAME, 5, ALIAS), rr(ALIAS, 5, NAME)]), NAME, "A")
        with self.assertRaises(ValueError):
            dns.parse(reply(chain), ALIAS, "A")
        with self.assertRaises(ValueError):
            dns.parse(reply(chain), NAME, "AAAA")
        self.assertEqual(dns.parse(reply([chain[0]]), NAME, "A").status, "nodata")

    def test_empty_auth_and_failures(self):
        self.assertEqual(dns.parse(reply([], 2), NAME, "A").status, "servfail")
        self.assertEqual(dns.parse(reply([], 3), NAME, "A").status, "nxdomain")
        self.assertEqual(dns.parse(reply([], 5), NAME, "A").status, "refused")
        self.assertEqual(
            dns.parse(dict(reply([]), Authority=[]), NAME, "A").status, "error"
        )
        with self.assertRaises(ValueError):
            dns.parse(dict(reply([]), TC=True), NAME, "A")

    def test_cache(self):
        calls = []

        def load(hosts, expected):
            calls.append(ts)
            return {NAME: summary()}

        conf = {"hosts": [NAME], "expected": [str(GOOD)], "reference_time": 1}
        with tempfile.TemporaryDirectory() as tmp:
            ts = 1000

            def cache():
                return dns.Snapshot(conf, Path(tmp) / "cache", load, lambda: ts)

            s = cache()
            self.assertIsNone(s.read(head=True))
            first = s.read()
            ts += 59
            self.assertEqual(cache().read(force=True), first)
            ts += 1
            self.assertNotEqual(s.read(force=True), first)
            ts += 299
            s.read()
            ts += 1
            s.read()
            self.assertEqual(calls, [1000, 1060, 1360])
            self.assertNotIn(str(GOOD), (Path(tmp) / "cache").read_text())
            for bad in ["host.onion", "example.com", NAME + "?extra=1", "127.0.0.1"]:
                conf["hosts"] = [bad]
                with self.assertRaises(ValueError):
                    cache()


if __name__ == "__main__":
    unittest.main()
