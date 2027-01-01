#!/usr/bin/env python3
"""Isolated role-removal regression. Never starts a listener or opens project DB.
Run: python3 verify_flat.py --app /tmp/.../candidate/app.py --baseline-db /tmp/.../baseline.db
Only the explicitly supplied baseline copy is read, through SQLite mode=ro.
All migrations and destructive FK/rollback probes run in auto-cleaned /tmp workspaces.
"""
import argparse, base64, csv, hashlib, http.client, importlib.util, io, json, os, pathlib, re, shutil, sqlite3, sys, tempfile, traceback, zipfile
from contextlib import closing
from email.message import Message
from xml.etree import ElementTree as ET

RESULTS = []
def check(name, func):
    try:
        evidence = func()
        RESULTS.append({"test": name, "ok": True, "evidence": evidence})
        print("PASS", name, json.dumps(evidence, ensure_ascii=False))
    except Exception as exc:
        RESULTS.append({"test": name, "ok": False, "error": repr(exc), "traceback": traceback.format_exc()})
        print("FAIL", name, repr(exc))

def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def q(name):
    return chr(34) + name.replace(chr(34), chr(34)*2) + chr(34)

def digest(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()

def snapshot(path, omit_role=False):
    conn = sqlite3.connect(path)
    try:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        data, cols, fks = {}, {}, {}
        for table in tables:
            info = list(conn.execute("PRAGMA table_info(" + q(table) + ")"))
            chosen = [r for r in info if not (omit_role and table == "vpcs" and r[1] == "role")]
            cols[table] = [list(r[1:]) for r in chosen]
            values = [tuple(r) for r in conn.execute("SELECT " + ",".join(q(r[1]) for r in chosen) + " FROM " + q(table))]
            data[table] = sorted(values, key=repr)
            fks[table] = sorted(list(conn.execute("PRAGMA foreign_key_list(" + q(table) + ")")), key=repr)
        objects = list(conn.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE type IN ('index','trigger','view') ORDER BY type,name"))
        return {"columns":cols, "rows":data, "foreign_keys":fks, "objects":objects}
    finally:
        conn.close()

def backup(src, dest):
    with closing(sqlite3.connect(pathlib.Path(src).resolve().as_uri() + "?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(dest)) as target:
            source.backup(target)

def equal(left, right, label):
    assert left == right, label + " differs: " + repr([(k, left.get(k), right.get(k)) for k in set(left) | set(right) if left.get(k) != right.get(k)])[:2000]

def migrate_case(app, source, work, label):
    target = str(work / (label + ".db"))
    backup(source, target)
    before = snapshot(target, omit_role=True)
    app.DB_PATH = target
    app.init_db()
    after = snapshot(target)
    assert "role" not in [r[0] for r in after["columns"]["vpcs"]], "physical role column remains"
    # v1.4 explicitly adds precisely these constraints to a clean legacy database.
    # Compare the full schema, not just a list of names: no old object may change.
    added = [
        ("index", "uq_links_pair", "links",
         "CREATE UNIQUE INDEX uq_links_pair ON links(min(a_vpc_id,b_vpc_id),max(a_vpc_id,b_vpc_id))"),
        ("index", "uq_devices_vpc_name", "devices",
         "CREATE UNIQUE INDEX uq_devices_vpc_name ON devices(vpc_id,trim(name))"),
        ("index", "uq_devices_link_cepe", "devices",
         "CREATE UNIQUE INDEX uq_devices_link_cepe ON devices(link_id,cepe) WHERE link_id IS NOT NULL AND cepe<>''"),
    ]
    expected_objects = sorted(set(before["objects"]).union(added), key=lambda obj: obj[:2])
    equal(dict(before, objects=expected_objects), after, "all tables/columns/rows/sequence/FK/indexes")
    app.init_db()
    equal(after, snapshot(target), "idempotent migration")
    with closing(app.db()) as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert not list(conn.execute("PRAGMA foreign_key_check")), "foreign_key_check failed"
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    return {"tables":{k:len(v) for k,v in after["rows"].items()}, "columns_compared":sum(map(len, after["columns"].values())), "role_removed":True, "sequence_preserved":True, "FK_integrity":"ok", "idempotent":True}

def fk_sequence_probe(app, source, work):
    target = str(work / "constraints.db")
    backup(source, target)
    app.DB_PATH = target
    app.init_db()
    with closing(app.db()) as conn:
        seq = dict(conn.execute("SELECT name,seq FROM sqlite_sequence"))
        for table in ("res_pools", "vpcs", "subnets", "links", "devices", "routes"):
            assert seq.get(table,0) >= conn.execute("SELECT coalesce(max(id),0) FROM " + q(table)).fetchone()[0]
        conn.execute("BEGIN")
        pool = conn.execute("INSERT INTO res_pools(name) VALUES (?)", ("__fk_pool__",)).lastrowid
        a = conn.execute("INSERT INTO vpcs(name,cidr,res_pool_id) VALUES (?,?,?)", ("__fk_a__","192.0.2.0/24",pool)).lastrowid
        b = conn.execute("INSERT INTO vpcs(name,cidr,res_pool_id) VALUES (?,?,?)", ("__fk_b__","198.51.100.0/24",pool)).lastrowid
        assert a > seq.get("vpcs",0)
        subnet = conn.execute("INSERT INTO subnets(vpc_id,name,cidr) VALUES (?,?,?)", (a,"__s__","192.0.2.0/25")).lastrowid
        link = conn.execute("INSERT INTO links(name,a_vpc_id,b_vpc_id) VALUES (?,?,?)", ("__l__",a,b)).lastrowid
        route = conn.execute("INSERT INTO routes(vpc_id,dest_cidr,link_id) VALUES (?,?,?)", (a,"203.0.113.0/24",link)).lastrowid
        device = conn.execute("INSERT INTO devices(vpc_id,subnet_id,name) VALUES (?,?,?)", (a,subnet,"__d__")).lastrowid
        conn.execute("INSERT INTO topo_pos(vpc_id,x,y) VALUES (?,?,?)", (a,1.25,-2.5))
        try:
            conn.execute("INSERT INTO subnets(vpc_id,name,cidr) VALUES (?,?,?)", (-1234567,"bad","10.0.0.0/24"))
            raise AssertionError("invalid FK accepted")
        except sqlite3.IntegrityError:
            pass
        conn.execute("DELETE FROM res_pools WHERE id=?", (pool,))
        assert conn.execute("SELECT res_pool_id FROM vpcs WHERE id=?",(a,)).fetchone()[0] is None
        conn.execute("DELETE FROM subnets WHERE id=?", (subnet,))
        assert conn.execute("SELECT subnet_id FROM devices WHERE id=?",(device,)).fetchone()[0] is None
        conn.execute("DELETE FROM links WHERE id=?", (link,))
        assert conn.execute("SELECT 1 FROM routes WHERE id=?",(route,)).fetchone() is None
        conn.execute("DELETE FROM vpcs WHERE id=?", (a,))
        assert conn.execute("SELECT 1 FROM devices WHERE id=?",(device,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM topo_pos WHERE vpc_id=?",(a,)).fetchone() is None
        assert not list(conn.execute("PRAGMA foreign_key_check"))
        conn.rollback()
    return {"insert_id_above_sequence":True,"invalid_FK_rejected":True,"SET_NULL":2,"CASCADE":"routes/devices/topo_pos", "probe_rolled_back":True}

def transaction_case(app, source, work):
    original_db=app.db
    phases=("CREATE TABLE vpcs_without_role", "INSERT INTO vpcs_without_role", "DROP TABLE vpcs", "ALTER TABLE vpcs_without_role", "COMMIT")
    evidence={}
    for index,phase in enumerate(phases):
        app.DB_PATH=str(work/("rollback-%d.db" % index)); backup(source,app.DB_PATH)
        before=snapshot(app.DB_PATH)
        class FaultConnection:
            def __init__(self, inner): self.inner=inner; self.fired=False
            def __getattr__(self, key): return getattr(self.inner,key)
            def execute(self, sql, *args):
                result=self.inner.execute(sql,*args)
                if sql.startswith(phase):
                    self.fired=True
                    raise RuntimeError("INJECTED AFTER "+phase)
                return result
            def commit(self):
                if phase == "COMMIT":
                    self.fired=True
                    raise RuntimeError("INJECTED BEFORE COMMIT")
                return self.inner.commit()
        holder=[]
        def fault_db():
            conn=FaultConnection(original_db()); holder.append(conn); return conn
        app.db=fault_db
        try:
            try:
                app.init_db()
                raise AssertionError("fault injection did not abort")
            except RuntimeError as error:
                assert "INJECTED" in str(error)
            assert holder and holder[0].fired
            equal(before,snapshot(app.DB_PATH),"full DDL/DML rollback at "+phase)
            with closing(sqlite3.connect(app.DB_PATH)) as conn:
                assert conn.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
                assert not list(conn.execute("PRAGMA foreign_key_check"))
            evidence[phase]="injected exception; every table/column/row/sequence/object unchanged"
        finally:
            app.db=original_db
    return evidence

def bad_fk_rollback(app, source, work):
    app.DB_PATH=str(work/"bad-foreign-key.db"); backup(source,app.DB_PATH)
    with closing(sqlite3.connect(app.DB_PATH)) as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("INSERT INTO subnets(vpc_id,name,cidr) VALUES (?,?,?)",(-1234567,"orphan","10.0.0.0/24"))
        conn.commit()
    before=snapshot(app.DB_PATH)
    try:
        app.init_db()
        raise AssertionError("invalid FK migration committed")
    except sqlite3.IntegrityError:
        pass
    equal(before,snapshot(app.DB_PATH),"invalid FK full rollback")
    return {"preexisting_bad_FK":"migration rejected and all schema/data/role restored"}

def csv_case(app, work):
    app.DB_PATH = str(work / "csv.db")
    app.init_db()
    old = ["name","cidr","region","tenant","env","role","transit","cloud","cloud_id","notes","ext_cidr","routing_domain","status"]
    new = [c for c in old if c != "role"]
    cnold = ["名称","主网段","地域","租户","环境","角色","允许中转","云厂商","云上 VPC ID","备注","扩展网段","路由域","状态"]
    cases = [("old-en",old,True),("old-cn",cnold,True),("old-headerless",old,False),("new-en",new,True),("new-cn",[c for c in cnold if c != "角色"],True),("new-reordered",list(reversed(new)),True),("new-headerless",new,False)]
    evidence = {}
    for i,(name,heads,header) in enumerate(cases):
        values = {"name":name,"cidr":"10.%d.0.0/16" % (100+i),"region":"华东","tenant":"甲","env":"dev","role":"hub","transit":"1","cloud":"aws","cloud_id":"vpc-x","notes":"逗号,引号\"","ext_cidr":"172.%d.0.0/16" % (20+i),"routing_domain":"VRF-X","status":"standby"}
        mapping = dict(zip(cnold,old))
        out = io.StringIO(); writer = csv.writer(out)
        if header: writer.writerow(heads)
        writer.writerow([values[mapping.get(h,h)] for h in heads])
        text = out.getvalue()
        before = snapshot(app.DB_PATH)
        preview = app.import_csv("vpc", text, dry_run=True)
        assert preview["inserted"] == 1 and not preview["errors"], repr(preview)
        equal(before,snapshot(app.DB_PATH),"CSV dry run")
        result = app.import_csv("vpc", text)
        assert result["inserted"] == 1 and not result["errors"], repr(result)
        with closing(app.db()) as conn:
            row = dict(conn.execute("SELECT * FROM vpcs WHERE name=?",(name,)).fetchone())
        for key in new:
            expected = 1 if key == "transit" else values[key]
            assert row[key] == expected, (name,key,row[key],expected)
        stable = snapshot(app.DB_PATH)
        duplicate = app.import_csv("vpc", text)
        assert duplicate["inserted"] == 0 and duplicate["skipped"] == 1
        equal(stable,snapshot(app.DB_PATH),"CSV duplicate")
        evidence[name] = "preview rollback + exact values + duplicate no overwrite"
    heads = next(csv.reader(io.StringIO(app.csv_export("vpcs").lstrip("\ufeff"))))
    assert "角色" not in heads and "role" not in heads
    template = app.template_csv("vpc")
    assert "角色" not in template and "spoke" not in template and "hub" not in template
    return evidence

class FakeSocket:
    def __init__(self, request): self.input=io.BytesIO(request); self.output=io.BytesIO()
    def makefile(self,*args,**kwargs): return self.input
    def sendall(self,data): self.output.write(data)
    def shutdown(self,*args): pass

def request(app, path, body=None, origin=None):
    payload = json.dumps(body,ensure_ascii=False).encode() if body is not None else b""
    method = "POST" if body is not None else "GET"
    headers = [method+" "+path+" HTTP/1.0", "Host: 127.0.0.1:19999", "Content-Length: "+str(len(payload)), "Content-Type: application/json"]
    if origin: headers.append("Origin: "+origin)
    wire = ("\r\n".join(headers)+"\r\n\r\n").encode()+payload
    sock=FakeSocket(wire)
    class Quiet(app.Handler):
        def log_message(self,*args): pass
    Quiet(sock,("127.0.0.1",12345),object())
    raw=sock.output.getvalue(); head,data=raw.split(b"\r\n\r\n",1)
    lines=head.decode().split("\r\n"); status=int(lines[0].split()[1])
    hdr={k.lower():v.strip() for k,v in (line.split(":",1) for line in lines[1:])}
    assert int(hdr["content-length"]) == len(data)
    return status,hdr,data

def export_case(app):
    node = {"id":"vpc-1","kind":"vpc","x":10,"y":20,"w":200,"h":80,"fillColor":"#102030","strokeColor":"#112233","textColor":"#FFFFFF","label":"华东 <&> VPC", "fontSize":12}
    other=dict(node,id="vpc-2",x=300,label="平级节点")
    edge={"id":"link-1","source":"vpc-1","target":"vpc-2","x1":210,"y1":60,"x2":300,"y2":60,"strokeColor":"#AABBCC","label":"专线 <&>"}
    desc={"pageW":640,"pageH":480,"background":"#102030","nodes":[node,other],"edges":[edge]}
    evidence={}
    for fmt,mime in (("drawio","application/xml"),("vsdx","application/vnd.ms-visio.drawing")):
        status,headers,data=request(app,"/api/topo/export",{"format":fmt,"desc":desc})
        assert status == 200, (status,data)
        assert headers["content-type"].split(";")[0] == mime
        assert headers["content-disposition"] == 'attachment; filename="topology.'+fmt+'"'
        if fmt == "drawio":
            root=ET.fromstring(data); assert root.tag == "mxfile"
            assert len(root.findall(".//mxCell[@vertex='1']")) == 2
            assert len(root.findall(".//mxCell[@edge='1']")) == 1
            assert any(cell.get("value") == node["label"] for cell in root.iter("mxCell"))
        else:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                assert z.testzip() is None
                assert {"[Content_Types].xml","visio/document.xml","visio/pages/pages.xml","visio/pages/page1.xml"} <= set(z.namelist())
                for name in z.namelist(): ET.fromstring(z.read(name))
                page=ET.fromstring(z.read("visio/pages/page1.xml"))
                ns={"v":"http://schemas.microsoft.com/office/visio/2012/main"}
                labels=[n.text for n in page.findall(".//v:Text",ns)]
                assert node["label"] in labels and edge["label"] in labels
        evidence[fmt]={"status":status,"mime":mime,"bytes":len(data),"structure":"valid"}
    poly=[{"x":210,"y":60},{"x":240,"y":60},{"x":240,"y":120},{"x":300,"y":120}]
    poly_desc=dict(desc,edges=[dict(edge,points=poly,dashed=True)])
    for fmt in ("drawio","vsdx"):
        status,_,data=request(app,"/api/topo/export",{"format":fmt,"desc":poly_desc})
        assert status==200,(fmt,status,data)
        if fmt=="drawio":
            root=ET.fromstring(data)
            cell=root.find(".//mxCell[@edge='1']")
            assert "dashed=1;" in cell.get("style","")
            waypoints=cell.findall("./mxGeometry/Array/mxPoint")
            assert [(float(p.get("x")),float(p.get("y"))) for p in waypoints]==[(240.,60.),(240.,120.)]
            assert cell.get("source")=="2" and cell.get("target")=="3"
            evidence[fmt]["polyline"]="2 exact mxPoint waypoints, attached endpoints, dashed=1"
        else:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                page=ET.fromstring(z.read("visio/pages/page1.xml"))
                ns={"v":"http://schemas.microsoft.com/office/visio/2012/main"}
                shapes=page.findall("./v:Shapes/v:Shape",ns)
                shape=next(s for s in shapes if s.find("v:Text",ns) is not None and s.find("v:Text",ns).text==edge["label"])
                assert shape.find("v:Cell[@N='LinePattern']",ns).get("V")=="2"
                rows=shape.findall("v:Section[@N='Geometry']/v:Row",ns)
                assert [r.get("T") for r in rows]==["MoveTo","LineTo","LineTo","LineTo"]
                points=[(float(r.find("v:Cell[@N='X']",ns).get("V")),float(r.find("v:Cell[@N='Y']",ns).get("V"))) for r in rows]
                assert points==[(0.,60/96),(30/96,60/96),(30/96,0.),(90/96,0.)],points
                evidence[fmt]["polyline"]="3 exact LineTo rows and LinePattern=2"
    for points in ([{"x":0,"y":0}],[{"x":0,"y":0}]*1001,[{"x":0,"y":0},None],[{"x":0,"y":0},{"x":float("nan"),"y":1}]):
        assert request(app,"/api/topo/export",{"format":"drawio","desc":dict(desc,edges=[dict(edge,points=points)])})[0]==400
    for count in (2,1000):
        points=[{"x":i,"y":i%2} for i in range(count)]
        assert request(app,"/api/topo/export",{"format":"drawio","desc":dict(desc,edges=[dict(edge,points=points)])})[0]==200
    evidence["polyline_validation"]="2/1000 points accepted; 1/1001/non-object/NaN rejected"
    for fmt in ("png","jpg"):
        status,_,_=request(app,"/api/topo/export",{"format":fmt,"desc":desc})
        assert status == 400, (fmt,status)
        evidence[fmt]={"backend":400,"contract":"browser-local raster; browser verification required"}
    for bad in ({"format":"drawio","desc":{}},{"format":"exe","desc":desc},{"format":"drawio","desc":dict(desc,nodes=[])}):
        assert request(app,"/api/topo/export",bad)[0] == 400
    assert request(app,"/api/topo/export",{"format":"drawio","desc":desc},origin="https://evil.invalid")[0] == 403
    return evidence

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app",required=True)
    parser.add_argument("--baseline-db",required=True)
    parser.add_argument("--old-app",default=str(pathlib.Path(__file__).with_name("baseline_app.py")))
    parser.add_argument("--report",default=str(pathlib.Path(__file__).with_name("report.json")))
    args=parser.parse_args()
    baseline=pathlib.Path(args.baseline_db).resolve()
    temporary_roots = {pathlib.Path(tempfile.gettempdir()).resolve()}
    if os.name != "nt":
        temporary_roots.add(pathlib.Path("/tmp").resolve())
    if not any(root in baseline.parents for root in temporary_roots):
        raise ValueError("baseline must be explicit isolated temporary copy")
    source_root = pathlib.Path(args.app).resolve().parent
    if source_root in baseline.parents:
        raise ValueError("baseline cannot be inside the application source directory")
    if not baseline.is_file():
        raise ValueError("baseline must be an existing isolated database file")
    before_hash=digest(baseline)
    os.environ["PYTHONDONTWRITEBYTECODE"]="1"; sys.dont_write_bytecode=True
    with tempfile.TemporaryDirectory(prefix="vpc-flat-cases-") as temporary:
        work=pathlib.Path(temporary)
        os.environ["VPC_IPAM_DB"]=str(work/"unopened.db")
        app=load(args.app,"flat_app"); old=load(args.old_app,"old_app")
        old.DB_PATH=str(work/"synthetic-old.db"); old.init_db(demo=True)
        with closing(old.db()) as conn:
            conn.execute("INSERT INTO topo_pos(vpc_id,x,y) SELECT id,123.125,-987.875 FROM vpcs")
            conn.execute("CREATE INDEX verify_vpcs_region ON vpcs(region)")
            conn.execute("CREATE TRIGGER verify_vpcs_update AFTER UPDATE OF region ON vpcs BEGIN INSERT OR REPLACE INTO meta(k,v) VALUES ('trigger-fired',new.region); END")
            conn.execute("UPDATE vpcs SET notes=?,routing_domain=?,status=? WHERE id=(SELECT min(id) FROM vpcs)",( "中文,\"quotes\"\n多行\t尾巴", "VRF-生产", "standby"))
            conn.execute("INSERT INTO meta(k,v) VALUES (?,?)",("__verify__","Unicode 空格 🌐"))
            conn.execute("UPDATE sqlite_sequence SET seq=seq+1000")
            conn.commit()
        check("real-copy exact migration",lambda:migrate_case(app,str(baseline),work,"real"))
        check("synthetic exact migration",lambda:migrate_case(app,old.DB_PATH,work,"synthetic"))
        check("sequence and foreign key actions",lambda:fk_sequence_probe(app,old.DB_PATH,work))
        check("transaction injected failures",lambda:transaction_case(app,old.DB_PATH,work))
        check("bad foreign key migration rollback",lambda:bad_fk_rollback(app,old.DB_PATH,work))
        check("legacy/new CSV contracts",lambda:csv_case(app,work))
        check("four-format endpoint contracts",lambda:export_case(app))
    check("input baseline unchanged",lambda: {"sha256":before_hash,"unchanged":True} if digest(baseline)==before_hash else (_ for _ in ()).throw(AssertionError("baseline modified")))
    report={"app":str(pathlib.Path(args.app).resolve()),"app_sha256":digest(args.app),"baseline":str(baseline),"baseline_sha256":before_hash,"passed":sum(r["ok"] for r in RESULTS),"failed":sum(not r["ok"] for r in RESULTS),"results":RESULTS,"runtime":"no network, no listener; TemporaryDirectory cleaned"}
    pathlib.Path(args.report).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print("REPORT",args.report,"PASS",report["passed"],"FAIL",report["failed"])
    return int(bool(report["failed"]))

if __name__ == "__main__": sys.exit(main())
