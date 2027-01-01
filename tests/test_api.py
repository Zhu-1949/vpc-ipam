"""Exercise the actual HTTP handler without a listener or a user database."""
import base64
from contextlib import closing
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
from verify_flat import request


class HandlerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = patch.object(app, "DB_PATH", str(Path(tmp.name) / "ledger.db"))
        path.start()
        self.addCleanup(path.stop)
        app.init_db()

    def call(self, path, payload=None, expected=200):
        status, headers, raw = request(app, "/api/" + path, payload)
        self.assertEqual(status, expected, raw[:240])
        self.assertIn("application/json", headers["content-type"])
        self.assertTrue(headers["server"].startswith(app.APP_NAME + "/" + app.VERSION))
        body = json.loads(raw)
        if status >= 400:
            self.assertFalse(body["ok"])
            self.assertTrue(body["error"])
        return body

    def vpc(self, name, cidr):
        return self.call("save", {"entity": "vpc", "data": {"name": name, "cidr": cidr}})["id"]

    def test_reject_invalid_payload_without_writes(self):
        for entity in app.TABLE:
            for invalid in ({}, [], ["name"], {"id": 1}, {"unknown": "x"}):
                with self.subTest(entity=entity, value=invalid):
                    self.call("save", {"entity": entity, "data": invalid}, 400)
        self.call("save", {"entity": ["vpc"], "data": {"name": "v"}}, 400)
        self.call("import", {"entity": "vpc", "text": "name,cidr\na,203.0.113.0/24", "dry_run": "no"}, 400)
        self.vpc("keep", "192.0.2.0/24")
        for invalid in (None, True, 1.1, [1], -1, 2**63):
            self.call("delete", {"entity": "vpc", "id": invalid}, 400)
        data = self.call("data")
        self.assertEqual([v["name"] for v in data["vpcs"]], ["keep"])
        for k in ("links", "devices", "subnets", "routes", "res_pools"):
            self.assertEqual(data[k], [])

    def test_transit_matches_workbook_values(self):
        vid = self.vpc("relay", "203.0.113.0/24")
        for raw, expect in ((True, 1), ("0.0", 0), (1.0, 1), ("否", 0), ("1.0", 1)):
            self.call("save", {"entity": "vpc", "data": {"id": vid, "transit": raw}})
            self.assertEqual(self.call("data")["vpcs"][0]["transit"], expect)
        self.call("save", {"entity": "vpc", "data": {"id": vid, "transit": "unknown"}}, 400)
        self.assertEqual(self.call("data")["vpcs"][0]["transit"], 1)

    def test_layout_acknowledges_only_persisted_nodes(self):
        a = self.vpc("A", "192.0.2.0/24")
        b = self.vpc("B", "198.51.100.0/24")
        live = {"vpc_id": a, "x": 12.25, "y": -3}
        stale = {"vpc_id": b, "x": 5, "y": 6}
        self.call("topo/save", {"positions": {}}, 400)
        initial = self.call("topo/save", {"positions": [live, stale]})
        self.assertEqual(initial["saved_ids"], [a, b])
        self.assertEqual(initial["skipped"], 0)
        self.call("delete", {"entity": "vpc", "id": b})
        for invalid in ([], [None, "x"], [dict(live, x="NaN")], [dict(live, y="inf")], [stale]):
            result = self.call("topo/save", {"positions": invalid}, 400)
            self.assertEqual(result["saved_ids"], [])
            self.assertEqual(result["saved"], 0)
        self.assertEqual(result["skipped_ids"], [b])
        mixed = self.call("topo/save", {"positions": [dict(live, x=4), stale]})
        self.assertEqual(mixed, {"ok": True, "saved": 1, "saved_ids": [a],
                                 "skipped": 1, "skipped_ids": [b]})
        self.assertEqual(self.call("data")["pos"], {str(a): {"x": 4, "y": -3}})
        self.call("topo/reset", {})
        self.assertEqual(self.call("data")["pos"], {})

    def test_upload_limits_count_bytes_before_and_after_transport(self):
        # Test transport independently of CSV parser field-length limits.
        sample = "name,cidr\nalpha,192.0.2.0/24\n"
        boundary = app.MAX_IMPORT_FILE
        self.assertEqual(boundary, 8 * 1024 * 1024)
        with patch.object(app, "decode_text_file", return_value=sample) as decode:
            for size in (6 * 1024 * 1024, boundary, boundary + 1):
                encoded = base64.b64encode(b"x" * size).decode("ascii")
                res = self.call("import_file", {"filename": "测试模板.csv", "entity": "vpc",
                                                 "b64": encoded}, 413 if size > boundary else 200)
                if size <= boundary:
                    self.assertEqual(len(decode.call_args[0][0]), size)
                    self.assertEqual(res["preview"]["inserted"], 1)
                    self.assertEqual(self.call("data")["vpcs"], [])
            self.assertEqual(decode.call_count, 2)

    def test_csv_skips_unneeded_health_calculation(self):
        self.vpc("sample", "198.51.100.0/24")
        with patch.object(app, "analyze", side_effect=AssertionError("unexpected health scan")):
            self.assertIn("sample", app.csv_export("vpcs"))

    def test_legacy_addresses_remain_readable_and_exportable(self):
        vid = self.vpc("old", "192.0.2.0/24")
        legacy = "2001:db8:17::/64"
        self.call("save", {"entity": "vpc", "data": {"id": vid, "ext_cidr": legacy}}, 400)
        with closing(app.db()) as conn, conn:
            conn.execute("UPDATE vpcs SET ext_cidr=? WHERE id=?", (legacy, vid))
            conn.execute("INSERT INTO routes(vpc_id, dest_cidr, next_hop) VALUES(?, ?, ?)",
                         (vid, "198.51.100.0/24", "192.0.2.1"))
            conn.execute("INSERT INTO routes(vpc_id, dest_cidr, next_hop) VALUES(?, ?, ?)",
                         (vid, "::/0", "2001:db8:17::1"))
        app.init_db()
        data = self.call("data")
        self.assertIn("LEGACY_IPV6", {r["code"] for r in data["issues"]})
        self.call("save", {"entity": "vpc", "data": {"id": vid, "notes": "preserve", "ext_cidr": legacy}})
        self.assertEqual(self.call("data")["vpcs"][0]["ext_cidr"], legacy)
        for what, value in (("vpcs", legacy), ("routes", "::/0")):
            status, _, raw = request(app, "/api/export?what=" + what)
            self.assertEqual(status, 200)
            self.assertIn(value, raw.decode("utf-8-sig"))
        for preview in (True, False):
            result = self.call("import", {"entity": "vpc", "dry_run": preview,
                                          "text": "name,cidr\nv6only,2001:db8::/48\n"})
            self.assertEqual(result["inserted"], 0)
            self.assertTrue(result["errors"])
        self.assertEqual(self.call("data")["stats"]["vpcs"], 1)


if __name__ == "__main__":
    unittest.main()
