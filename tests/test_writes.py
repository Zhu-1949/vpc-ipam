"""写入回归：仅在自动回收的隔离数据库中建合成台账。"""

import importlib.util
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch


APP = Path(__file__).resolve().parents[1] / "app.py"
ENDPOINTS = dict(a_ce="192.0.2.1/30", a_pe="192.0.2.2", b_ce="192.0.2.5", b_pe="192.0.2.6/30")


def load_app():
    spec = importlib.util.spec_from_file_location("write_fixture", APP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WriteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, VPC_IPAM_DB=str(Path(tmp.name) / "isolated.db"),
                         VPC_IPAM_HOME=tmp.name, TMPDIR=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.app = load_app()
        self.app.init_db()
        self.a = self.save("vpc", name="A", cidr="10.0.0.3/24")
        self.b = self.save("vpc", name="B", cidr="10.1.0.0/24")
        self.sa = self.save("subnet", vpc_id=self.a, name="S", cidr="10.0.0.125/255.255.255.128")

    def save(self, entity, **payload):
        ok, result = self.app.save_entity(entity, payload)
        self.assertTrue(ok, (entity, result))
        return result

    def reject(self, entity, reason, **payload):
        ok, result = self.app.save_entity(entity, payload)
        self.assertFalse(ok, (entity, payload))
        self.assertTrue(result)
        self.assertIn(reason, result)

    def sql(self, stmt, *params):
        with closing(self.app.db()) as conn, conn:
            return [dict(r) for r in conn.execute(stmt, params)]

    def row(self, table, rid):
        return self.sql("SELECT * FROM " + table + " WHERE id=?", rid)[0]

    def ends(self, lid):
        rows = self.sql("SELECT * FROM devices WHERE link_id=?", lid)
        self.assertEqual(len(rows), 4)
        return {d["cepe"]: d for d in rows}

    def vpn(self):
        return self.save("link", a_vpc_id=self.a, b_vpc_id=self.b, kind="vpn", **ENDPOINTS)

    def test_empty_and_incomplete_payloads(self):
        before = self.app.build_data()
        for entity in self.app.TABLE:
            for data in ({}, {"id": 1}, {"alien": True}):
                with self.subTest(entity=entity, data=data):
                    self.reject(entity, "字段", **data)
        self.reject("vpc", "名称", cidr="10.2.0.0/16")
        self.reject("vpc", "主网段", name="C")
        self.reject("res_pool", "名称", name=" ")
        self.reject("subnet", "网段", vpc_id=self.b)
        self.reject("subnet", "VPC", cidr="10.1.0.0/24")
        self.reject("device", "名称", vpc_id=self.a)
        self.reject("route", "下一跳", vpc_id=self.a, dest_cidr="0.0.0.0/0")
        self.reject("link", "两端", a_vpc_id=self.a)
        self.reject("link", "同一个", a_vpc_id=self.a, b_vpc_id=str(self.a))
        self.reject("vpc", "不存在", id=999, notes="wrong")
        self.reject("vpc", "整数", id=1.2, notes="wrong")
        self.assertEqual(self.app.build_data(), before)

    def test_ipv4_normalization_and_bad_addresses(self):
        self.assertEqual(self.row("vpcs", self.a)["cidr"], "10.0.0.0/24")
        self.assertEqual(self.row("subnets", self.sa)["cidr"], "10.0.0.0/25")
        self.save("vpc", id=self.a, ext_cidr="10.0.1.55/255.255.255.0")
        self.assertEqual(self.row("vpcs", self.a)["ext_cidr"], "10.0.1.0/24")
        self.reject("vpc", "重叠", id=self.a, cidr="10.0.1.55/26")
        sid = self.save("subnet", vpc_id=self.a, cidr="10.0.0.130")
        self.assertEqual(self.row("subnets", sid)["cidr"], "10.0.0.130/32")
        did = self.save("device", name="X", vpc_id=self.a, ip="10.0.0.23/255.255.255.0")
        self.assertEqual(self.row("devices", did)["ip"], "10.0.0.23/24")
        for ip in ("10.0.0.23/33", "junk", "2001:db8::1/64"):
            self.reject("device", "IPv4", id=did, ip=ip)
        self.save("device", id=did, ip="")
        self.assertEqual(self.row("devices", did)["ip"], "")
        self.reject("vpc", "IPv4", name="C", cidr="::/0")
        self.reject("vpc", "IPv4", id=self.a, ext_cidr="2001:db8::/64")
        self.reject("subnet", "IPv4", vpc_id=self.b, cidr="2001:db8::1")
        self.reject("link", "IPv4", kind="vpn", a_vpc_id=self.a, b_vpc_id=self.b, a_ce="::1")
        self.reject("route", "IPv4", vpc_id=self.a, dest_cidr="::/0", next_hop="NVA")
        for hop in ("::1", "2001:db8::1/64", "[2001:db8::1]", "fe80::1%eth0"):
            self.reject("route", "IPv4", vpc_id=self.b, dest_cidr="0.0.0.0/0", next_hop=hop)

    def test_legacy_ipv6_round_trip_and_replacement(self):
        did = self.save("device", vpc_id=self.a, name="X")
        rid = self.save("route", vpc_id=self.a, dest_cidr="0.0.0.0/0", next_hop="gw")
        lid = self.vpn()
        self.sql("UPDATE vpcs SET ext_cidr='2001:DB8::/64' WHERE id=?", self.a)
        self.sql("UPDATE vpcs SET cidr='2001:DB8:2::/64' WHERE id=?", self.b)
        self.sql("UPDATE subnets SET cidr='2001:db8::1/96'")
        self.sql("UPDATE devices SET ip='2001:db8::7/96' WHERE id=? OR cepe='b_pe'", did)
        self.sql("UPDATE routes SET dest_cidr='::/0', next_hop='2001:db8::9'")
        for entity, rid0, key in (("vpc", self.a, "ext_cidr"), ("vpc", self.b, "cidr"),
                                  ("subnet", self.sa, "cidr"), ("device", did, "ip"),
                                  ("route", rid, "dest_cidr"), ("route", rid, "next_hop")):
            with self.subTest(entity=entity, key=key):
                table = self.app.TABLE[entity]
                old = self.row(table, rid0)
                self.save(entity, id=rid0, notes="edit")
                self.save(entity, **dict(old, notes="form"))
                self.reject(entity, "IPv4", id=rid0, **{key: "2001:db8::1234"})
                self.assertEqual(self.row(table, rid0), dict(old, notes="form"))
        self.save("link", id=lid, notes="edit", b_pe="2001:db8::7/96")
        self.assertEqual(self.ends(lid)["b_pe"]["ip"], "2001:db8::7/96")
        self.save("link", id=lid, b_pe="192.0.2.8")
        self.save("vpc", id=self.a, ext_cidr="10.0.2.8/24")
        self.assertEqual(self.row("vpcs", self.a)["ext_cidr"], "10.0.2.0/24")

    def test_route_hop_switch_and_disabled_link_patch(self):
        self.save("subnet", vpc_id=self.b, cidr="10.1.0.0/24")
        lid = self.save("link", name="manual", a_vpc_id=self.a, b_vpc_id=self.b, status="disabled")
        rid = self.save("route", vpc_id=self.a, dest_cidr="10.1.0.63/24", next_hop="10.0.0.1")
        self.assertEqual(self.row("routes", rid)["dest_cidr"], "10.1.0.0/24")
        self.reject("route", "已有", vpc_id=self.a, dest_cidr="10.1.0.0/24", next_hop="NVA")
        self.save("route", id=rid, link_id=str(lid), next_hop="10.0.0.1")
        self.assertEqual(self.row("routes", rid)["next_hop"], "")
        for data in ({"notes": "n"}, {"a_vpc_id": str(self.a), "bandwidth": "2G"}):
            self.save("link", id=lid, **data)
            link = self.row("links", lid)
            self.assertEqual((link["status"], link["name"]), ("disabled", "manual"))
            self.assertEqual(self.app.path_query(self.a, "10.1.0.7")["forward"]["status"], "link_down")
        self.save("vpc", id=self.a, status="offline")
        self.save("vpc", id=self.a, notes="note")
        self.assertEqual(self.row("vpcs", self.a)["status"], "offline")
        self.reject("link", "路由", id=lid, a_vpc_id=self.b, b_vpc_id=self.a)
        self.reject("route", "下一跳", id=rid, link_id=None)
        self.save("route", id=rid, link_id=None, next_hop="NVA", metric="0")
        route = self.row("routes", rid)
        self.assertEqual((route["link_id"], route["next_hop"], route["metric"]), (None, "NVA", 0))
        self.save("route", id=rid, link_id=lid)
        self.assertEqual(self.row("routes", rid)["next_hop"], "")

    def test_subnet_identity_and_historical_network_spellings(self):
        self.reject("subnet", "已有", vpc_id=self.a, name="S", cidr="10.0.0.1/25")
        other = self.save("subnet", vpc_id=self.a, name="S", cidr="10.0.0.128/25")
        self.reject("subnet", "已有", id=other, cidr="10.0.0.20/25")
        self.sql("UPDATE subnets SET cidr='10.0.0.1/255.255.255.128' WHERE id=?", self.sa)
        self.reject("subnet", "已有", vpc_id=self.a, name=" S ", cidr="10.0.0.0/25")
        sid = self.save("subnet", vpc_id=self.a, cidr="10.0.0.0/25")
        self.assertEqual(self.row("subnets", sid)["name"], "")
        self.reject("subnet", "已有", vpc_id=self.a, name="", cidr="10.0.0.0/25")
        self.save("subnet", id=sid, vpc_id=self.b, cidr="10.1.0.0/25")
        self.assertEqual(self.row("subnets", sid)["vpc_id"], self.b)

    def test_device_moves_check_merged_record_and_name(self):
        self.save("device", name="X", vpc_id=self.a)
        did = self.save("device", name="Y", vpc_id=self.a, subnet_id=self.sa)
        original = self.row("devices", did)
        self.reject("device", "同名", id=did, name=" X ")
        self.reject("device", "没有子网", id=did, vpc_id=self.b, subnet_id=None)
        self.reject("subnet", "已有设备", id=self.sa, vpc_id=self.b)
        sb = self.save("subnet", vpc_id=self.b, cidr="10.1.0.0/24")
        self.reject("device", "不属于", id=did, vpc_id=self.b)
        self.reject("device", "不属于", id=did, subnet_id=sb)
        self.reject("device", "不属于", name="wrong", vpc_id=self.a, subnet_id=sb)
        self.save("device", name="Y", vpc_id=self.b)
        self.reject("device", "同名", id=did, vpc_id=self.b, subnet_id=sb)
        self.assertEqual(self.row("devices", did), original)
        self.save("device", id=did, vpc_id=self.b, subnet_id=sb, name="Z")
        self.assertTrue(self.app.delete_entity("subnet", sb)[0])
        self.assertIsNone(self.row("devices", did)["subnet_id"])
        self.assertTrue(self.app.delete_entity("vpc", self.b)[0])
        self.assertFalse(self.sql("SELECT * FROM devices WHERE id=?", did))
        self.assertFalse(self.sql("PRAGMA foreign_key_check"))

    def test_managed_fields_and_user_edits_survive_link_sync(self):
        lid = self.vpn()
        self.reject("device", "互联", name="faked", vpc_id=self.a, link_id=lid, cepe="a_pe")
        for role, end in self.ends(lid).items():
            did = end["id"]
            self.save("device", id=did, name="asset-" + role, notes="rack-" + role,
                      model="model-" + role, status="disabled", dx=4, dy=-5)
            for change in ({"ip": ""}, {"ip": "192.0.2.9"}, {"kind": "switch"}, {"cepe": ""},
                           {"vpc_id": self.b if role[0] == "a" else self.a},
                           {"link_id": None}, {"subnet_id": self.sa}):
                self.reject("device", "互联", id=did, name="changed", **change)
            self.assertFalse(self.app.delete_entity("device", did)[0])
        expected = self.ends(lid)
        self.assertEqual(set(expected), set(ENDPOINTS))
        self.save("link", id=lid, bandwidth="1G")
        self.save("link", id=lid, name="renamed", kind="cn2_1124")
        self.assertEqual(self.ends(lid), expected)
        for i, role in enumerate(ENDPOINTS):
            expected[role]["ip"] = "198.51.100.%s/29" % (i + 1)
            self.save("link", id=lid, **{role: expected[role]["ip"]})
            self.assertEqual(self.ends(lid), expected)
        self.save("link", id=lid, kind="peering")
        self.assertFalse(self.sql("SELECT id FROM devices"))
        self.save("link", id=lid, kind="cloud_dedicated", **ENDPOINTS)
        self.assertEqual(set(self.ends(lid)), set(ENDPOINTS))
        self.assertTrue(self.app.delete_entity("link", lid)[0])
        self.assertFalse(self.sql("SELECT id FROM devices"))

    def test_late_endpoint_failure_rolls_back_entire_link(self):
        self.save("subnet", vpc_id=self.b, cidr="10.1.0.0/24")
        did = self.save("device", name="PE-B-A", vpc_id=self.b)
        self.reject("link", "同名", kind="vpn", a_vpc_id=self.a, b_vpc_id=self.b, **ENDPOINTS)
        self.assertFalse(self.sql("SELECT id FROM links"))
        self.assertEqual(self.sql("SELECT id FROM devices"), [{"id": did}])
        self.save("device", id=did, name="manual")
        lid = self.vpn()
        before = self.ends(lid)
        self.reject("link", "必填", id=lid, notes="partial", a_ce="192.0.2.33", b_pe="")
        self.assertEqual(self.ends(lid), before)
        self.assertEqual(self.row("links", lid)["notes"], "")
        with patch.object(self.app, "_sync_cepe_devices", side_effect=RuntimeError("simulated")):
            with self.assertRaisesRegex(RuntimeError, "simulated"):
                self.app.save_entity("link", {"id": lid, "notes": "failed"})
        self.assertEqual(self.row("links", lid)["notes"], "")
        self.save("link", id=lid, notes="retry")

    def test_endpoint_diagnostics_and_repair(self):
        lid = self.vpn()
        self.sql("DELETE FROM devices WHERE cepe='b_ce'")
        self.sql("UPDATE devices SET vpc_id=?,ip='' WHERE cepe='a_ce'", self.b)
        self.sql("UPDATE devices SET kind='switch',ip='bad' WHERE cepe='b_pe'")
        self.sql("UPDATE devices SET subnet_id=? WHERE cepe='a_pe'", self.sa)
        codes = [i["code"] for i in self.app.build_data()["issues"]]
        for code in ("CEPE_MISSING", "CEPE_WRONG_SIDE", "CEPE_INVALID"):
            self.assertIn(code, codes)
        self.assertEqual(codes.count("CEPE_BAD_IP"), 2)
        self.save("link", id=lid, **ENDPOINTS)
        self.assertFalse([i for i in self.app.build_data()["issues"] if i["code"].startswith("CEPE_")])
        self.sql("UPDATE devices SET cepe='invalid' WHERE cepe='a_ce'")
        self.assertIn("CEPE_INVALID", [i["code"] for i in self.app.build_data()["issues"]])
        self.reject("link", "角色", id=lid, **ENDPOINTS)

    def test_db_unique_indexes_and_duplicate_legacy_data(self):
        self.app.DB_PATH = str(Path(self.app.DB_PATH).with_name("legacy.db"))
        with closing(self.app.db()) as conn, conn:
            conn.executescript(self.app.SCHEMA)
            conn.execute("ALTER TABLE vpcs ADD COLUMN role TEXT NOT NULL DEFAULT 'hub'")
            conn.executemany("INSERT INTO vpcs(name,cidr) VALUES(?,?)",
                             [("A", "10.0.0.0/24"), ("B", "10.1.0.0/24")])
            conn.execute("INSERT INTO subnets(vpc_id,name,cidr) VALUES(1,'S','10.0.0.0/25')")
            conn.execute("INSERT INTO links(a_vpc_id,b_vpc_id,kind) VALUES(1,2,'vpn'),(2,1,'peering')")
            conn.execute("INSERT INTO devices(vpc_id,name,link_id,cepe) VALUES"
                         "(1,'X',1,'a_ce'),(1,' X ',1,'a_ce')")
        self.app.init_db()
        self.assertEqual(len(self.sql("SELECT id FROM devices")), 2)
        self.assertEqual(len(self.sql("SELECT id FROM links")), 2)
        self.assertIn("CEPE_DUPLICATE", [i["code"] for i in self.app.build_data()["issues"]])
        self.reject("link", "已经", a_vpc_id=1, b_vpc_id=2)
        self.reject("device", "同名", vpc_id=1, name="X")
        self.sql("DELETE FROM links WHERE id=2")
        self.reject("link", "重复", id=1, **ENDPOINTS)
        self.sql("DELETE FROM devices WHERE id=2")
        self.app.init_db()
        for stmt in ("INSERT INTO links(a_vpc_id,b_vpc_id) VALUES(2,1)",
                     "INSERT INTO devices(vpc_id,name) VALUES(1,' X ')",
                     "INSERT INTO devices(vpc_id,name,link_id,cepe) VALUES(2,'Y',1,'a_ce')"):
            with self.subTest(stmt=stmt), self.assertRaises(sqlite3.IntegrityError):
                self.sql(stmt)
        self.assertFalse(self.sql("PRAGMA foreign_key_check"))

    def test_begin_immediate_precedes_reads_and_validation(self):
        traces = []
        original = self.app.db

        def traced():
            conn = original()
            trace = []
            traces.append(trace)
            conn.set_trace_callback(trace.append)
            return conn

        with patch.object(self.app, "db", traced):
            self.save("vpc", id=self.a, notes="updated")
            self.reject("vpc", "同名", id=self.b, name="A")
        self.assertEqual(len(traces), 2)
        for trace, end in zip(traces, ("COMMIT", "ROLLBACK")):
            self.assertEqual(trace[0], "BEGIN IMMEDIATE")
            self.assertTrue(any(q.startswith("SELECT") for q in trace))
            self.assertEqual(trace[-1], end)

    def test_races_across_independent_application_locks(self):
        other = load_app()  # 同一 SQLite 文件，独立的 WRITE_LOCK，不能只靠进程内串行化
        self.assertIsNot(other.WRITE_LOCK, self.app.WRITE_LOCK)
        cases = (
            ("link", "已经", dict(a_vpc_id=self.a, b_vpc_id=self.b),
             dict(a_vpc_id=self.b, b_vpc_id=self.a)),
            ("device", "同名", dict(vpc_id=self.a, name="X"), dict(vpc_id=self.a, name="X")),
            ("subnet", "已有", dict(vpc_id=self.b, name="S", cidr="10.1.0.1/24"),
             dict(vpc_id=self.b, name="S", cidr="10.1.0.0/255.255.255.0")),
        )

        def save_at_barrier(app, payload):
            barrier.wait(timeout=10)
            return app.save_entity(entity, payload)

        with ThreadPoolExecutor(max_workers=2) as pool:
            for entity, error, one, two in cases:
                barrier = threading.Barrier(2)
                with self.subTest(entity=entity):
                    a = pool.submit(save_at_barrier, self.app, one)
                    b = pool.submit(save_at_barrier, other, two)
                    results = [a.result(), b.result()]
                    self.assertEqual(sum(ok for ok, _ in results), 1, results)
                    self.assertIn(error, next(msg for ok, msg in results if not ok))
        self.assertEqual(len(self.sql("SELECT id FROM links")), 1)
        self.assertEqual(len(self.sql("SELECT id FROM devices")), 1)
        self.assertEqual(len(self.sql("SELECT id FROM subnets WHERE vpc_id=?", self.b)), 1)
