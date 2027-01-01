"""VSDX package, ShapeSheet coordinate and static glue regressions; no Visio required."""
import importlib.util
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
import zipfile


NS = {"v": "http://schemas.microsoft.com/office/visio/2012/main"}


def cell(parent, name):
    return parent.find("v:Cell[@N='%s']" % name, NS)


def value(parent, name):
    return float(cell(parent, name).get("V"))


class VisioTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        env = patch.dict(os.environ, VPC_IPAM_HOME=temp.name, TMPDIR=temp.name,
                         VPC_IPAM_DB=os.path.join(temp.name, "isolated.db"))
        env.start()
        cls.addClassCleanup(env.stop)
        path = Path(__file__).resolve().parents[1] / "app.py"
        spec = importlib.util.spec_from_file_location("visio_test_app", path)
        cls.app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.app)

    def setUp(self):
        a = dict(id="A", x=400.5, y=64, w=96, h=64, fillColor="#102030",
                 strokeColor="#ABCDEF", textColor="#FFFFFF", label="A <&> 华东")
        self.nodes = [a, dict(a, id="B", x=64, y=288, w=128, label="B"),
                      dict(a, id="C", y=288, label="C")]
        points = [(400.5, 96), (340, 96), (340, 36), (266, 36), (266, 320), (192, 320)]
        self.edges = [
            dict(source="A", target="B", strokeColor="#39A3CD", dashed=True,
                 label="云专网 <&>", labelX=303, labelY=24.5, points=[dict(x=x, y=y) for x, y in points]),
            dict(source="C", target="B", strokeColor="#99AA00", x1=400.5, y1=320, x2=192, y2=320),
            dict(source="C", target="A", strokeColor="#0066CC", points=[
                dict(x=448.5, y=288), dict(x=448.5, y=128)]),
        ]
        self.desc = dict(pageW=640, pageH=480, background="#FFFFFF", nodes=self.nodes, edges=self.edges)

    def unpack(self):
        payload, mime = self.app.topo_export({"format": "vsdx", "desc": self.desc})
        self.assertEqual(mime, "application/vnd.ms-visio.drawing")
        with io.BytesIO(payload) as buf, zipfile.ZipFile(buf) as package:
            self.assertIsNone(package.testzip())
            parts = {name: ET.fromstring(package.read(name)) for name in package.namelist()}
        self.assertTrue({"[Content_Types].xml", "_rels/.rels", "visio/document.xml",
                         "visio/_rels/document.xml.rels", "visio/pages/_rels/pages.xml.rels"} <= parts.keys())
        sheet = parts["visio/pages/pages.xml"].find("v:Page/v:PageSheet", NS)
        self.assertAlmostEqual(value(sheet, "PageWidth") * 96, self.desc["pageW"])
        self.assertAlmostEqual(value(sheet, "PageHeight") * 96, self.desc["pageH"])
        page = parts["visio/pages/page1.xml"]
        shapes = page.findall("v:Shapes/v:Shape", NS)
        by_id = {s.get("ID"): s for s in shapes}
        self.assertEqual(len(shapes), len(by_id))
        self.assertEqual(len(shapes), 1 + len(self.nodes) + len(self.edges))
        return by_id, page.findall("v:Connects/v:Connect", NS)

    def assert_point(self, point, x, y, shape=None):
        # Invert the Visio local -> page -> screen transform independently.
        if shape is not None:
            x += value(shape, "PinX") - value(shape, "LocPinX")
            y += value(shape, "PinY") - value(shape, "LocPinY")
        self.assertAlmostEqual(x * 96, point["x"])
        self.assertAlmostEqual(self.desc["pageH"] - y * 96, point["y"])

    def test_endpoints_are_glued_to_real_node_ports(self):
        shapes, links = self.unpack()
        ids = {n["id"]: str(i) for i, n in enumerate(self.nodes, 2)}
        self.assertEqual(len(links), 2 * len(self.edges))
        ends = {(link.get("FromSheet"), link.get("FromCell")): link for link in links}
        self.assertEqual(len(ends), len(links))
        for i, edge in enumerate(self.edges, len(self.nodes) + 2):
            connector = shapes[str(i)]
            points = edge.get("points") or [dict(x=edge["x1"], y=edge["y1"]),
                                           dict(x=edge["x2"], y=edge["y2"])]
            for end, part, key, pt in (("Begin", "9", "source", points[0]),
                                       ("End", "12", "target", points[-1])):
                link = ends[str(i), end + "X"]
                node_id = ids[edge[key]]
                self.assertEqual(link.get("ToSheet"), node_id)
                self.assertEqual(link.get("FromPart"), part)
                ix = int(link.get("ToPart")) - 100
                self.assertGreaterEqual(ix, 0)
                self.assertEqual(link.get("ToCell"), f"Connections.X{ix+1}")
                node = shapes[node_id]
                port = node.find(f"v:Section[@N='Connection']/v:Row[@IX='{ix}']", NS)
                self.assert_point(pt, value(port, "X"), value(port, "Y"), node)
                self.assert_point(pt, value(connector, end + "X"), value(connector, end + "Y"))
                ref = f"Sheet.{node_id}!Connections"
                for axis in "XY":
                    self.assertEqual(cell(connector, end + axis).get("F"),
                                     f"PAR(PNT({ref}.X{ix+1},{ref}.Y{ix+1}))")
        # Two links share a port on B; C has two distinct ports.
        for name, count in (("B", 1), ("C", 2)):
            self.assertEqual(len(shapes[ids[name]].findall("v:Section[@N='Connection']/v:Row", NS)), count)

    def test_polyline_label_and_styles(self):
        shapes, _ = self.unpack()
        self.assertEqual(shapes["2"].findtext("v:Text", namespaces=NS), self.nodes[0]["label"])
        for i, edge in enumerate(self.edges, len(self.nodes) + 2):
            s = shapes[str(i)]
            self.assertEqual(value(s, "Angle"), 0)
            self.assertEqual(cell(s, "LineColor").get("V"), edge["strokeColor"])
            self.assertEqual(value(s, "LinePattern"), 2 if edge.get("dashed") else 1)
            points = edge.get("points") or [dict(x=edge["x1"], y=edge["y1"]),
                                           dict(x=edge["x2"], y=edge["y2"])]
            rows = s.findall("v:Section[@N='Geometry']/v:Row", NS)
            self.assertEqual([r.get("T") for r in rows], ["MoveTo"] + ["LineTo"] * (len(points)-1))
            for row, pt in zip(rows, points):
                self.assert_point(pt, value(row, "X"), value(row, "Y"), s)
            for end, row in (("Begin", rows[0]), ("End", rows[-1])):
                for axis in "XY":
                    self.assertIn(end + axis, cell(row, axis).get("F"))
            if edge.get("label"):
                self.assertEqual(s.findtext("v:Text", namespaces=NS), edge["label"])
                self.assert_point(dict(x=edge["labelX"], y=edge["labelY"]),
                                  value(s, "TxtPinX"), value(s, "TxtPinY"), s)

    def test_no_phantom_connectors(self):
        self.edges.clear()
        shapes, links = self.unpack()
        self.assertFalse(links)
        self.assertFalse(any(cell(s, "BeginX") is not None for s in shapes.values()))

    def test_bad_elements_are_rejected(self):
        edge = self.edges[0]
        bad = [dict(nodes=self.nodes + self.nodes[:1]), dict(pageW=0)]
        for changes in (dict(id=""), dict(w=0), dict(y=False), dict(fillColor="white")):
            bad.append(dict(nodes=[dict(self.nodes[0], **changes)] + self.nodes[1:]))
        pt = edge["points"][0]
        for changes in (dict(target="missing"), dict(source=[]), dict(points=[pt]),
                        dict(points=[pt, None]), dict(points=[pt] * 1001),
                        dict(points=[dict(x=1, y=2), dict(x=float("nan"), y=3)]),
                        dict(labelX=1000001), dict(label="bad\x00xml"), dict(strokeColor="no")):
            bad.append(dict(edges=[dict(edge, **changes)]))
        for i, changes in enumerate(bad):
            with self.subTest(case=i), self.assertRaises(ValueError):
                self.app.topo_export(dict(format="vsdx", desc=dict(self.desc, **changes)))
