"""Route diagnostics and read-only path checks against isolated, synthetic ledgers."""

import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


class RouteTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        db_path = Path(root.name) / "routes.db"
        env = patch.dict(os.environ, VPC_IPAM_HOME=root.name, VPC_IPAM_DB=str(db_path),
                         TMPDIR=root.name)
        env.start()
        self.addCleanup(env.stop)
        spec = importlib.util.spec_from_file_location(
            "route_test_app", Path(__file__).resolve().parents[1] / "app.py")
        self.app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.app)
        self.assertEqual(Path(self.app.DB_PATH).resolve(), db_path.resolve())
        self.app.init_db()
        self.conn = self.app.db()
        self.addCleanup(self.conn.close)
        self.conn.isolation_level = None
        self.conn.execute("INSERT INTO res_pools(id, name) VALUES (1, 'pool')")

    def vpc(self, vid, cidr=None, transit=False, ext=""):
        self.conn.execute(
            "INSERT INTO vpcs(id, name, cidr, transit, ext_cidr, res_pool_id) VALUES (?,?,?,?,?,1)",
            (vid, "V" + str(vid), cidr or f"10.{vid}.0.0/24", transit, ext))

    def subnet(self, vid, cidr=None):
        cidr = cidr or f"10.{vid}.0.0/24"
        return self.conn.execute("INSERT INTO subnets(vpc_id, name, cidr) VALUES (?,?,?)",
                                 (vid, "sub-" + cidr, cidr)).lastrowid

    def link(self, a, b, status="active"):
        return self.conn.execute(
            "INSERT INTO links(a_vpc_id, b_vpc_id, name, status) VALUES (?,?,?,?)",
            (a, b, f"{a}-{b}", status)).lastrowid

    def route(self, src, dest, link=None, status="active", gateway=""):
        # Raw SQL also models pre-validation data, including disabled and legacy IPv6 rows.
        return self.conn.execute(
            "INSERT INTO routes(vpc_id, dest_cidr, link_id, status, next_hop) VALUES (?,?,?,?,?)",
            (src, dest, link, status, gateway)).lastrowid

    def codes(self, route_id):
        return {i["code"] for i in self.app.build_data()["issues"]
                if i["entity"] == "route" and i["ref"] == route_id}

    def test_reverse_must_reach_source_not_overlapping_container(self):
        self.vpc(1)
        self.vpc(2)
        self.subnet(2)
        self.vpc(3, "10.1.0.0/16")
        ab = self.link(1, 2)
        self.route(1, "10.2.0.0/24", ab)
        self.route(2, "10.1.0.0/16", self.link(2, 3))
        q = self.app.path_query(1, "10.2.0.1")
        self.assertEqual(q["verdict"], "forward_only")
        self.assertEqual(q["reverse"]["checked"][0]["vpcs"], [2, 3])
        self.assertFalse(q["reverse"]["ok"])
        self.assertEqual(q["highlights"]["links"]["reverse"], [])
        self.route(2, "10.1.0.0/24", ab)
        q = self.app.path_query(1, "10.2.0.1")
        self.assertEqual(q["verdict"], "reachable")
        self.assertEqual(q["reverse"]["vpcs"], [2, 1])

    def test_reverse_can_transit_overlapping_vpc_before_source(self):
        self.vpc(1)
        self.vpc(2)
        self.subnet(2)
        self.vpc(3, "10.1.0.0/16", transit=True)
        self.route(1, "10.2.0.0/24", self.link(1, 2))
        self.route(2, "10.1.0.0/16", self.link(2, 3))
        self.route(3, "10.1.0.0/24", self.link(3, 1))
        q = self.app.path_query(1, "10.2.0.1")
        self.assertEqual(q["verdict"], "reachable")
        self.assertTrue(q["reverse"]["asymmetric"])
        self.assertEqual(q["reverse"]["vpcs"], [2, 3, 1])

    def test_reverse_keeps_each_original_source_subnet(self):
        self.vpc(1)
        self.subnet(1, "10.1.0.0/25")
        self.subnet(1, "10.1.0.128/25")
        self.vpc(2)
        self.subnet(2)
        ab = self.link(1, 2)
        self.route(1, "10.2.0.0/24", ab)
        self.route(2, "10.1.0.0/25", ab)
        q = self.app.path_query(1, "10.2.0.1")
        self.assertEqual(q["verdict"], "partial_return")
        self.assertEqual([(p["prefix"], p["ok"]) for p in q["reverse"]["checked"]],
                         [("10.1.0.0/25", True), ("10.1.0.128/25", False)])

    def test_wrong_container_requires_transit_and_next_route(self):
        self.vpc(1)
        self.vpc(2)
        self.subnet(2)
        self.vpc(3, "10.2.0.0/16")
        via = self.route(1, "10.2.0.0/24", self.link(1, 3))
        self.assertEqual(self.app.path_query(1, "10.2.0.1")["forward"]["status"], "not_transit")
        self.assertIn("ROUTE_VIA_NON_TRANSIT", self.codes(via))
        self.conn.execute("UPDATE vpcs SET transit=1 WHERE id=3")
        self.assertEqual(self.app.path_query(1, "10.2.0.1")["forward"]["status"], "no_route")
        self.assertIn("TRANSIT_NO_ROUTE", self.codes(via))
        onward = self.route(3, "10.2.0.0/24", self.link(3, 2))
        self.assertEqual(self.app.path_query(1, "10.2.0.1")["forward"]["vpcs"], [1, 3, 2])
        self.assertFalse(self.codes(via))
        self.assertNotIn("ROUTE_SELF", self.codes(onward))

    def test_deep_transit_does_not_stop_in_container_or_past_down_link(self):
        self.vpc(1)
        self.vpc(2)
        self.subnet(2)
        self.vpc(3, transit=True)
        self.vpc(4, "10.2.0.0/16")
        via = self.route(1, "10.2.0.0/24", self.link(1, 3))
        onward = self.link(3, 4)
        self.route(3, "10.2.0.0/24", onward)
        self.assertIn("ROUTE_VIA_NON_TRANSIT", self.codes(via))
        self.assertEqual(self.app.path_query(1, "10.2.0.1")["forward"]["status"], "not_transit")
        self.conn.execute("UPDATE links SET status='down' WHERE id=?", (onward,))
        self.assertIn("TRANSIT_PATH_DOWN", self.codes(via))
        self.assertEqual(self.app.path_query(1, "10.2.0.1")["forward"]["status"], "link_down")

    def test_gateway_does_not_count_as_a_verified_return(self):
        self.vpc(1)
        self.vpc(2)
        self.subnet(2)
        self.route(1, "10.2.0.0/24", self.link(1, 2))
        self.route(2, "0.0.0.0/0", gateway="10.2.0.254")
        q = self.app.path_query(1, "10.2.0.1")
        self.assertEqual(q["verdict"], "return_external")
        self.assertEqual(q["reverse"]["status"], "external_gateway")
        self.assertFalse(q["reverse"]["ok"])

    def test_aggregate_needs_complete_coverage_in_one_vpc(self):
        self.vpc(1)
        self.vpc(2)
        self.vpc(3, "10.2.0.0/16")
        ab = self.link(1, 2)
        dst = "10.2.0.0/24"
        via = self.route(1, dst, ab)
        self.route(2, "10.1.0.0/24", ab)
        self.subnet(2, "10.2.0.0/25")
        self.assertEqual(self.app.path_query(1, dst)["verdict"], "no_subnet")
        self.assertIn("ROUTE_VIA_NON_TRANSIT", self.codes(via))
        right = self.subnet(3, "10.2.0.128/25")
        self.assertEqual(self.app.path_query(1, dst)["verdict"], "no_subnet")
        self.assertIn("ROUTE_VIA_NON_TRANSIT", self.codes(via))
        self.conn.execute("UPDATE subnets SET vpc_id=2 WHERE id=?", (right,))
        self.assertFalse(self.codes(via))
        for target in (dst, "10.2.0.1", "10.2.0.200"):
            q = self.app.path_query(1, target)
            self.assertEqual(q["verdict"], "reachable")
            self.assertEqual(q["target"]["vpc_id"], 2)
        self.assertIsNone(self.app.path_query(1, dst)["target"]["subnet_id"])
        self.assertEqual(self.app.path_query(2, dst)["verdict"], "local")

    def test_multiple_real_owners_use_the_actual_route(self):
        self.vpc(1)
        self.vpc(2)
        self.vpc(3, "10.2.0.0/16")
        self.subnet(2)
        self.subnet(3, "10.2.0.0/24")
        self.route(1, "10.2.0.0/24", self.link(1, 3))
        q = self.app.path_query(1, "10.2.0.1")
        self.assertEqual(q["target"]["vpc_id"], 3)
        self.assertEqual(q["forward"]["vpcs"], [1, 3])
        self.assertEqual(self.app.path_query(2, "10.2.0.1")["verdict"], "local")

    def test_hop_limit_counts_first_route_and_is_not_a_loop(self):
        dst = "10.19.0.0/24"
        for vid in range(1, 20):
            self.vpc(vid, transit=True)
        self.subnet(19)
        routes = {vid: self.route(vid, dst, self.link(vid, vid + 1)) for vid in range(1, 19)}
        issues = self.app.build_data()["issues"]
        self.assertNotIn("ROUTE_LOOP", {i["code"] for i in issues})
        self.assertEqual({(i["ref"], i["severity"]) for i in issues
                          if i["code"] == "ROUTE_TOO_MANY_HOPS"},
                         {(routes[1], "warn"), (routes[2], "warn")})
        for src, status in ((3, "ok"), (2, "too_many_hops"), (1, "too_many_hops")):
            with self.subTest(hops=19 - src):
                query = self.app.path_query(src, dst)
                fwd = query["forward"]
                if status == "too_many_hops":
                    self.assertEqual(query["verdict"], status)
                    self.assertNotIn("不可达", query["summary"])
                self.assertEqual(fwd["status"], status)
                self.assertEqual(len(fwd["hops"]), 16)

    def test_limit_on_reverse_or_multiple_candidates_requires_verification(self):
        for vid in range(1, 20):
            self.vpc(vid, transit=True)
        self.subnet(1)
        self.subnet(19)
        self.route(1, "10.19.0.0/24", self.link(1, 19))
        for src in range(19, 1, -1):
            self.route(src, "10.1.0.0/24", self.link(src, src - 1))
        query = self.app.path_query(1, "10.19.0.5")
        self.assertTrue(query["forward"]["ok"])
        self.assertEqual(query["verdict"], "too_many_hops")
        self.assertIn("回程待核实", query["summary"])
        self.vpc(20, "10.1.0.0/16")
        self.subnet(20, "10.1.0.0/24")
        query = self.app.path_query(19, "10.1.0.5")
        self.assertEqual(len(query["candidates"]), 2)
        self.assertEqual(query["verdict"], "too_many_hops")
        self.assertIn("去程待核实", query["summary"])

    def test_revisit_is_a_loop_even_at_nontransit_source(self):
        self.vpc(1)
        self.vpc(2)
        self.subnet(2)
        self.vpc(3, transit=True)
        ac = self.link(1, 3)
        via = self.route(1, "10.2.0.0/24", ac)
        self.route(3, "10.2.0.0/24", ac)
        fwd = self.app.path_query(1, "10.2.0.1")["forward"]
        self.assertEqual(fwd["status"], "loop")
        self.assertEqual(fwd["vpcs"], [1, 3, 1])
        self.assertIn("ROUTE_LOOP", self.codes(via))

    def test_disabled_specific_route_does_not_forward_or_raise_transit_faults(self):
        self.vpc(1)
        self.vpc(2)
        self.subnet(2)
        self.vpc(3, transit=True)
        ab = self.link(1, 2)
        self.route(1, "10.2.0.0/24", ab)
        self.route(2, "10.1.0.0/24", ab)
        specific = self.route(1, "10.2.0.0/25", self.link(1, 3), "disabled")
        for status in ("disabled", "active", "disabled"):
            self.conn.execute("UPDATE routes SET status=? WHERE id=?", (status, specific))
            q = self.app.path_query(1, "10.2.0.1")
            if status == "active":
                self.assertEqual(q["forward"]["status"], "no_route")
                self.assertIn("TRANSIT_NO_ROUTE", self.codes(specific))
            else:
                self.assertEqual(q["verdict"], "reachable")
                self.assertFalse(self.codes(specific))

    def test_disabled_route_structure_checked_but_link_state_ignored(self):
        for vid in (1, 2, 3):
            self.vpc(vid)
        ac = self.link(1, 3, "down")
        via = self.route(1, "10.2.0.0/24", ac, "disabled")
        self.assertFalse(self.codes(via))
        self.conn.execute("UPDATE routes SET status='active' WHERE id=?", (via,))
        self.assertIn("ROUTE_VIA_DOWN", self.codes(via))
        wrong = self.route(2, "10.3.0.0/24", ac, "disabled")
        missing = self.route(2, "10.1.0.0/24", status="disabled")
        self.assertIn("ROUTE_WRONG_SIDE", self.codes(wrong))
        self.assertIn("ROUTE_NO_NEXT_HOP", self.codes(missing))

    def test_dual_stack_ledger_and_default_routes_remain_exportable(self):
        self.vpc(1, "192.0.2.0/24")
        self.route(1, "198.51.100.0/24", gateway="192.0.2.1")
        self.conn.execute("UPDATE vpcs SET ext_cidr='2001:db8:1::/64' WHERE id=1")
        self.assertIn("2001:db8:1::/64", self.app.csv_export("vpcs"))
        self.route(1, "::/0", gateway="2001:db8:1::1")
        self.route(1, "0.0.0.0/0", gateway="192.0.2.1")
        for with_subnets in (False, True):
            if with_subnets:
                self.subnet(1, "192.0.2.0/25")
                self.subnet(1, "2001:db8:1::/65")
            data = self.app.build_data()
            self.assertEqual(data["stats"]["routes"], 3)
            exported = self.app.csv_export("routes")
            for prefix in ("198.51.100.0/24", "0.0.0.0/0", "::/0"):
                self.assertIn(prefix, exported)
            self.assertIn("2001:db8:1::/64", self.app.csv_export("vpcs"))

    def test_ipv6_dest_and_gateway_are_skipped_in_forward_and_return(self):
        self.vpc(1, "2001:db8:1::/64", ext="10.1.0.0/24")
        self.subnet(1, "2001:db8:1::/65")
        self.vpc(2)
        self.subnet(2)
        self.vpc(3, transit=True)
        ac = self.link(1, 3)
        via = self.route(1, "10.2.0.0/24", ac)
        self.route(1, "10.2.0.1/32", gateway="2001:db8:1::1")
        v6 = self.route(3, "::/0", ac)
        self.route(3, "10.2.0.0/24", self.link(3, 2))
        self.route(2, "10.1.0.0/24", self.link(2, 1))
        self.assertFalse(self.codes(via))
        self.assertFalse(self.codes(v6) - {"LEGACY_IPV6"})
        q = self.app.path_query(1, "10.2.0.1")
        self.assertEqual(q["verdict"], "reachable")
        self.assertEqual(q["forward"]["vpcs"], [1, 3, 2])
        self.assertEqual([p["prefix"] for p in q["reverse"]["checked"]], ["10.1.0.0/24"])

    def test_ipv4_only_queries_and_no_container_landing(self):
        self.vpc(1)
        self.vpc(2)
        self.route(1, "10.2.0.0/24", self.link(1, 2))
        self.assertEqual(self.app.path_query(1, "10.2.0.1")["verdict"], "no_subnet")
        self.assertEqual(self.app.path_query(1, "10.3.0.1")["verdict"], "unowned")
        for target in ("2001:db8::1", "2001:db8::/64", "::/0"):
            q = self.app.path_query(1, target)
            self.assertFalse(q["ok"])
            self.assertIn("IPv4", q["error"])

    def test_health_does_not_reparse_subnets_and_routes_per_route(self):
        self.vpc(1)
        self.vpc(2)
        self.subnet(2)
        ab = self.link(1, 2)
        for host in range(1, 33):
            self.route(1, f"10.2.0.{host}/32", ab)
        with patch.object(self.app, "_net", wraps=self.app._net) as parse:
            self.app.build_data()
        calls = [args[0] for args, _ in parse.call_args_list]
        self.assertLess(calls.count("10.2.0.0/24"), 16)
        self.assertLess(calls.count("10.2.0.1/32"), 8)
