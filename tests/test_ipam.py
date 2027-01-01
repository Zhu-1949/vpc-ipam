"""地址读取与诊断回归：只用合成数据，导入应用前隔离读写路径。"""
import importlib.util
import ipaddress
import os
import random
import tempfile
import unittest
from contextlib import closing
from itertools import combinations
from pathlib import Path
from unittest.mock import patch


class IpamTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ipam-test-")
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"TMPDIR": tmp.name, "VPC_IPAM_HOME": tmp.name,
                                      "VPC_IPAM_DB": str(Path(tmp.name) / "test.db")})
        env.start()
        self.addCleanup(env.stop)
        path = Path(__file__).resolve().parents[1] / "app.py"
        spec = importlib.util.spec_from_file_location("ipam_test_app", path)
        self.app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.app)
        self.app.init_db()

    def sql(self, script):
        with closing(self.app.db()) as conn, conn:
            conn.executescript(script)

    def test_legacy_ipv6_entities_survive_migration_and_export(self):
        self.sql("""
            ALTER TABLE vpcs ADD COLUMN role TEXT NOT NULL DEFAULT 'spoke';
            INSERT INTO vpcs(id,name,cidr,ext_cidr) VALUES
                (1,'mixed','192.0.2.0/24','2001:db8:1::/64'),
                (2,'old','2001:db8:2::/64',''), (3,'v4','198.51.100.0/24','');
            INSERT INTO subnets(id,vpc_id,name,cidr) VALUES (1,1,'old-sub','2001:db8:1::/80');
            INSERT INTO devices(id,name,vpc_id,subnet_id,ip) VALUES
                (1,'host',1,1,'2001:db8:1::23/80'), (2,'host2',1,1,'2001:db8:1::24');
            INSERT INTO routes(id,vpc_id,dest_cidr,next_hop) VALUES
                (1,1,'::/0','2001:db8:1::1'), (2,3,'0.0.0.0/0','2001:db8:2::1');
        """)
        self.app.init_db()
        with closing(self.app.db()) as conn:
            self.assertNotIn("role", [r["name"] for r in conn.execute("PRAGMA table_info(vpcs)")])
            self.assertFalse(conn.execute("PRAGMA foreign_key_check").fetchall())
        data = self.app.build_data()
        legacy = [(i["entity"], i["ref"]) for i in data["issues"] if i["code"] == "LEGACY_IPV6"]
        self.assertCountEqual(legacy, [("vpc", 1), ("vpc", 2), ("subnet", 1), ("device", 1),
                                       ("device", 2), ("route", 1), ("route", 2)])
        self.assertNotIn("DEVICE_IP_BAD", [i["code"] for i in data["issues"]])
        for table, token in (("vpcs", "2001:db8:1::/64"), ("subnets", "2001:db8:1::/80"),
                             ("devices", "2001:db8:1::23/80"), ("routes", "::/0")):
            self.assertIn(token, self.app.csv_export(table))
        for address in ("::1", "2001:db8:1::/64"):
            result = self.app.ip_query(address)
            self.assertFalse(result["ok"])
            self.assertIn("IPv4", result["error"])
        self.assertTrue(self.app.ip_query("192.0.2.1")["inside"])

    def test_raw_snapshot_skips_analysis_and_does_not_cache(self):
        self.sql("""
            INSERT INTO vpcs(id,name,cidr) VALUES (1,'first','192.0.2.0/24');
            INSERT INTO routes(vpc_id,dest_cidr,next_hop) VALUES (1,'198.51.100.0/24','192.0.2.1');
            UPDATE vpcs SET ext_cidr='2001:db8:1::/64' WHERE id=1;
        """)
        with patch.object(self.app, "analyze", side_effect=AssertionError("unexpected analysis")):
            data = self.app.build_data(include_issues=False)
            self.assertEqual(data["issues"], [])
            self.assertEqual((data["stats"]["errors"], data["stats"]["warns"]), (0, 0))
            self.assertEqual(data["routes"][0]["dest_cidr"], "198.51.100.0/24")
            self.assertEqual(data["vpcs"][0]["ext_cidr"], "2001:db8:1::/64")
        self.sql("UPDATE vpcs SET ext_cidr='', name='renamed'")
        self.assertEqual(self.app.build_data()["vpcs"][0]["name"], "renamed")
        other = Path(self.app.DB_PATH).with_name("other.db")
        with patch.object(self.app, "DB_PATH", str(other)):
            self.app.init_db()
            self.assertEqual(self.app.build_data()["vpcs"], [])
        self.assertEqual(self.app.build_data()["stats"]["routes"], 1)

    def test_old_subnets_normalized_consistently_for_lookup(self):
        self.sql("""
            INSERT INTO vpcs(id,name,cidr) VALUES (1,'a','192.0.2.0/24'), (2,'b','192.0.2.0/24');
            INSERT INTO subnets(id,vpc_id,name,cidr) VALUES
                (1,1,'mask','192.0.2.0/255.255.255.128'), (2,1,'bits','192.0.2.125/25'),
                (3,1,'host','192.0.2.64'), (4,2,'canonical','192.0.2.64/26'), (5,1,'bad','invalid');
            INSERT INTO devices(name,vpc_id,subnet_id,ip) VALUES ('host',1,2,'192.0.2.64');
        """)
        result = self.app.ip_query("192.0.2.64")
        self.assertEqual({s["subnet_id"]: s["subnet_cidr"] for s in result["subnet_hits"]},
                         {1: "192.0.2.0/25", 2: "192.0.2.0/25", 3: "192.0.2.64/32", 4: "192.0.2.64/26"})
        self.assertEqual(result["device_hits"][0]["subnet_cidr"], "192.0.2.0/25")
        self.assertEqual(self.app.ip_query("192.0.2.125/255.255.255.128")["normalized"], "192.0.2.0/25")
        issues = self.app.build_data()["issues"]
        self.assertEqual(sum(i["code"] == "SUBNET_OVERLAP" for i in issues), 3)
        self.assertEqual([i["ref"] for i in issues if i["code"] == "BAD_CIDR"], [5])

    def test_host_identity_for_plain_prefixed_managed_and_invalid_addresses(self):
        self.sql("""
            INSERT INTO vpcs(id,name,cidr) VALUES (1,'a','192.0.2.0/24'), (2,'b','192.0.2.0/24');
            INSERT INTO subnets(id,vpc_id,name,cidr) VALUES (1,1,'a1','192.0.2.0/25');
            INSERT INTO links(id,name,kind,a_vpc_id,b_vpc_id) VALUES (1,'vpn','vpn',1,2);
            INSERT INTO devices(id,vpc_id,subnet_id,name,ip,link_id,cepe) VALUES
                (1,1,1,'prefixed','192.0.2.23/24',NULL,''), (2,1,1,'plain','192.0.2.23',NULL,''),
                (3,1,NULL,'ce','192.0.2.23/30',1,'a_ce'), (4,1,1,'bad','203.0.113.4/33',NULL,''),
                (5,1,1,'outside','203.0.113.1/24',NULL,''), (6,2,NULL,'elsewhere','192.0.2.23',NULL,''),
                (7,1,NULL,'loose','198.51.100.1/30',NULL,'');
        """)
        issues = self.app.build_data()["issues"]
        for code, expected in (("DEVICE_DUP_IP", [2, 3]), ("DEVICE_IP_BAD", [4]),
                               ("DEVICE_IP_OUT_OF_SUBNET", [5]), ("DEVICE_IP_OUT_OF_VPC", [7]),
                               ("DEVICE_NO_SUBNET", [6, 7])):
            self.assertCountEqual([i["ref"] for i in issues if i["code"] == code], expected, code)
        hits = self.app.ip_query("192.0.2.23")["device_hits"]
        self.assertEqual([h["device_id"] for h in hits], [1, 2, 3, 6])
        self.assertTrue(all(h["ip"] == "192.0.2.23" for h in hits))
        outside = self.app.ip_query("203.0.113.0/29")
        self.assertEqual(outside["free_count"], 7)
        self.assertEqual([h["device_id"] for h in outside["device_hits"]], [5])

    def test_reserved_addresses_use_attached_subnet_not_interface_prefix(self):
        self.sql("""
            INSERT INTO vpcs(id,name,cidr) VALUES (1,'v','192.0.2.0/24');
            INSERT INTO subnets(id,vpc_id,name,cidr) VALUES
                (1,1,'lan','192.0.2.0/30'), (2,1,'pair','192.0.2.4/31'), (3,1,'one','192.0.2.6/32');
            INSERT INTO devices(id,vpc_id,subnet_id,name,ip) VALUES
                (1,1,1,'network','192.0.2.0/32'), (2,1,1,'broadcast','192.0.2.3'),
                (3,1,1,'host','192.0.2.1'), (4,1,2,'a','192.0.2.4'), (5,1,2,'b','192.0.2.5'),
                (6,1,3,'single','192.0.2.6'), (7,1,1,'blank','');
        """)
        issues = self.app.build_data()["issues"]
        self.assertNotIn("DEVICE_NO_SUBNET", [i["code"] for i in issues])
        warnings = [i for i in issues if i["code"] == "DEVICE_IP_SPECIAL"]
        self.assertEqual([(i["ref"], i["severity"]) for i in warnings], [(1, "warn"), (2, "warn")])
        for octet, special in ((0, "网络地址"), (3, "广播地址"), (1, None), (4, None), (5, None), (6, None)):
            self.assertEqual(self.app.ip_query("192.0.2." + str(octet))["special"], special)
        self.sql("DELETE FROM subnets WHERE id=1")
        issues = self.app.build_data()["issues"]
        self.assertCountEqual([i["ref"] for i in issues if i["code"] == "DEVICE_NO_SUBNET"], [1, 2, 3, 7])
        self.assertNotIn("DEVICE_IP_BAD", [i["code"] for i in issues])

    def test_cross_domain_labels_never_imply_isolation(self):
        subnets = [dict(id=i, name=str(i), vpc_id=i, cidr="192.0.2.0/25") for i in (1, 2)]
        link = dict(id=1, a_vpc_id=1, b_vpc_id=2, status="active", kind="peering", name="ab")
        for cross in (True, False):
            vpcs = [dict(id=i, name=str(i), cidr="192.0.2.0/24", routing_domain=str(i) if cross else "")
                    for i in (1, 2)]
            for links in ([], [link]):
                issues = self.app.analyze(vpcs, subnets, links)
                conflicts = [i for i in issues if i["code"] == "SUBNET_OVERLAP"]
                self.assertEqual(len(conflicts), 1)
                self.assertEqual(conflicts[0]["severity"], "error")
                self.assertEqual("需核实隔离" in conflicts[0]["detail"], cross)
                self.assertEqual(any(i["code"] == "LINK_CROSS_DOMAIN" for i in issues), cross and bool(links))

    def test_sweep_matches_pairwise_reference(self):
        rng = random.Random(724)
        cidrs = ["0.0.0.0/0", "::/0", "0.0.0.0/32", "::/128", "255.255.255.255/32",
                 "192.0.2.0/24", "192.0.2.0/24", "192.0.2.255/32", "192.0.3.0/25",
                 "2001:db8::/64", "2001:db8::/80", "2001:db8::/80", "bad"]
        for _ in range(100):
            cidrs.append("192.0.2.%d/%d" % (rng.randrange(256), rng.randint(24, 32)))
        rng.shuffle(cidrs)
        subnets = [dict(id=i, vpc_id=i % 5, cidr=c) for i, c in enumerate(cidrs)]
        nets = {s["id"]: self.app._net(s["cidr"]) for s in subnets}
        expected = [(i, j) for i, j in combinations(range(len(subnets)), 2)
                    if i % 5 != j % 5 and nets[i] and nets[j] and nets[i].version == nets[j].version
                    and nets[i].overlaps(nets[j])]
        actual = [(a["id"], b["id"]) for a, b in self.app._subnet_overlaps(subnets, nets)]
        self.assertCountEqual(actual, expected)

    def test_large_disjoint_and_dense_subnets(self):
        vpcs = [dict(id=i, name=str(i), cidr="10.0.0.0/8") for i in (0, 1)]
        subs = [dict(id=i, name=str(i), vpc_id=i % 2, cidr="10.%d.%d.0/24" % divmod(i, 256))
                for i in range(5000)]
        # 不用依赖主机负载的耗时阈值：无交集时不应再枚举两两 overlaps。
        with patch.object(ipaddress.IPv4Network, "overlaps", side_effect=AssertionError("pairwise scan")):
            self.assertNotIn("SUBNET_OVERLAP", [i["code"] for i in self.app.analyze(vpcs, subs)])
        dense = [dict(s, cidr="10.0.0.0/24") for s in subs[:100]]
        issues = self.app.analyze(vpcs, dense)
        self.assertEqual(sum(i["code"] == "SUBNET_OVERLAP" for i in issues), 50 * 50)


if __name__ == "__main__":
    unittest.main()
