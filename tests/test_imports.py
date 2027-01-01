"""CSV / OOXML 导入、导出与预演；临时库，不启动服务器。"""

import base64
import csv
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile


def workbook(rows):
    """仅造读取器需要的工作表；元组为显式 (OOXML 类型, v)，字符串为内联文本。"""
    sheet = ET.Element("worksheet")
    data = ET.SubElement(sheet, "sheetData")
    for number, values in rows:
        row = ET.SubElement(data, "row", r=str(number))
        for i, value in enumerate(values):
            if value is None:
                continue
            cell = ET.SubElement(row, "c", r=chr(65 + i) + str(number))
            if isinstance(value, tuple):
                cell.set("t", value[0])
                ET.SubElement(cell, "v").text = value[1]
            elif isinstance(value, str):
                cell.set("t", "inlineStr")
                ET.SubElement(ET.SubElement(cell, "is"), "t").text = value
            else:
                ET.SubElement(cell, "v").text = str(value)
    buf = io.BytesIO()
    with ZipFile(buf, "w") as zf:
        zf.writestr("xl/worksheets/sheet1.xml", ET.tostring(sheet, encoding="utf-8"))
    return buf.getvalue()


class ImportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, TMPDIR=tmp.name, VPC_IPAM_HOME=tmp.name,
                         VPC_IPAM_DB=str(self.root / "source.db"))
        env.start()
        self.addCleanup(env.stop)
        spec = importlib.util.spec_from_file_location("import_test_app",
                                                      Path(__file__).resolve().parents[1] / "app.py")
        self.app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.app)
        self.app.init_db()

    def target(self):
        self.app.DB_PATH = str(self.root / "target.db")
        self.app.init_db()

    def sql(self, query, params=()):
        with closing(self.app.db()) as conn:
            result = [tuple(r) for r in conn.execute(query, params)]
            conn.commit()
            return result

    def imported(self, entity, text, count, skipped=0, errors=()):
        before = self.sql("SELECT * FROM " + self.app.TABLE[entity])
        preview = self.app.import_csv(entity, text, dry_run=True)
        self.assertEqual(before, self.sql("SELECT * FROM " + self.app.TABLE[entity]))
        result = self.app.import_csv(entity, text)
        self.assertEqual(dict(result, dry_run=True), preview)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["inserted"], result["skipped"], [e["line"] for e in result["errors"]]),
                         (count, skipped, list(errors)), result)
        return result

    def exported(self, what):
        return list(csv.DictReader(io.StringIO(self.app.csv_export(what).lstrip("\ufeff"))))

    def upload(self, entity, raw, filename="测试.xlsx"):
        # 模拟 JSON 已解码的入口；外层请求大小由 HTTP 层单独验证。
        h = object.__new__(self.app.Handler)
        h.path = "/api/import_file"
        h._cross_site = lambda: False
        h._body = lambda limit: dict(entity=entity, filename=filename, b64=base64.b64encode(raw).decode())
        h._send = lambda status, body, *args: (status, body)
        return h.do_POST()

    def vpcs(self):
        self.imported("vpc", "A,192.0.2.0/24\nB,198.51.100.0/24", 2)

    def test_templates_and_legacy_role(self):
        for entity in ("vpc", "subnet", "device"):
            self.imported(entity, self.app.template_csv(entity), 0)
        self.imported("vpc", "名称,主网段,角色,允许中转,云厂商\nA,192.0.2.0/24,hub,0,aws", 1)
        self.imported("vpc", "B,198.51.100.0/24,,,,spoke,1,aws\nC,203.0.113.0/24,,,,1,aws", 2)
        self.imported("vpc", "D,10.0.0.0/8,,,,maybe", 0, errors=[1])
        self.assertEqual(self.sql("SELECT name,transit,cloud FROM vpcs ORDER BY name"),
                         [("A", 0, "aws"), ("B", 1, "aws"), ("C", 1, "aws")])

    def test_network_normalization_legacy_duplicate_and_family(self):
        result = self.imported("vpc", "名称,主网段,扩展网段\nA,192.0.2.125/255.255.255.128,198.51.100.42\n"
                               "B,2001:db8::/64,\nC,192.0.2.0/24,2001:db8:1::/64\nD,192.0.2.0/24,192.0.2.3/29",
                               1, errors=[3, 4, 5])
        self.assertTrue(all("IPv4" in e["error"] for e in result["errors"][:2]))
        self.assertEqual(self.sql("SELECT cidr,ext_cidr FROM vpcs"), [("192.0.2.0/25", "198.51.100.42/32")])
        self.sql("INSERT INTO subnets(vpc_id,name,cidr) VALUES(1,' same ','192.0.2.65/255.255.255.224')")
        self.imported("subnet", "A,same,192.0.2.64/27\nA,same,192.0.2.125/27\nA,same,192.0.2.96/27\n"
                      "A,,2001:db8:2::/64\n198.51.100.42,,198.51.100.42", 2, skipped=2, errors=[4])
        self.assertEqual(self.sql("SELECT cidr FROM subnets ORDER BY id"),
                         [("192.0.2.65/255.255.255.224",), ("192.0.2.96/27",), ("198.51.100.42/32",)])
        self.sql("INSERT INTO vpcs(name,cidr) VALUES('old','2001:db8::/64')")
        self.assertIn("2001:db8::/64", self.app.csv_export("vpcs"))

    def test_ambiguous_vpc_and_device_ip_validation(self):
        self.imported("vpc", "A,192.0.2.0/24\nB,192.0.2.99/24", 2)
        self.imported("subnet", "192.0.2.0/24,s,192.0.2.0/24\nA,s,192.0.2.0/24", 1, errors=[1])
        self.imported("device", "名称,类型,VPC,子网,IP\na,交换机,A,s,192.0.2.1/255.255.255.0\n"
                      "b,,A,,192.0.2.2\nc,,A,,\nd,,A,s,192.0.2.4/33\ne,,A,s,2001:db8::1\n"
                      "f,,A,s,bad\n a ,,A,s,192.0.2.3", 3, skipped=1, errors=[5, 6, 7])
        self.assertEqual(self.sql("SELECT ip FROM devices ORDER BY name"),
                         [("192.0.2.1/24",), ("192.0.2.2",), ("",)])

    def test_device_subnet_round_trip_and_ambiguous_legacy_file(self):
        self.vpcs()
        subnets = "A,same,192.0.2.64/27\nA,same,192.0.2.96/27\nA,,192.0.2.128/27"
        self.imported("subnet", subnets, 3)
        devices = ("名称,类型,VPC,子网,IP,子网网段\n"
                   "one,router,A,same,192.0.2.100,192.0.2.100/27\n"
                   "two,switch,A,,192.0.2.131,192.0.2.128/27\nthree,server,A,,,")
        self.imported("device", devices, 3)
        text = self.app.csv_export("devices")
        self.target()
        self.vpcs()
        self.imported("subnet", "\n".join(reversed(subnets.splitlines())), 3)
        self.imported("device", text, 3)
        self.assertEqual(self.sql("SELECT d.name,s.cidr FROM devices d LEFT JOIN subnets s "
                                  "ON d.subnet_id=s.id ORDER BY d.id"),
                         [("one", "192.0.2.96/27"), ("two", "192.0.2.128/27"), ("three", None)])
        legacy = self.imported("device", "name,kind,vpc,subnet,ip\nx,switch,A,same,192.0.2.100\ny,switch,A,,",
                               0, errors=[2, 3])
        self.assertIn("多个子网", legacy["errors"][0]["error"])
        self.assertIn("空名", legacy["errors"][1]["error"])
        self.imported("device", "name,vpc,subnet,subnet_cidr\nx,A,same,192.0.2.128/27\ny,A,,::/64",
                      0, errors=[2, 3])

    def vpn(self, reversed_ends=False):
        ends = [["203.0.113.1/30", "203.0.113.2/30"], ["203.0.113.5/30", "203.0.113.6/30"]]
        if reversed_ends:
            ends.reverse()
        ok, result = self.app.save_entity("link", dict(
            name="line", kind="vpn", a_vpc_id=2 if reversed_ends else 1, b_vpc_id=1 if reversed_ends else 2,
            a_ce=ends[0][0], a_pe=ends[0][1], b_ce=ends[1][0], b_pe=ends[1][1]))
        self.assertTrue(ok, result)
        return result

    def test_managed_endpoints_before_and_after_rebuilding_link(self):
        self.vpcs()
        self.vpn()
        text = self.app.csv_export("devices")
        self.imported("device", text, 0, skipped=4)
        self.assertEqual({d["受管角色"] for d in self.exported("devices")}, set(self.app.CEPE_KEYS))
        self.target()
        self.vpcs()
        self.imported("subnet", "A,x,192.0.2.0/24\nB,y,198.51.100.0/24", 2)
        missing = self.imported("device", text, 0, errors=[2, 3, 4, 5])
        self.assertTrue(all("互联" in e["error"] for e in missing["errors"]))
        self.assertEqual(self.sql("SELECT * FROM devices"), [])
        self.sql("INSERT INTO links(id,name,kind) VALUES(41,'old','peering')")
        lid = self.vpn(reversed_ends=True)
        self.imported("device", text, 0, skipped=4)
        self.assertEqual(self.sql("SELECT vpc_id,ip,link_id,cepe,subnet_id FROM devices ORDER BY ip"),
                         [(1, "203.0.113.1/30", lid, "b_ce", None), (1, "203.0.113.2/30", lid, "b_pe", None),
                          (2, "203.0.113.5/30", lid, "a_ce", None), (2, "203.0.113.6/30", lid, "a_pe", None)])
        self.imported("device", text.replace("203.0.113.1/30", "203.0.113.9/30"), 0, skipped=3, errors=[2])

    def test_old_auto_generated_notes_are_not_imported_as_ordinary_routers(self):
        self.vpcs()
        self.imported("subnet", "A,s,192.0.2.0/24", 1)
        self.imported("device", "名称,类型,VPC,备注\nCE-A-B,router,A,互联「old」的 A 端 CE 地址（自动生成）\n"
                      "other,router,A,普通路由器", 1, errors=[2])

    def test_route_link_identity_current_peer_and_no_stale_gateway(self):
        self.vpcs()
        self.sql("INSERT INTO vpcs(name,cidr) VALUES('C','203.0.113.0/24')")
        self.sql("INSERT INTO links(name,a_vpc_id,b_vpc_id) VALUES('A-B',1,3),('A-B',1,2)")
        self.sql("INSERT INTO routes(vpc_id,dest_cidr,link_id,next_hop) "
                 "VALUES(1,'10.0.0.0/8',1,'192.0.2.9'),(1,'172.16.0.0/12',NULL,'192.0.2.1')")
        first, second = self.exported("routes")
        keys = ("下一跳类型", "互联 ID", "对端 VPC", "下一跳")
        self.assertEqual([first[k] for k in keys], ["互联", "1", "C", ""])
        self.assertEqual([second[k] for k in keys], ["网关", "", "", "192.0.2.1"])
        self.sql("UPDATE routes SET link_id=2 WHERE link_id=1")
        self.assertEqual([self.exported("routes")[0][k] for k in keys], ["互联", "2", "B", ""])
        self.assertEqual([r["互联 ID"] for r in self.exported("links")], ["1", "2"])

    def test_resource_pool_export_and_match_by_name_only(self):
        self.sql("INSERT INTO res_pools(name) VALUES('-机房')")
        self.imported("vpc", "名称,主网段,资源池\nA,192.0.2.0/24,-机房\nB,198.51.100.0/24,", 2)
        text = self.app.csv_export("vpcs")
        self.target()
        result = self.imported("vpc", text, 1, errors=[2])
        self.assertIn("资源池", result["errors"][0]["error"])
        self.sql("INSERT INTO res_pools(name) VALUES('其他'),('-机房')")
        self.imported("vpc", text, 1, skipped=1)
        self.assertEqual(self.sql("SELECT name,res_pool_id FROM vpcs ORDER BY name"), [("A", 2), ("B", None)])
        self.sql("INSERT INTO res_pools(name) VALUES(' 重名'),('重名')")
        result = self.imported("vpc", "name,cidr,res_pool_name\nC,203.0.113.0/24,重名", 0, errors=[2])
        self.assertIn("多个", result["errors"][0]["error"])

    def test_extra_foreign_and_unknown_columns_csv_and_xlsx(self):
        self.imported("vpc", "名称,主网段,用途,未知列,子网网段\nA,192.0.2.0/24,x,y,z", 1)
        self.imported("subnet", "VPC,网段,状态,备注,服务\nA,192.0.2.0/28,offline,note,no", 1)
        status, data = self.upload("vpc", workbook([
            (1, ["用途", "名称", "其他", "主网段"]), (2, ["db", "B", "test", "198.51.100.0/24"])]))
        self.assertEqual(status, 200)
        self.assertEqual(data["preview"]["inserted"], 1)
        self.imported("vpc", data["text"], 1)
        status, data = self.upload("subnet", workbook([
            (1, ["VPC", "网段", "状态", "未知", "名称"]), (8, ["B", "198.51.100.0/24"]),
            (11, ["B", "invalid"])]))
        self.assertEqual(status, 200)
        self.assertEqual(data["preview"]["errors"][0]["line"], 11)
        self.imported("subnet", data["text"], 1, errors=[11])
        self.assertEqual(self.sql("SELECT name,notes FROM subnets ORDER BY id"), [("", "note"), ("", "")])

    def test_multiline_excel_cells_do_not_shift_row_numbers(self):
        raw = workbook([(1, ["名称", "主网段", "备注"]),
                        (2, ["A", "192.0.2.1", "one\n# two\nthree"]),
                        (5, ["B", "invalid"]), (8, ["A", "192.0.2.1"])])
        status, data = self.upload("vpc", raw)
        self.assertEqual(status, 200)
        self.assertIs(data["worksheet_rows"], True)
        preview = data["preview"]
        self.assertEqual(preview["errors"][0]["line"], 5)
        self.assertEqual(preview["skipped_lines"], [8])
        # 同样的文本若按普通 CSV 读取，换行属于原文行号的一部分。
        csv_preview = self.app.import_csv("vpc", data["text"], dry_run=True)
        self.assertEqual(csv_preview["errors"][0]["line"], 7)
        self.assertEqual(csv_preview["skipped_lines"], [10])
        h = object.__new__(self.app.Handler)
        h.path = "/api/import"
        h._cross_site = lambda: False
        h._send = lambda status, body, *args: (status, body)
        body = dict(entity="vpc", text=data["text"], worksheet_rows="true")
        h._body = lambda limit: body
        self.assertEqual(h.do_POST()[0], 400)
        self.assertEqual(self.sql("SELECT * FROM vpcs"), [])
        body["worksheet_rows"] = True
        status, result = h.do_POST()
        self.assertEqual(status, 200)
        self.assertEqual(dict(result, dry_run=True), preview)
        self.assertEqual(self.sql("SELECT notes FROM vpcs"), [("one\n# two\nthree",)])

    def test_duplicate_headers_and_invalid_csv_do_not_write_rows(self):
        for text in ("title\nname,名称,cidr\nA,B,192.0.2.0/24",
                     self.app.rows_to_csv(self.app.xlsx_rows(workbook([
                         (2, ["名称", "主网段", "网段"]), (4, ["A", "192.0.2.1", "192.0.2.2"])])))):
            for dry in (True, False):
                result = self.app.import_csv("vpc", text, dry_run=dry)
                self.assertFalse(result["ok"])
                self.assertIn("重复", result["error"])
                self.assertEqual(result["errors"][0]["line"], 2)
        result = self.app.import_csv("vpc", 'A,192.0.2.1\n"unfinished,192.0.2.2')
        self.assertFalse(result["ok"])
        self.assertEqual(self.sql("SELECT * FROM vpcs"), [])

    def test_numeric_boolean_text_and_invalid_transit(self):
        values = [1, 1.0, ("n", "1e0"), ("b", "1"), "TRUE", "是", 0, 0.0, ("b", "0"), "否", None,
                  "maybe", 2, ("n", "1.00000000000000001")]
        rows = [(1, ["名称", "主网段", "允许中转"])]
        rows += [(i + 2, [str(i), "192.0.2.%d" % i, val]) for i, val in enumerate(values)]
        status, data = self.upload("vpc", workbook(rows))
        self.assertEqual(status, 200)
        self.assertEqual(self.sql("SELECT * FROM vpcs"), [])
        self.imported("vpc", data["text"], 11, errors=[13, 14, 15])
        self.assertEqual([x[0] for x in self.sql("SELECT transit FROM vpcs ORDER BY id")], [1] * 6 + [0] * 5)

    def test_csv_formula_protection_is_reversible_and_scoped_to_export(self):
        names = ["#1机房", "-LAB", "NORMAL", "=text", "+text", "@text", "'-LAB", "''quote"]
        notes = 'a, "quote"\n#not a comment'
        for i, name in enumerate(names):
            self.sql("INSERT INTO vpcs(name,cidr,notes) VALUES(?,?,?)", (name, "192.0.2.%d/32" % i, notes))
        text = self.app.csv_export("vpcs")
        self.assertIn('"#1机房"', text)
        self.assertIn("'-LAB", text)
        self.target()
        self.imported("vpc", text, len(names))
        self.assertEqual(self.sql("SELECT name,notes FROM vpcs ORDER BY id"), [(n, notes) for n in names])
        self.imported("vpc", "# only a comment\nname,cidr\n'-manual,198.51.100.1\n\"#manual\",198.51.100.2", 2)
        self.assertEqual(self.sql("SELECT name FROM vpcs ORDER BY id DESC LIMIT 2"), [("#manual",), ("'-manual",)])

    def test_xlsx_template_comments_and_hash_name(self):
        raw = workbook([(1, ["# 模板说明"]), (2, ["名称", "主网段"]),
                        (3, ["# biz-demo", "192.0.2.10"]), (8, ["#1机房", "192.0.2.20"])])
        status, data = self.upload("vpc", raw)
        self.assertEqual(status, 200)
        self.imported("vpc", data["text"], 1)
        self.assertEqual(self.sql("SELECT name FROM vpcs"), [("#1机房",)])

    def test_large_csv_field_within_budget_and_limit_restored(self):
        default = csv.field_size_limit()
        notes = "x" * (130 * 1024)
        self.imported("vpc", "name,cidr,notes\nA,192.0.2.1," + notes, 1)
        self.assertEqual(self.sql("SELECT length(notes) FROM vpcs"), [(len(notes),)])
        self.assertEqual(csv.field_size_limit(), default)

    def test_upload_raw_limit_with_chinese_filename(self):
        name = "机房导入.csv"
        raw = b"name,cidr\nA,192.0.2.1\n#".ljust(8 * 1024 * 1024, b"x")
        status, result = self.upload("vpc", raw, name)
        self.assertEqual((status, result["filename"], result["preview"]["inserted"]), (200, name, 1))
        self.assertEqual(self.sql("SELECT * FROM vpcs"), [])
        status, result = self.upload("vpc", raw + b"!", name)
        self.assertEqual((status, result["ok"]), (413, False))

    def test_preview_fits_exact_next_json_request_including_escaping(self):
        text = '名称,主网段,备注\nA,192.0.2.1,"引号""和换行\n内容"\n'
        body = json.dumps({"entity": "vpc", "text": text}, ensure_ascii=False, separators=(",", ":"))
        for delta, expected in [(0, 200), (-1, 413)]:
            with patch.object(self.app, "MAX_IMPORT_BODY", len(body.encode()) + delta):
                status, result = self.upload("vpc", text.encode(), "核对.csv")
            self.assertEqual((status, result["ok"]), (expected, delta == 0))
