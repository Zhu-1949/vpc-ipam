#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""vpc-ipam —— 轻量级 VPC 地址与互联拓扑台账（纯 Python 标准库，零依赖）

启动:  python3 app.py --port 8848
打开:  http://127.0.0.1:8848
"""

import argparse
import base64
import csv
import io
import ipaddress
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import threading
import webbrowser
import zipfile
from contextlib import closing
from datetime import datetime
from itertools import chain
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse
from xml.etree import ElementTree as ET

APP_NAME = "vpc-ipam"
SMOKE_ID = os.environ.get("VPC_IPAM_SMOKE_ID", "")

# 打包成单文件 exe / .app 后，PyInstaller 会把资源解压到临时目录（退出即删），
# 所以「程序资源」和「用户数据」必须分开定位，否则用户关掉程序数据就静默丢了。
FROZEN = bool(getattr(sys, "frozen", False))
# 资源目录：打包后指向解压出来的临时目录，源码运行时就是本文件所在目录
RES_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))

# 源码和安装包使用同一份资源，不从启动环境猜版本。缺失时由 main 走原生报错。
try:
    with open(os.path.join(RES_DIR, "VERSION"), encoding="ascii") as f:
        VERSION = f.read().strip()
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:[.](?:0|[1-9][0-9]*)){2}", VERSION):
        raise ValueError("版本格式应为 X.Y.Z")
except (OSError, ValueError) as exc:
    VERSION = ""
    VERSION_ERROR = str(exc)


def _user_data_dir():
    """用户数据目录（跨平台），可用 VPC_IPAM_HOME 覆盖。"""
    env = os.environ.get("VPC_IPAM_HOME")
    if env:
        return env
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support", APP_NAME)
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
        return os.path.join(base, APP_NAME)
    return os.path.join(home, ".local", "share", APP_NAME)


BASE_DIR = RES_DIR
# 源码运行：数据库留在项目目录（老行为不变，方便开发）；
# 打包运行：数据库写用户目录，避免随临时目录一起被清掉。
_DEFAULT_DB_DIR = _user_data_dir() if FROZEN else BASE_DIR
DB_PATH = os.environ.get("VPC_IPAM_DB") or os.path.join(_DEFAULT_DB_DIR, "vpc_ipam.db")
WEB_DIR = os.path.join(RES_DIR, "web")
WRITE_LOCK = threading.Lock()
# 单个请求体上限（字节）。台账类写入都是小 JSON，8MB 已经非常宽松。
MAX_BODY = 8 * 1024 * 1024
# 上传时另计 Base64 与 JSON；确认导入时允许解码后的 UTF-8 文本与转义开销。
MAX_IMPORT_FILE = 8 * 1024 * 1024
MAX_UPLOAD_BODY = 12 * 1024 * 1024
MAX_IMPORT_BODY = 32 * 1024 * 1024
# 结构化拓扑导出单独限流，位图由浏览器本地生成
MAX_EXPORT_BODY = 64 * 1024 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS res_pools (
  id    INTEGER PRIMARY KEY AUTOINCREMENT,
  name  TEXT NOT NULL UNIQUE,
  notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS vpcs (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  name       TEXT NOT NULL UNIQUE,
  cidr       TEXT NOT NULL,
  ext_cidr   TEXT NOT NULL DEFAULT '',
  routing_domain TEXT NOT NULL DEFAULT '',
  region     TEXT NOT NULL DEFAULT '',
  tenant     TEXT NOT NULL DEFAULT '',
  env        TEXT NOT NULL DEFAULT 'prod',
  transit    INTEGER NOT NULL DEFAULT 0,
  cloud      TEXT NOT NULL DEFAULT '',
  cloud_id   TEXT NOT NULL DEFAULT '',
  status     TEXT NOT NULL DEFAULT 'active',
  res_pool_id INTEGER REFERENCES res_pools(id) ON DELETE SET NULL,
  notes      TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS subnets (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  vpc_id  INTEGER NOT NULL REFERENCES vpcs(id) ON DELETE CASCADE,
  name    TEXT NOT NULL,
  cidr    TEXT NOT NULL,
  az      TEXT NOT NULL DEFAULT '',
  purpose TEXT NOT NULL DEFAULT '',
  notes   TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS links (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  name      TEXT NOT NULL DEFAULT '',
  kind      TEXT NOT NULL DEFAULT 'peering',
  a_vpc_id  INTEGER REFERENCES vpcs(id) ON DELETE CASCADE,
  b_vpc_id  INTEGER REFERENCES vpcs(id) ON DELETE CASCADE,
  bandwidth TEXT NOT NULL DEFAULT '',
  status    TEXT NOT NULL DEFAULT 'active',
  notes     TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS topo_pos (
  vpc_id INTEGER PRIMARY KEY REFERENCES vpcs(id) ON DELETE CASCADE,
  x      REAL NOT NULL,
  y      REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
  k TEXT PRIMARY KEY,
  v TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS devices (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  name      TEXT NOT NULL,
  kind      TEXT NOT NULL DEFAULT 'switch',
  vpc_id    INTEGER NOT NULL REFERENCES vpcs(id) ON DELETE CASCADE,
  subnet_id INTEGER REFERENCES subnets(id) ON DELETE SET NULL,
  ip        TEXT NOT NULL DEFAULT '',
  model     TEXT NOT NULL DEFAULT '',
  status    TEXT NOT NULL DEFAULT 'active',
  notes     TEXT NOT NULL DEFAULT '',
  dx        REAL NOT NULL DEFAULT 0,
  dy        REAL NOT NULL DEFAULT 0,
  link_id   INTEGER REFERENCES links(id) ON DELETE CASCADE,
  cepe      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_devices_vpc ON devices(vpc_id);
CREATE TABLE IF NOT EXISTS routes (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  vpc_id    INTEGER NOT NULL REFERENCES vpcs(id) ON DELETE CASCADE,
  dest_cidr TEXT NOT NULL,
  link_id   INTEGER REFERENCES links(id) ON DELETE CASCADE,
  next_hop  TEXT NOT NULL DEFAULT '',
  metric    INTEGER NOT NULL DEFAULT 100,
  status    TEXT NOT NULL DEFAULT 'active',
  notes     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_routes_vpc ON routes(vpc_id);
CREATE INDEX IF NOT EXISTS idx_routes_link ON routes(link_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_routes_dest ON routes(vpc_id,dest_cidr);
"""

FIELDS = {
    "vpc":    ["name", "cidr", "ext_cidr", "routing_domain", "region", "tenant", "env", "transit", "cloud",
               "cloud_id", "status", "res_pool_id", "notes"],
    "res_pool": ["name", "notes"],
    "subnet": ["vpc_id", "name", "cidr", "az", "purpose", "notes"],
    "link":   ["name", "kind", "a_vpc_id", "b_vpc_id", "bandwidth", "status", "notes"],
    "device": ["name", "kind", "vpc_id", "subnet_id", "ip", "model", "status", "notes", "dx", "dy"],
    "route":  ["vpc_id", "dest_cidr", "link_id", "next_hop", "metric", "status", "notes"],
}
TABLE = {"res_pool": "res_pools", "vpc": "vpcs",
         "subnet": "subnets", "link": "links", "device": "devices", "route": "routes"}

CEPE_KINDS = ("vpn", "cn2_1124", "cloud_dedicated")
CEPE_KEYS = ("a_ce", "a_pe", "b_ce", "b_pe")
CEPE_LABELS = {"a_ce": "A 端 CE", "a_pe": "A 端 PE", "b_ce": "B 端 CE", "b_pe": "B 端 PE"}


def db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _migrate_vpc_role(conn):
    """在初始化事务内重建旧表；关闭 FK 后换表，不触发关联记录的级联删除。"""
    existing = {r["name"] for r in conn.execute("PRAGMA table_xinfo(vpcs)")}
    if not existing:  # 兼容尚未支持 table_xinfo 的 SQLite。
        existing = {r["name"] for r in conn.execute("PRAGMA table_info(vpcs)")}
    if "role" not in existing:
        return
    unexpected = existing.difference(FIELDS["vpc"], {"id", "created_at", "role"})
    if unexpected:
        raise ValueError("旧库含自定义 VPC 字段，已停止迁移：" + ", ".join(sorted(unexpected)))
    objects = conn.execute(
        "SELECT sql FROM sqlite_master WHERE tbl_name='vpcs' "
        "AND type IN ('index','trigger') AND sql IS NOT NULL").fetchall()
    old_seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='vpcs'").fetchone()
    # 使用与新库相同的定义，避免依赖 SQLite 新版本的 DROP COLUMN。
    definition = SCHEMA.split("CREATE TABLE IF NOT EXISTS vpcs (", 1)[1].split(
        "CREATE TABLE IF NOT EXISTS subnets (", 1)[0]
    conn.execute("CREATE TABLE vpcs_without_role (" + definition)
    columns = ",".join(["id"] + FIELDS["vpc"] + ["created_at"])
    conn.execute("INSERT INTO vpcs_without_role (" + columns + ") SELECT " + columns + " FROM vpcs")
    conn.execute("DROP TABLE vpcs")
    conn.execute("ALTER TABLE vpcs_without_role RENAME TO vpcs")
    for obj in objects:
        conn.execute(obj["sql"])
    # 显式插入只会恢复当前最大 ID；还必须保全已删除记录留下的高水位。
    if old_seq is not None:
        cur = conn.execute("UPDATE sqlite_sequence SET seq=MAX(seq,?) WHERE name='vpcs'",
                           (old_seq["seq"],))
        if not cur.rowcount:
            conn.execute("INSERT INTO sqlite_sequence(name,seq) VALUES('vpcs',?)", (old_seq["seq"],))


def init_db(demo=False):
    with closing(db()) as conn:
        _init_db(conn, demo)


def _ensure_write_indexes(conn):
    """旧库只跳过有历史重复的那项约束，不删改旧行；修复后下次启动会补齐。"""
    indexes = (
        ("uq_links_pair", "links", "min(a_vpc_id,b_vpc_id),max(a_vpc_id,b_vpc_id)", ""),
        ("uq_devices_vpc_name", "devices", "vpc_id,trim(name)", ""),
        ("uq_devices_link_cepe", "devices", "link_id,cepe", " WHERE link_id IS NOT NULL AND cepe<>''"),
    )
    for name, table, keys, where in indexes:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (name,)).fetchone():
            continue
        # 空端点不参与 SQLite 的唯一性比较。
        check = " WHERE a_vpc_id IS NOT NULL AND b_vpc_id IS NOT NULL" if table == "links" else where
        if conn.execute("SELECT 1 FROM " + table + check + " GROUP BY " + keys +
                        " HAVING COUNT(*)>1 LIMIT 1").fetchone():
            continue
        conn.execute("CREATE UNIQUE INDEX " + name + " ON " + table + "(" + keys + ")" + where)


def _init_db(conn, demo):
    try:
        # PRAGMA foreign_keys 在事务中切换无效，必须先关闭再开启原子升级事务。
        # 只影响当前连接；正常 API 连接始终由 db() 开启外键。
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
        # 老库平滑升级：补 transit 列（SQLite 不支持 ADD COLUMN IF NOT EXISTS）
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(vpcs)")}
        need_res = "res_pool_id" not in cols
        if "transit" not in cols:
            conn.execute("ALTER TABLE vpcs ADD COLUMN transit INTEGER NOT NULL DEFAULT 0")
        if "ext_cidr" not in cols:
            conn.execute("ALTER TABLE vpcs ADD COLUMN ext_cidr TEXT NOT NULL DEFAULT ''")
        if "routing_domain" not in cols:
            conn.execute("ALTER TABLE vpcs ADD COLUMN routing_domain TEXT NOT NULL DEFAULT ''")
        if need_res:
            conn.execute("ALTER TABLE vpcs ADD COLUMN res_pool_id INTEGER REFERENCES res_pools(id) ON DELETE SET NULL")
        _migrate_vpc_role(conn)
        dcols = {row["name"] for row in conn.execute("PRAGMA table_info(devices)")}
        if "link_id" not in dcols:
            conn.execute("ALTER TABLE devices ADD COLUMN link_id INTEGER REFERENCES links(id) ON DELETE CASCADE")
        if "cepe" not in dcols:
            conn.execute("ALTER TABLE devices ADD COLUMN cepe TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_devices_link ON devices(link_id)")
        _ensure_write_indexes(conn)
        # 首次启动空库；只为显式演示和旧库迁移准备默认资源池。
        if (demo or (need_res and conn.execute("SELECT 1 FROM vpcs LIMIT 1").fetchone())) and conn.execute("SELECT COUNT(*) c FROM res_pools").fetchone()["c"] == 0:
            for nm, note in (("上海4", "默认资源池"), ("苏州", ""), ("内蒙3", "")):
                conn.execute("INSERT INTO res_pools(name,notes) VALUES(?,?)", (nm, note))
        # 老库升级：已有 VPC 统一落到上海4，避免出现「资源池未归属」
        if need_res:
            conn.execute("UPDATE vpcs SET res_pool_id=(SELECT id FROM res_pools WHERE name='上海4') "
                         "WHERE res_pool_id IS NULL")
        if demo and not conn.execute("SELECT 1 FROM vpcs LIMIT 1").fetchone():
            seed(conn)
        if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise sqlite3.IntegrityError("数据库升级失败：存在无效的外键关联，已回滚")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def seed(conn):
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    vpcs = [
        ("sec-hub-01",  "10.0.0.0/20",  "华东1", "安全中心", "prod", "aliyun", "vpc-hub-01", "核心安全 VPC，东西向引流；作为中转节点", 1),
        ("biz-a-prod",  "10.0.16.0/20", "华东1", "业务A",    "prod", "aliyun", "vpc-a-prod", "业务A 生产", 0),
        ("biz-b-prod",  "10.0.32.0/20", "华东1", "业务B",    "prod", "aliyun", "vpc-b-prod", "业务B 生产", 0),
        ("biz-a-test",  "10.0.48.0/20", "华东1", "业务A",    "test", "aliyun", "vpc-a-test", "业务A 测试", 0),
        ("app-c-prod",  "10.1.0.0/20",  "华东2", "业务C",    "prod", "aliyun", "vpc-c-prod", "跨地域，走云专网", 0),
        ("bigdata-d",   "10.2.0.0/20",  "华北2", "数据",     "prod", "aliyun", "vpc-d-prod", "", 0),
    ]
    for v in vpcs:
        conn.execute(
            "INSERT INTO vpcs(name,cidr,region,tenant,env,cloud,cloud_id,status,notes,transit,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (v[0], v[1], v[2], v[3], v[4], v[5], v[6], "active", v[7], v[8], now))
    conn.execute("UPDATE vpcs SET res_pool_id=(SELECT id FROM res_pools WHERE name='上海4') "
                 "WHERE res_pool_id IS NULL")
    subs = [
        ("sec-hub-01", "untrust", "10.0.0.0/24",  "az1", "南北向入口"),
        ("sec-hub-01", "trust",   "10.0.1.0/24",  "az1", "东西向引流"),
        ("sec-hub-01", "dmz",     "10.0.2.0/24",  "az2", "对外发布区"),
        ("sec-hub-01", "mgmt",    "10.0.3.0/24",  "az2", "管理口 + HA 心跳"),
        ("biz-a-prod", "web",     "10.0.16.0/24", "az1", ""),
        ("biz-a-prod", "app",     "10.0.17.0/24", "az2", ""),
        ("biz-a-prod", "db",      "10.0.18.0/24", "az1", ""),
        ("biz-b-prod", "web",     "10.0.32.0/24", "az1", ""),
        ("biz-b-prod", "app",     "10.0.33.0/24", "az2", ""),
        ("app-c-prod", "default", "10.1.0.0/24",  "az1", ""),
    ]
    for s in subs:
        conn.execute("INSERT INTO subnets(vpc_id,name,cidr,az,purpose,notes) "
                     "SELECT id,?,?,?,?,? FROM vpcs WHERE name=?", (s[1], s[2], s[3], s[4], "", s[0]))
    links = [
        ("hub<->biz-a-prod", "peering",        "sec-hub-01", "biz-a-prod", "",     "active"),
        ("hub<->biz-b-prod", "peering",        "sec-hub-01", "biz-b-prod", "",     "active"),
        ("hub<->biz-a-test", "peering",        "sec-hub-01", "biz-a-test", "",     "active"),
        ("hub<->app-c-prod", "cloud_dedicated", "sec-hub-01", "app-c-prod", "1000M", "active"),
        ("hub<->bigdata-d",  "cn2_1124",       "sec-hub-01", "bigdata-d",  "",     "active"),
        ("biz-a-prod<->biz-b-prod 直连", "peering", "biz-a-prod", "biz-b-prod", "1000M", "active"),
        ("bigdata-d<->app-c-prod",       "peering", "bigdata-d",  "app-c-prod", "",      "active"),
    ]
    for name, kind, a, b, bw, st in links:
        conn.execute("INSERT INTO links(name,kind,a_vpc_id,b_vpc_id,bandwidth,status,notes) "
                     "SELECT ?,?,(SELECT id FROM vpcs WHERE name=?),(SELECT id FROM vpcs WHERE name=?),?,?,?",
                     (name, kind, a, b, bw, st, ""))
    # 静态路由：演示库按「每条互联两端各一条直连路由」预置，另加两条经 hub 的中转路由。
    # 运行期不会自动生成任何路由，全部由用户在「静态路由」页手工维护。
    # 每条互联两端各补「对端实际子网」的直连路由：演示库按子网级路由建，
    # 因为真正出现在转发表里的是子网，不是 VPC 容器网段（见 README「只管子网」）。
    for lname, _kind, _a, _b, _bw, _st in links:
        conn.execute(
            "INSERT INTO routes(vpc_id,dest_cidr,link_id,next_hop,metric,status,notes) "
            "SELECT l.a_vpc_id, s.cidr, l.id, '', 100, 'active', '演示：直连路由' "
            "FROM links l JOIN subnets s ON s.vpc_id=l.b_vpc_id WHERE l.name=?", (lname,))
        conn.execute(
            "INSERT INTO routes(vpc_id,dest_cidr,link_id,next_hop,metric,status,notes) "
            "SELECT l.b_vpc_id, s.cidr, l.id, '', 100, 'active', '演示：直连路由' "
            "FROM links l JOIN subnets s ON s.vpc_id=l.a_vpc_id WHERE l.name=?", (lname,))
    conn.execute("INSERT INTO routes(vpc_id,dest_cidr,link_id,next_hop,metric,status,notes) "
                 "SELECT vp.id, s.cidr, l.id, '', 100, 'active', '演示：经 hub 中转' "
                 "FROM vpcs vp, vpcs vb, subnets s, links l "
                 "WHERE vp.name='app-c-prod' AND vb.name='biz-b-prod' AND s.vpc_id=vb.id "
                 "AND l.name='hub<->app-c-prod'")
    conn.execute("INSERT INTO routes(vpc_id,dest_cidr,link_id,next_hop,metric,status,notes) "
                 "SELECT vp.id, s.cidr, l.id, '', 100, 'active', '演示：经 hub 中转' "
                 "FROM vpcs vp, vpcs vb, subnets s, links l "
                 "WHERE vp.name='biz-b-prod' AND vb.name='app-c-prod' AND s.vpc_id=vb.id "
                 "AND l.name='hub<->biz-b-prod'")
    devices = [
        ("fw-hub-01",  "firewall", "sec-hub-01", "untrust", "10.0.0.10",  "PA-5220",      -62, 8, "互联网边界"),
        ("core-sw-01", "switch",   "sec-hub-01", "trust",   "10.0.1.11",  "C9500-24Y4C",    0, 8, "trust 区核心交换"),
        ("dmz-fw-02",  "firewall", "sec-hub-01", "dmz",     "10.0.2.10",  "PA-3220",       62, 8, "DMZ 边界"),
        ("sw-a-01",    "switch",   "biz-a-prod", "web",     "10.0.16.11", "S5735-L24T4X",   0, 8, "业务A 接入"),
        ("rt-b-01",    "router",   "biz-b-prod", "web",     "10.0.32.1",  "AR6140",         0, 8, "业务B 出口"),
    ]
    for name, kind, vname, sname, ip, model, dx, dy, notes in devices:
        conn.execute(
            "INSERT INTO devices(name,kind,vpc_id,subnet_id,ip,model,status,notes,dx,dy) "
            "SELECT ?,?,(SELECT id FROM vpcs WHERE name=?),"
            "(SELECT s.id FROM subnets s JOIN vpcs v ON v.id=s.vpc_id WHERE v.name=? AND s.name=?),"
            "?,?,'active',?,?,?",
            (name, kind, vname, vname, sname, ip, model, notes, dx, dy))
    # 演示的 cloud_dedicated / cn2_1124 互联也带上 4 个 CE/PE 地址，与正常保存一致（自动生成 8 台 router 设备）
    for lname, addrs in [
        ("hub<->app-c-prod", {"a_ce": "192.0.2.1", "a_pe": "192.0.2.2", "b_ce": "192.0.2.3", "b_pe": "192.0.2.4"}),
        ("hub<->bigdata-d",  {"a_ce": "198.51.100.1", "a_pe": "198.51.100.2", "b_ce": "198.51.100.3", "b_pe": "198.51.100.4"}),
    ]:
        lrow = conn.execute("SELECT id,a_vpc_id,b_vpc_id FROM links WHERE name=?", (lname,)).fetchone()
        _sync_cepe_devices(conn, lrow["id"], lrow["a_vpc_id"], lrow["b_vpc_id"], addrs)


def _net(cidr):
    try:
        return ipaddress.ip_network(str(cidr).strip(), strict=False)
    except Exception:
        return None


def _sub_of(a, b):
    return a is not None and b is not None and a.version == b.version and a.subnet_of(b)


def _ip(s):
    try:
        return ipaddress.ip_address(str(s).strip())
    except Exception:
        return None


def _ip_host(s):
    """读取纯 IP 或带前缀的主机地址，保留旧 IPv6 供体检；写入另做 IPv4 校验。"""
    t = str(s or "").strip()
    if not t:
        return None
    if "/" in t:
        try:
            return ipaddress.ip_interface(t).ip
        except ValueError:
            return None
    return _ip(t)


def _cepe_ip(s):
    """CE/PE 地址：合法 IPv4，允许带 /掩码；带掩码保留规范化写法，不带掩码只存 IP。"""
    t = str(s or "").strip()
    if not t:
        return None
    try:
        iface = ipaddress.ip_interface(t)
    except Exception:
        return None
    if iface.version != 4:
        return None
    return str(iface) if "/" in t else str(iface.ip)


def _ip_in(addr, net):
    """地址是否落在网段内；addr 为 None 或类型不匹配时返回 False。"""
    try:
        return addr.version == net.version and addr in net
    except (AttributeError, TypeError):
        return False


def _domain(v):
    """路由域标签，空值归到 default。标签不同不代表已实施隔离。"""
    d = str((v or {}).get("routing_domain") or "").strip()
    return d or "default"


def _route_next_key(r):
    """路由的下一跳身份：优先看互联，其次看手填网关。相同下一跳的包含关系不算冲突。"""
    if (r or {}).get("link_id"):
        return ("link", str(r["link_id"]))
    return ("gw", str((r or {}).get("next_hop") or "").strip())


def _vpc_nets(vpcs):
    """VPC 自己声明的主网段/扩展网段，不包含子网。"""
    out = {}
    for v in vpcs or []:
        nets = []
        for raw in (v.get("cidr"), v.get("ext_cidr")):
            n = _net(raw)
            if n is not None:
                nets.append(n)
        out[v["id"]] = nets
    return out


class _PrefixOwners:
    """每个 VPC 单独合并相邻子网；按掩码和网络地址查找，不能跨所有者拼接。"""

    def __init__(self, nets_by_vpc):
        self.by_mask = {}
        self.starts = []
        for vid, nets in nets_by_vpc.items():
            for net in ipaddress.collapse_addresses(nets):
                start = int(net.network_address)
                bucket = self.by_mask.setdefault(int(net.netmask), {})
                bucket.setdefault(start, set()).add(vid)
                self.starts.append(start)
        self.starts.sort()

    def covering(self, dest):
        """完整覆盖目标的所有 VPC，最多查 IPv4 的 33 个前缀长度。"""
        if dest.version != 4:
            return set()
        start, mask = int(dest.network_address), int(dest.netmask)
        owners = set()
        for m, bucket in self.by_mask.items():
            if m <= mask:
                owners.update(bucket.get(start & m, ()))
        return owners

    def starts_in(self, dest):
        """更具体的前缀也算相交，但不能据此认定整段直达。"""
        from bisect import bisect_left
        if dest.version != 4:
            return False
        i = bisect_left(self.starts, int(dest.network_address))
        return i < len(self.starts) and self.starts[i] <= int(dest.broadcast_address)


class _RouteSpace:
    """路径和体检共用的 IPv4 归属索引；保留未合并的原始地址段逐一验证回程。"""

    def __init__(self, vnets, subnets, sn=None):
        ranges = {vid: [n for n in nets if n.version == 4] for vid, nets in vnets.items()}
        self.subnets = {vid: [] for vid in ranges}
        for s in subnets or []:
            vid = s.get("vpc_id")
            n = sn.get(s["id"]) if sn is not None else _net(s.get("cidr"))
            if vid in ranges and n is not None and n.version == 4:
                self.subnets[vid].append(n)
        self.sources = {vid: self.subnets[vid] or nets for vid, nets in ranges.items()}
        self.real = _PrefixOwners(self.subnets)
        self.ranges = _PrefixOwners(ranges)

    def owners(self, dest, allow_container=False):
        owners = self.real.covering(dest)
        # 去程必须有真实子网；体检仅在整段没有实际子网时才允许无子网 VPC 回退。
        if owners or not allow_container or self.real.starts_in(dest):
            return owners
        return {vid for vid in self.ranges.covering(dest) if not self.subnets[vid]}


def _route_index(routes):
    """目的和下一跳只解析一次；旧 IPv6 记录留在台账，由 LEGACY_IPV6 单独提示。"""
    parsed, active = [], {}
    for r in routes or []:
        n = _net(r.get("dest_cidr"))
        gw = _net(r["next_hop"]) if r.get("next_hop") else None
        if (n is not None and n.version != 4) or (gw is not None and gw.version != 4):
            continue
        parsed.append((r, n))
        if n is not None and r.get("status") == "active":
            active.setdefault(r.get("vpc_id"), []).append((r, n))
    return parsed, active


def _best_route(routes, dest):
    """按最长前缀选一条路由；同前缀再按 metric、id 稳定排序。
    返回 (route, route_net, partial)。partial 表示目标段只被更具体的路由部分覆盖。"""
    best = None
    partial = False
    for r, rn in routes:
        if rn.version != dest.version:
            continue
        if dest.subnet_of(rn):
            try:
                metric = int(r.get("metric", 100))
            except (TypeError, ValueError, OverflowError):
                metric = 100
            key = (rn.prefixlen, -metric, -int(r.get("id") or 0))
            if best is None or key > best[0]:
                best = (key, r, rn)
        elif dest.overlaps(rn):
            partial = True
    if best is not None:
        return best[1], best[2], False
    return None, None, partial


def _overlapping_vpcs(dest, vpcs, vnets):
    """和目标前缀有交叠的 VPC（用于解释“在 VPC 网段内但没有子网承载”）。"""
    found = []
    for v in vpcs or []:
        for n in vnets.get(v["id"], []):
            if n.version != dest.version:
                continue
            try:
                if dest.overlaps(n):
                    found.append(v)
                    break
            except TypeError:
                continue
    return found


def _target_net(raw):
    """单个 IPv4 自动补 /32；带斜杠的允许主机位。"""
    s = str(raw or "").strip()
    if not s:
        return None, "请输入 IP 或网段"
    if len(s) > 80:
        return None, "输入过长，最多 80 个字符"
    try:
        n = ipaddress.ip_network(s, strict=False)
        if n.version != 4:
            return None, "路径检查仅支持 IPv4 地址或网段"
        return n, ""
    except ValueError:
        return None, "IP/网段格式不正确，例如 10.0.1.25 或 10.0.1.0/24"


def _covering_subnet(dest, subnets, vpc_id):
    for s in subnets or []:
        if vpc_id is not None and s.get("vpc_id") != vpc_id:
            continue
        n = _net(s.get("cidr"))
        if n is None or n.version != dest.version:
            continue
        try:
            if dest.subnet_of(n):
                return s
        except TypeError:
            continue
    return None


def _device_at(dest, devices, vpc_id):
    """目标正好是单个 IP 时，找对应设备；网段查询不猜设备。"""
    if dest.num_addresses != 1:
        return None
    addr = dest.network_address
    for d in devices or []:
        if d.get("vpc_id") != vpc_id:
            continue
        ip = _ip_host(d.get("ip"))
        if ip == addr:
            return d
    return None


_ROUTE_HOP_LIMIT = 16


def _walk_path(start_id, dest, routes_by_vpc, link_by_id, vmap, landing_ids,
               max_hops=_ROUTE_HOP_LIMIT, first_route=None):
    """仅在完整覆盖 dest 的指定 VPC 才算到达。体检从被检查的路由开始计跳。"""
    cur = start_id
    seen = {start_id}
    hops = []
    vpcs = [start_id]

    def names():
        return [vmap.get(x, {}).get("name", "#" + str(x)) for x in vpcs]

    def pack(status, reason):
        path_text = " → ".join(names())
        if hops and hops[-1].get("gateway"):
            path_text += " → 网关 " + hops[-1]["gateway"]
        links = []
        for h in hops:
            lid = h.get("link_id")
            if lid is not None and lid not in links:
                links.append(lid)
        return {
            "ok": status == "ok",
            "status": status,
            "reason": reason,
            "hops": hops,
            "links": links,
            "vpcs": list(vpcs),
            "vpc_names": names(),
            "path_text": path_text,
        }

    if start_id not in vmap:
        return pack("dangling", "发起 VPC 不存在")
    for i in range(max_hops):
        if i == 0 and first_route is not None:
            r, rn, partial = first_route, dest, False
        else:
            r, rn, partial = _best_route(routes_by_vpc.get(cur, ()), dest)
        cn = vmap.get(cur, {})
        if r is None:
            if partial:
                return pack("partial", cn.get("name", "?") + " 只有覆盖 " + str(dest) +
                            " 一部分的路由，整段无法由一条路径走通")
            return pack("no_route", cn.get("name", "?") + " 没有完整覆盖 " + str(dest) +
                        " 的 active 路由")
        hop = {
            "vpc_id": cur,
            "vpc_name": cn.get("name", "?"),
            "route_id": r.get("id"),
            "dest_cidr": str(rn),
            "metric": r.get("metric"),
            "link_id": r.get("link_id"),
            "link_name": "",
            "peer_vpc_id": None,
            "peer_vpc_name": "",
            "gateway": "",
            "status": "ok",
        }
        if not r.get("link_id"):
            hop["gateway"] = str(r.get("next_hop") or "").strip()
            hop["status"] = "external_gateway"
            hops.append(hop)
            return pack("external_gateway",
                        cn.get("name", "?") + " 命中的是网关路由，流量从 " +
                        (hop["gateway"] or "未填写网关") + " 出局，拓扑内无法继续")
        l = link_by_id.get(r["link_id"])
        if l is None:
            hop["status"] = "dangling"
            hops.append(hop)
            return pack("dangling", "路由指向的互联不存在")
        hop["link_name"] = l.get("name", "")
        a, b = l.get("a_vpc_id"), l.get("b_vpc_id")
        nxt = b if a == cur else (a if b == cur else None)
        if nxt is None:
            hop["status"] = "wrong_link"
            hops.append(hop)
            return pack("wrong_link", "路由指向的互联「" + str(l.get("name")) +
                        "」不接在 " + cn.get("name", "?") + " 上")
        pv = vmap.get(nxt, {})
        hop["peer_vpc_id"] = nxt
        hop["peer_vpc_name"] = pv.get("name", "?")
        if l.get("status") != "active":
            hop["status"] = "link_down"
            hops.append(hop)
            return pack("link_down", "互联「" + str(l.get("name")) + "」状态是 " +
                        str(l.get("status")))
        hops.append(hop)
        vpcs.append(nxt)
        if nxt in seen:
            hop["status"] = "loop"
            return pack("loop", "逐跳回到了已经过的 VPC")
        seen.add(nxt)
        if nxt in landing_ids:
            hop["to_target"] = True
            return pack("ok", "")
        if not pv.get("transit"):
            hop["status"] = "not_transit"
            return pack("not_transit", pv.get("name", "?") + " 没有勾选「允许作为中转」")
        cur = nxt
    return pack("too_many_hops", "已达 " + str(max_hops) + " 跳检查上限，无法验证后续路径")


def _target_info(owner, dest, subnets, devices):
    subnet = _covering_subnet(dest, subnets, owner["id"])
    dev = _device_at(dest, devices, owner["id"])
    return {
        "vpc_id": owner["id"],
        "vpc_name": owner.get("name", ""),
        "cidr": owner.get("cidr", ""),
        "subnet_id": (subnet or {}).get("id"),
        "subnet_name": (subnet or {}).get("name", ""),
        "subnet_cidr": (subnet or {}).get("cidr", ""),
        "device_name": (dev or {}).get("name", ""),
    }


def _incomplete_forward(walk):
    # 无法在当前台账或跳数预算内验证，不等于已经确认断路。
    if walk["status"] == "too_many_hops":
        return "too_many_hops", "去程待核实：" + walk["reason"]
    if walk["status"] == "external_gateway":
        return "external", "去程经外部网关：" + walk["reason"]
    return "unreachable", "不可达：" + walk["reason"]


def path_query(src_vpc_id, target):
    """只读路径检查：正向到目标 VPC，再反向回源 VPC。"""
    dest, err = _target_net(target)
    if err:
        return {"ok": False, "error": err}
    try:
        src_id = int(src_vpc_id)
    except (TypeError, ValueError):
        return {"ok": False, "error": "请选择发起方 VPC"}
    conn = db()
    try:
        conn.execute("BEGIN")
        vpcs = [dict(x) for x in conn.execute("SELECT * FROM vpcs ORDER BY id")]
        subnets = [dict(x) for x in conn.execute("SELECT * FROM subnets ORDER BY id")]
        links = [dict(x) for x in conn.execute("SELECT * FROM links ORDER BY id")]
        routes = [dict(x) for x in conn.execute("SELECT * FROM routes ORDER BY id")]
        devices = [dict(x) for x in conn.execute("SELECT * FROM devices ORDER BY id")]
    finally:
        conn.close()
    vmap = {v["id"]: v for v in vpcs}
    src = vmap.get(src_id)
    if src is None:
        return {"ok": False, "error": "发起方 VPC 不存在"}
    link_by_id = {l["id"]: l for l in links}
    _, routes_by_vpc = _route_index(routes)
    vnets = _vpc_nets(vpcs)
    space = _RouteSpace(vnets, subnets)
    query = {
        "src_vpc_id": src_id,
        "src_vpc_name": src.get("name", ""),
        "src_cidr": src.get("cidr", "") + ((" + " + src["ext_cidr"]) if src.get("ext_cidr") else ""),
        "target": str(target or ""),
        "normalized": str(dest),
    }
    base = {
        "ok": True,
        "query": query,
        "target": None,
        "forward": None,
        "reverse": None,
        "highlights": {"links": {"forward": [], "reverse": []},
                       "vpcs": {"forward": [], "reverse": []}},
    }
    # 目标落点先看实际子网，不看 VPC 主/扩展网段。多个 VPC 的主网段重叠但只有
    # 一个 VPC 真有子网承载目标时，直接落到那个 VPC；多个子网都覆盖目标时，
    # 再按「从发起方实际能走通哪条路由」来定，而不是一上来就报归属不唯一。
    landing_ids = space.owners(dest)
    sub_owners = [v for v in vpcs if v["id"] in landing_ids]
    route_probe = None
    if src_id in landing_ids:
        owner = src
    elif len(sub_owners) == 1:
        owner = sub_owners[0]
    elif len(sub_owners) > 1:
        route_probe = _walk_path(src_id, dest, routes_by_vpc, link_by_id, vmap, landing_ids)
        if route_probe["ok"]:
            owner = vmap.get(route_probe["vpcs"][-1])
        else:
            names = "、".join(v.get("name", "?") for v in sub_owners)
            verdict, reason = _incomplete_forward(route_probe)
            return dict(base, verdict=verdict,
                        summary="目标 " + str(dest) + " 有多个 VPC 的子网覆盖：" + names + "；" + reason,
                        candidates=[{"vpc_id": v["id"], "vpc_name": v.get("name", "")}
                                    for v in sub_owners],
                        forward=route_probe,
                        highlights={"links": {"forward": route_probe["links"], "reverse": []},
                                    "vpcs": {"forward": route_probe["vpcs"], "reverse": []}})
    else:
        ranges = _overlapping_vpcs(dest, vpcs, vnets)
        if ranges:
            return dict(base, verdict="no_subnet",
                        summary="目标 " + str(dest) + " 落在 " +
                                "、".join(v.get("name", "?") for v in ranges) +
                                " 的主/扩展网段范围，但没有单个 VPC 的子网完整覆盖目标；没有可用落点",
                        candidates=[{"vpc_id": v["id"], "vpc_name": v.get("name", "")}
                                    for v in ranges])
        return dict(base, verdict="unowned",
                    summary="目标 " + str(dest) + " 不在任何 VPC 的实际地址空间（子网）内")
    owner = owner or sub_owners[0]
    target_info = _target_info(owner, dest, subnets, devices)
    if owner["id"] == src_id:
        local = {"ok": True, "status": "local", "reason": "", "hops": [],
                 "links": [], "vpcs": [src_id], "vpc_names": [src.get("name", "")],
                 "path_text": src.get("name", "")}
        return dict(base, verdict="local",
                    summary="目标 " + str(dest) + " 在发起方 VPC「" + src.get("name", "") +
                            "」内，本地直连，不需要路由",
                    target=target_info, forward=local, reverse=local,
                    highlights={"links": {"forward": [], "reverse": []},
                                "vpcs": {"forward": [src_id], "reverse": [src_id]}})
    fwd = route_probe if route_probe is not None else _walk_path(
        src_id, dest, routes_by_vpc, link_by_id, vmap, landing_ids)
    if not fwd["ok"]:
        verdict, reason = _incomplete_forward(fwd)
        return dict(base, verdict=verdict, summary=reason,
                    target=target_info, forward=fwd,
                    highlights={"links": {"forward": fwd["links"], "reverse": []},
                                "vpcs": {"forward": fwd["vpcs"], "reverse": []}})
    # 原始源段逐一验回程；只有回到拥有该段的发起方才算到达，不能在重叠的第三方停下。
    src_nets = sorted(space.sources[src_id], key=lambda n: (int(n.network_address), n.prefixlen))
    checked = []
    for p in src_nets:
        w = _walk_path(owner["id"], p, routes_by_vpc, link_by_id, vmap, {src_id})
        checked.append({
            "prefix": str(p), "ok": w["ok"], "status": w["status"],
            "reason": w["reason"], "hops": w["hops"], "links": w["links"],
            "vpcs": w["vpcs"],
        })
    if not checked:
        rev = {"ok": False, "status": "no_source",
               "reason": "发起方 VPC 没有可用 IPv4 网段", "checked": [],
               "links": [], "vpcs": [], "asymmetric": False}
    else:
        fails = [c for c in checked if not c["ok"]]
        oks = [c for c in checked if c["ok"]]
        if not fails:
            rev_status, rev_reason = "ok", ""
        elif not oks:
            failure = next((f for f in fails if f["status"] == "too_many_hops"), fails[0])
            rev_status, rev_reason = failure["status"], failure["reason"]
        else:
            rev_status = "partial"
            rev_reason = "部分源网段回程未通过验证：" + fails[0]["prefix"] + "（" + fails[0]["reason"] + "）"
        rev_links, rev_vpcs = [], []
        for c in checked:
            # 只高亮真正走通的回程段；no_route 的 checked 里只有目标 VPC 本身，
            # 把它画成绿色会让人误以为回程已验证。
            if c["status"] not in ("ok", "external_gateway"):
                continue
            for x in c["links"]:
                if x not in rev_links:
                    rev_links.append(x)
            for x in c["vpcs"]:
                if x not in rev_vpcs:
                    rev_vpcs.append(x)
        rev = {
            "ok": rev_status == "ok",
            "status": rev_status,
            "reason": rev_reason,
            "checked": checked,
            "links": rev_links,
            "vpcs": rev_vpcs,
            "asymmetric": bool(fwd["links"] and rev_links and
                               set(fwd["links"]) != set(rev_links)),
        }
    if rev["status"] == "ok":
        verdict = "reachable"
        summary = "可达：" + fwd["path_text"] + "；回程已验证"
    elif rev["status"] == "too_many_hops":
        verdict = "too_many_hops"
        summary = "去程可达：" + fwd["path_text"] + "；回程待核实：" + rev["reason"]
    elif rev["status"] == "external_gateway":
        verdict = "return_external"
        summary = "去程可达：" + fwd["path_text"] + "；目标 VPC 有回源路由，但经外部网关，拓扑内无法验证"
    elif rev["status"] == "partial":
        verdict = "partial_return"
        summary = "去程可达：" + fwd["path_text"] + "；" + rev["reason"]
    else:
        verdict = "forward_only"
        summary = "去程可达：" + fwd["path_text"] + "；回程未通过：" + rev["reason"]
    return dict(base, verdict=verdict, summary=summary, target=target_info,
                forward=fwd, reverse=rev,
                highlights={"links": {"forward": fwd["links"], "reverse": rev["links"]},
                            "vpcs": {"forward": fwd["vpcs"], "reverse": rev["vpcs"]}})




def _ip_int(n):
    return int(n.network_address), int(n.broadcast_address)


def _special_ip(addr, net):
    """按实际 IPv4 子网判断保留地址；/31 两端和 /32 单主机均可用。"""
    if net is not None and net.version == 4 and net.prefixlen < 31:
        if addr == net.network_address:
            return "网络地址"
        if addr == net.broadcast_address:
            return "广播地址"
    return None


def ip_query(query):
    """IP / 网段查询：只读，不登记。

    分层判定顺序：VPC 主/扩展网段 → 子网 → 设备（含 CE/PE 自动设备）→ 未登记且无设备占用才可用。
    单 IP 返回归属与占用情况；网段返回每个已登记 VPC / 子网的重叠、覆盖与可用区间。"""
    raw = str(query if query is not None else "").strip()
    if not raw:
        return {"ok": False, "error": "请输入 IP 或网段，例如 10.0.1.25 或 10.0.1.0/24"}
    is_range = "/" in raw
    ip = None
    if is_range:
        try:
            net = ipaddress.ip_network(raw, strict=False)
        except ValueError as e:
            return {"ok": False, "error": "网段格式不对：" + str(e)}
        if net.version != 4:
            return {"ok": False, "error": "只支持 IPv4 地址或网段"}
    else:
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            return {"ok": False, "error": "IP 格式不对，应形如 10.0.1.25 或 10.0.1.0/24"}
        if ip.version != 4:
            return {"ok": False, "error": "只支持 IPv4 地址或网段"}
        net = ipaddress.ip_network(str(ip) + "/32")
    conn = db()
    try:
        conn.execute("BEGIN")
        vpcs = [dict(x) for x in conn.execute("SELECT * FROM vpcs ORDER BY id")]
        subnets = [dict(x) for x in conn.execute("SELECT * FROM subnets ORDER BY cidr")]
        devices = [dict(x) for x in conn.execute("SELECT * FROM devices ORDER BY id")]
        links = [dict(x) for x in conn.execute("SELECT * FROM links ORDER BY id")]
    finally:
        conn.close()
    vmap = {v["id"]: v for v in vpcs}
    smap = {s["id"]: s for s in subnets}
    sn = {s["id"]: _net(s.get("cidr")) for s in subnets}
    lmap = {l["id"]: l for l in links}
    qs, qe = _ip_int(net)
    blocks = []
    special = None

    def match_network(n):
        if n is None or n.version != 4 or not n.overlaps(net):
            return None
        if is_range:
            lo, hi = _ip_int(n)
            blocks.append((max(qs, lo), min(qe, hi)))
        return n

    # —— 1) VPC 主/扩展网段：包含、被包含、部分重叠都列出来 ——
    vpc_hits = []
    for v in vpcs:
        for cidr_role, raw_c in (("主网段", v.get("cidr")), ("扩展网段", v.get("ext_cidr"))):
            n = match_network(_net(raw_c))
            if n is None:
                continue
            kind = "contain" if net.subnet_of(n) else "inside"
            vpc_hits.append({"vpc_id": v["id"], "vpc_name": v.get("name", ""),
                             "cidr_role": cidr_role,
                             "cidr": str(n), "kind": kind})
    # —— 2) 子网 ——
    sub_hits = []
    for s in subnets:
        n = match_network(sn[s["id"]])
        if n is None:
            continue
        kind = "contain" if net.subnet_of(n) else "inside"
        # 单 IP 查询本身是 /32，网络和广播地址按实际子网判断。
        if not is_range:
            special = special or _special_ip(ip, n)
        v = vmap.get(s.get("vpc_id")) or {}
        sub_hits.append({"subnet_id": s["id"], "subnet_name": s.get("name", ""),
                         "subnet_cidr": str(n), "vpc_id": s.get("vpc_id"),
                         "vpc_name": v.get("name", ""), "purpose": s.get("purpose", ""),
                         "kind": kind})
    # —— 3) 设备（含 CE/PE 自动生成的 router）——
    dev_hits = []
    for d in devices:
        a = _ip_host(d.get("ip"))
        if a is None or a.version != 4 or a not in net:
            continue
        if is_range:
            # 设备地址可能在所有登记网段之外，仅扣除主机地址，不扣整个掩码段。
            blocks.append((int(a), int(a)))
        v = vmap.get(d.get("vpc_id")) or {}
        s = smap.get(d.get("subnet_id")) or {}
        l = lmap.get(d.get("link_id")) or {}
        dev_hits.append({"device_id": d["id"], "name": d.get("name", ""),
                         "kind": d.get("kind", ""), "ip": str(a),
                         "ip_raw": d.get("ip", ""), "cepe": d.get("cepe") or "",
                         "vpc_id": d.get("vpc_id"), "vpc_name": v.get("name", ""),
                         "subnet_name": s.get("name", ""),
                         "subnet_cidr": str(sn.get(d.get("subnet_id")) or s.get("cidr", "")),
                         "link_id": d.get("link_id"), "link_name": l.get("name", ""),
                         "status": d.get("status", "")})
    base = {"ok": True, "input": raw, "is_range": is_range,
            "normalized": str(net) if is_range else str(ip),
            "vpc_hits": vpc_hits, "subnet_hits": sub_hits, "device_hits": dev_hits}

    if not is_range:
        # 单 IP ——
        used = bool(dev_hits)
        inside = bool(sub_hits or vpc_hits)
        owners = []
        for h in sub_hits:
            owners.append({"type": "subnet", "name": h["subnet_name"], "cidr": h["subnet_cidr"],
                           "vpc_id": h["vpc_id"], "vpc_name": h["vpc_name"], "subnet_id": h["subnet_id"]})
        for h in vpc_hits:
            owners.append({"type": "vpc", "name": h["vpc_name"], "cidr": h["cidr"],
                           "vpc_id": h["vpc_id"], "cidr_role": h["cidr_role"]})
        if used:
            verdict = "used"
            label = "已占用"
            summary = "已被设备 " + dev_hits[0]["name"] + " 使用"
        elif sub_hits:
            verdict = "allocated"
            label = "已登记未占用"
            summary = "落在子网 " + sub_hits[0]["subnet_name"] + " 内，尚未分配给设备"
        elif vpc_hits:
            verdict = "allocated"
            label = "已登记未占用"
            summary = "落在 VPC 网段 " + vpc_hits[0]["vpc_name"] + " 内，尚未建子网/设备"
        else:
            verdict = "free"
            label = "未登记 · 可用"
            summary = "不在任何已登记 VPC / 子网网段内"
        return dict(base, verdict=verdict, label=label, summary=summary,
                    used=used, inside=inside, special=special, owners=owners)

    # 网段查询 ——
    covered_by_subnets = [h for h in sub_hits if h["kind"] == "contain"]
    covered_by_vpcs = [h for h in vpc_hits if h["kind"] == "contain"]
    partial = [h for h in sub_hits + vpc_hits if h["kind"] != "contain"]
    # 合并重叠及相邻的登记网段和设备地址，求补集。
    blocks.sort()
    merged = []
    for lo, hi in blocks:
        if merged and lo <= merged[-1][1] + 1:
            if hi > merged[-1][1]:
                merged[-1] = (merged[-1][0], hi)
        else:
            merged.append((lo, hi))
    free = []
    cur = qs
    for lo, hi in merged:
        if cur < lo:
            free.append((cur, lo - 1))
        cur = max(cur, hi + 1)
    if cur <= qe:
        free.append((cur, qe))
    # 只截断展示，计数使用全部可用区间。
    free_disp = []
    for a, b in free[:16]:
        free_disp.append({"start": str(ipaddress.ip_address(a)), "end": str(ipaddress.ip_address(b)),
                          "count": b - a + 1})
    if not merged:
        verdict = "free"
        label = "未登记 · 可用"
        summary = "该网段没有已登记网段或设备占用，全部可用"
    elif not free:
        verdict = "used"
        label = "已被覆盖"
        summary = "查询网段已被登记网段或设备地址完全覆盖"
    else:
        verdict = "partial"
        label = "部分重叠"
        summary = "部分地址已被登记网段或设备占用"
    return dict(base, verdict=verdict, label=label, summary=summary,
                overlap_count=len(merged), covered_by_subnets=len(covered_by_subnets),
                covered_by_vpcs=len(covered_by_vpcs), partial_hits=partial,
                free_ranges=free_disp, free_count=sum(hi - lo + 1 for lo, hi in free),
                free_truncated=len(free) > 16, total_count=qe - qs + 1)


def topo_export(body):
    """仅接收结构化图元，不执行客户端脚本或启动外部渲染器。"""
    import math
    import re
    if not isinstance(body, dict):
        raise ValueError("拓扑格式有误")
    fmt = body.get("format")
    desc = body.get("desc")
    if fmt not in ("drawio", "vsdx") or not isinstance(desc, dict):
        raise ValueError("请选择 drawio 或 vsdx 并提供拓扑描述")
    def number(x):
        if isinstance(x, bool):
            raise ValueError("坐标格式有误")
        try:
            n = float(x)
        except (ValueError, TypeError, OverflowError):
            raise ValueError("坐标格式有误") from None
        if not math.isfinite(n) or abs(n) > 1000000:
            raise ValueError("坐标越界")
        return n
    def color(x):
        if not isinstance(x, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", x):
            raise ValueError("颜色格式错误")
        return x
    def text(value):
        value = str(value)
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", value):
            raise ValueError("标签包含无效 XML 字符")
        return value
    def valid_id(value):
        return type(value) is int or (isinstance(value, str) and bool(value.strip()))
    width, height = number(desc.get("pageW")), number(desc.get("pageH"))
    bg = color(desc.get("background"))
    nodes, edges = desc.get("nodes"), desc.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list) or not nodes or min(width,height)<=0 or len(nodes)+len(edges)>30000:
        raise ValueError("画布为空或图元过多")
    ids, vertex_bounds = {}, {}
    for i, n in enumerate(nodes, 2):
        if not isinstance(n, dict) or not valid_id(n.get("id")) or n["id"] in ids:
            raise ValueError("节点无效或重复")
        ids[n["id"]] = str(i)
        vertex_bounds[n["id"]] = tuple(number(n.get(k)) for k in ("x", "y", "w", "h"))
        if min(vertex_bounds[n["id"]][2:]) <= 0:
            raise ValueError("图元尺寸无效")
    def xml(root):
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)
    sub = ET.SubElement
    graph = ET.Element("mxfile", host="vpc-ipam")
    diagram = sub(graph, "diagram", name="网络拓扑", id="network")
    model = sub(diagram, "mxGraphModel", pageWidth=str(width), pageHeight=str(height), background=bg)
    root = sub(model,"root")
    sub(root,"mxCell",id="0")
    sub(root,"mxCell",id="1",parent="0")
    ns = "http://schemas.microsoft.com/office/visio/2012/main"
    page = ET.Element("PageContents", xmlns=ns)
    shapes = sub(page,"Shapes")
    connects = sub(page, "Connects") if fmt == "vsdx" and edges else None
    ports = {}  # 节点 Shape ID -> {页面像素坐标: Connection 行号（从 0 开始）}

    def cell(parent, name, value, formula=None):
        c = sub(parent, "Cell", N=name, V=str(value))
        if formula:
            c.set("F", formula)

    def cells(parent, **values):
        for key, val in values.items():
            cell(parent, key, val)

    def geometry(s, points, label, ink, size, edge=False):
        if label:
            cells(sub(sub(s,"Section",N="Character"),"Row",IX="0"),Color=ink,Size=size/96)
            cells(sub(sub(s,"Section",N="Paragraph"),"Row",IX="0"),HorzAlign=1)
        geo = sub(s, "Section", N="Geometry", IX="0")
        cells(geo, NoFill=int(edge), NoLine=0)
        for j, (x, y) in enumerate(points, 1):
            row = sub(geo, "Row", T="MoveTo" if j == 1 else "LineTo", IX=str(j))
            if edge and j in (1, len(points)):
                # 端点胶合后随节点移动：页面坐标转换到未旋转的形状局部坐标。
                end = "Begin" if j == 1 else "End"
                cell(row, "X", x, end + "X-PinX+LocPinX")
                cell(row, "Y", y, end + "Y-PinY+LocPinY")
            else:
                cells(row, X=x, Y=y)
        if label:
            sub(s, "Text").text = label

    def shape(idx, x, y, w, h, fill, line, ink, label, size, center=False):
        if fmt != "vsdx":
            return
        s = sub(shapes, "Shape", ID=idx, Type="Shape", NameU="Shape." + idx)
        cells(s, PinX=(x+w/2)/96, PinY=(height-y-h/2)/96, Width=w/96, Height=h/96,
              LocPinX=w/192, LocPinY=h/192, FillForegnd=fill, FillPattern=1,
              LineColor=line, LinePattern=1, LineWeight=0.014, VerticalAlign=int(center), TopMargin=0.035)
        if idx in ports:
            section = sub(s, "Section", N="Connection")
            for (px, py), ix in ports[idx].items():
                row = sub(section, "Row", IX=str(ix))
                # Visio 的局部原点在左下，输入像素从左上向下。
                cell(row, "X", (px-x)/96, f"Width*{(px-x)/w}")
                cell(row, "Y", (y+h-py)/96, f"Height*{(y+h-py)/h}")
                cells(row, DirX=0, DirY=0, Type=0)
        geometry(s, [(0,0), (w/96,0), (w/96,h/96), (0,h/96), (0,0)], label, ink, size)

    def connector(idx, a, b, points, line, dashed, label, label_center):
        s = sub(shapes, "Shape", ID=idx, Type="Shape", NameU="Connector." + idx)
        # XForm1D 使用页面英寸，保留 source → target 顺序（包括向左的线）。
        for end, part, node, pt in (("Begin", 9, a, points[0]), ("End", 12, b, points[-1])):
            rows = ports.setdefault(node, {})
            ix = rows.setdefault(pt, len(rows))
            # Connections.X1 对应 Connection 的第 0 行及 ToPart 100。
            ref = f"Sheet.{node}!Connections"
            formula = f"PAR(PNT({ref}.X{ix+1},{ref}.Y{ix+1}))"
            cell(s, end + "X", pt[0]/96, formula)
            cell(s, end + "Y", (height-pt[1])/96, formula)
            cell(s, "BegTrigger" if end == "Begin" else "EndTrigger", 2,
                 f"_XFTRIGGER(Sheet.{node}!EventXFMod)")
            sub(connects, "Connect", FromSheet=idx, FromCell=end + "X", FromPart=str(part),
                ToSheet=node, ToCell=f"Connections.X{ix+1}", ToPart=str(100+ix))

        # 局部坐标系以折线包围盒左下为原点；旋转角固定为 0，避免重复旋转。
        xs, ys = zip(*points)
        left, bottom = min(xs), max(ys)
        w, h = (max(xs)-left)/96, (bottom-min(ys))/96
        geom = [((x-left)/96, (bottom-y)/96) for x, y in points]
        cell(s, "PinX", (xs[0]+xs[-1])/192, "GUARD((BeginX+EndX)/2)")
        cell(s, "PinY", (height-(ys[0]+ys[-1])/2)/96, "GUARD((BeginY+EndY)/2)")
        cell(s, "Angle", 0, "GUARD(0)")
        cells(s, Width=w, Height=h, LocPinX=(geom[0][0]+geom[-1][0])/2,
              LocPinY=(geom[0][1]+geom[-1][1])/2, ObjType=2, ConFixedCode=2,
              FillPattern=0, LineColor=line, LinePattern=2 if dashed else 1,
              LineWeight=0.014, VerticalAlign=1, TopMargin=0.035)
        if label:
            tx, ty = (w/2, h/2+0.13) if label_center is None else (
                (label_center[0]-left)/96, (bottom-label_center[1])/96)
            cells(s, TxtWidth=max(w,1.5), TxtHeight=0.24, TxtPinX=tx, TxtPinY=ty,
                  TxtLocPinX=max(w,1.5)/2, TxtLocPinY=0.12)
        geometry(s, geom, label, line, 10, edge=True)

    shape("1",0,0,width,height,bg,bg,bg,"",10)
    for i, e in enumerate(edges, len(nodes)+2):
        if not isinstance(e, dict) or any(not valid_id(e.get(k)) or e[k] not in ids
                                          for k in ("source", "target")):
            raise ValueError("连线端点不存在")
        a, b = ids[e["source"]], ids[e["target"]]
        line = color(e.get("strokeColor"))
        label = text(e.get("label", ""))
        raw_points = e.get("points")
        dashed = e.get("dashed") is True
        if raw_points is None:
            points = [(number(e.get("x1")), number(e.get("y1"))),
                      (number(e.get("x2")), number(e.get("y2")))]
        else:
            if (not isinstance(raw_points, list) or not 2 <= len(raw_points) <= 1000 or
                    any(not isinstance(point, dict) for point in raw_points)):
                raise ValueError("折线路径格式有误")
            points = [(number(p.get("x")), number(p.get("y"))) for p in raw_points]
        label_center = None
        if label and e.get("labelX") is not None and e.get("labelY") is not None:
            label_center = (number(e["labelX"]), number(e["labelY"]))
        if fmt == "vsdx":
            connector(str(i), a, b, points, line, dashed, label, label_center)
            continue
        style = f"endArrow=none;strokeColor={line};fontColor={line};labelBackgroundColor={bg};html=0;"
        if dashed:
            style += "dashed=1;"
        if raw_points is None:
            c = sub(root, "mxCell", id=str(i), parent="1", edge="1", source=a, target=b, value=label, style=style)
            sub(c, "mxGeometry", {"as":"geometry", "relative":"1"})
            continue

        # Keep the waypoints and attach both ends to the corresponding VPC shapes.
        style += "noEdgeStyle=1;rounded=1;exitPerimeter=0;entryPerimeter=0;"
        for key, point, node_id in (("exit", points[0], e["source"]),
                                    ("entry", points[-1], e["target"])):
            x, y, w, h = vertex_bounds[node_id]
            px, py = point
            style += f"{key}X={(px-x)/w:.6f};{key}Y={(py-y)/h:.6f};"
        c = sub(root, "mxCell", id=str(i), parent="1", edge="1", source=a, target=b, value=label, style=style)
        mx_geometry = sub(c, "mxGeometry", {"as":"geometry", "relative":"1"})
        if label_center is not None:
            segments = list(zip(points, points[1:]))
            lengths = [math.hypot(bx-ax, by-ay) for (ax, ay), (bx, by) in segments]
            remaining = sum(lengths) / 2
            mid_x, mid_y = points[0]
            for ((ax, ay), (bx, by)), length in zip(segments, lengths):
                if length and remaining <= length:
                    mid_x = ax + (bx-ax) * remaining / length
                    mid_y = ay + (by-ay) * remaining / length
                    break
                remaining -= length
            sub(mx_geometry, "mxPoint", {"as":"offset"}, x=str(label_center[0]-mid_x), y=str(label_center[1]-mid_y))
        if len(points) > 2:
            waypoints = sub(mx_geometry, "Array", {"as":"points"})
            for x, y in points[1:-1]:
                sub(waypoints, "mxPoint", x=str(x), y=str(y))
    for n in nodes:
        idx=ids[n["id"]]
        x,y,w,h=vertex_bounds[n["id"]]
        fill,line,ink=(color(n.get(k)) for k in ("fillColor","strokeColor","textColor"))
        size=number(n.get("fontSize",11))
        if size <= 0:
            raise ValueError("字号无效")
        label=text(n.get("label",""))
        center = n.get("kind") == "device"
        shape(idx,x,y,w,h,fill,line,ink,label,size,center=center)
        if fmt == "vsdx":
            continue
        style=(f"rounded=1;html=0;whiteSpace=wrap;verticalAlign=top;spacingTop=3;fontSize={size};"
               f"fillColor={fill};strokeColor={line};fontColor={ink};")
        if center:
            style=style.replace("verticalAlign=top", "verticalAlign=middle")
        c=sub(root,"mxCell",id=idx,parent="1",vertex="1",value=label,style=style)
        sub(c,"mxGeometry",{"as":"geometry"},x=str(x),y=str(y),width=str(w),height=str(h))
    if fmt=="drawio":
        return xml(graph), "application/xml"
    types=ET.Element("Types",xmlns="http://schemas.openxmlformats.org/package/2006/content-types")
    sub(types,"Default",Extension="rels",ContentType="application/vnd.openxmlformats-package.relationships+xml")
    pages=ET.Element("Pages",xmlns=ns)
    p=sub(pages,"Page",ID="0",Name="网络拓扑",NameU="Page-1")
    cells(sub(p,"PageSheet"),PageWidth=width/96,PageHeight=height/96)
    sub(p,"Rel",{"xmlns:r":"http://schemas.openxmlformats.org/officeDocument/2006/relationships","r:id":"rId1"})
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED) as z:
        for path,kind,tree,relpath,target,relation in [
            ("visio/document.xml","drawing.main",ET.Element("VisioDocument",xmlns=ns),"_rels/.rels","visio/document.xml","document"),
            ("visio/pages/pages.xml","pages",pages,"visio/_rels/document.xml.rels","pages/pages.xml","pages"),
            ("visio/pages/page1.xml","page",page,"visio/pages/_rels/pages.xml.rels","page1.xml","page")]:
            sub(types,"Override",PartName="/"+path,ContentType="application/vnd.ms-visio."+kind+"+xml")
            rel=ET.Element("Relationships",xmlns="http://schemas.openxmlformats.org/package/2006/relationships")
            sub(rel,"Relationship",Id="rId1",Type="http://schemas.microsoft.com/visio/2010/relationships/"+relation,Target=target)
            z.writestr(relpath,xml(rel))
            z.writestr(path,xml(tree))
        z.writestr("[Content_Types].xml",xml(types))
    return buf.getvalue(), "application/vnd.ms-visio.drawing"


def _topo_graph(vpcs, links):
    """一次建图，供网段重叠条件判定与连通域体检共用。"""
    deg, peer = {}, {}
    for l in (links or []):
        a, b = l.get("a_vpc_id"), l.get("b_vpc_id")
        for k in (a, b):
            deg[k] = deg.get(k, 0) + 1
        peer.setdefault(a, set()).add(b)
        peer.setdefault(b, set()).add(a)
    comp_of, groups = {}, []
    for v in vpcs:
        if v["id"] in comp_of:
            continue
        cid = len(groups)
        comp, stack = [], [v["id"]]
        comp_of[v["id"]] = cid
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for nb in peer.get(cur, ()):
                if nb not in comp_of:
                    comp_of[nb] = cid
                    stack.append(nb)
        groups.append(comp)
    return deg, peer, comp_of, groups


def _link_guard(conn, a_id, b_id, exclude_id=None):
    """录入互联之前做基本校验：两端必填、不能是同一个 VPC、不能重复登记。
    网段是否重叠不再拦截——允许先登记关系，由使用方自己判断。"""
    try:
        a_id, b_id = int(a_id), int(b_id)
    except (TypeError, ValueError):
        return False, "两端 VPC 都必须选择"
    if a_id == b_id:
        return False, "两端不能是同一个 VPC"
    rows = conn.execute("SELECT id,name,cidr FROM vpcs WHERE id IN (?,?)", (a_id, b_id)).fetchall()
    if len(rows) != 2:
        return False, "选择的 VPC 不存在"
    m = {r["id"]: r for r in rows}
    sql = ("SELECT id FROM links WHERE min(a_vpc_id,b_vpc_id)=?"
           " AND max(a_vpc_id,b_vpc_id)=?")
    args = [min(a_id, b_id), max(a_id, b_id)]
    if exclude_id:
        sql += " AND id<>?"
        args.append(exclude_id)
    dup = conn.execute(sql, args).fetchone()
    if dup:
        return False, ("%s 与 %s 之间已经有一条互联了（#%d），不能重复登记。"
                       % (m[a_id]["name"], m[b_id]["name"], dup["id"]))
    return True, ""


def save_positions(items):
    """只确认实际落库的坐标。窗口打开后节点可能在其他窗口被删除。"""
    if not isinstance(items, list):
        return False, {"error": "positions 必须是数组"}

    points, requested = {}, set()
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            raw_id = item.get("vpc_id")
            if type(raw_id) not in (str, int):
                continue
            vid = int(raw_id)
            if not 0 < vid <= 2**63 - 1:
                continue
            requested.add(vid)
            if isinstance(item.get("x"), bool) or isinstance(item.get("y"), bool):
                continue
            x, y = float(item.get("x")), float(item.get("y"))
            if math.isfinite(x) and math.isfinite(y):
                points[vid] = (x, y)
        except (TypeError, ValueError, OverflowError):
            continue

    # 在同一写事务中筛除失效节点。重复提交同一 ID 时，最后一个有效点生效。
    with WRITE_LOCK, closing(db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = {row[0] for row in conn.execute("SELECT id FROM vpcs")}
        saved = [vid for vid in points if vid in existing]
        conn.executemany(
            "INSERT INTO topo_pos(vpc_id,x,y) VALUES(?,?,?)"
            " ON CONFLICT(vpc_id) DO UPDATE SET x=excluded.x, y=excluded.y",
            ((vid, *points[vid]) for vid in saved))
    result = dict(saved=len(saved), saved_ids=saved, skipped=len(items) - len(saved),
                  skipped_ids=sorted(requested.difference(saved)))
    if not saved:
        result["error"] = "没有可保存的有效节点，请检查坐标或刷新后重试"
    return bool(saved), result


def reset_positions():
    """清空所有手工摆放的坐标，回到自动布局。"""
    conn = db()
    try:
        with WRITE_LOCK:
            conn.execute("DELETE FROM topo_pos")
            conn.commit()
        return True, 0
    finally:
        conn.close()


def _route_issue(route, dest, routes_by_vpc, link_by_id, vmap, landing_ids):
    """启用路由从第一跳开始计入预算，逐跳选择与路径检查完全相同。"""
    vid = route["vpc_id"]
    trace = _walk_path(vid, dest, routes_by_vpc, link_by_id, vmap, landing_ids,
                       first_route=route)
    status = trace["status"]
    if status in ("ok", "external_gateway"):
        return None
    path = vmap[vid].get("name", "?") + " 到 " + str(dest)
    issue = dict(severity="warn", entity="route", ref=route["id"],
                 detail=path + "：" + trace["reason"])
    if status == "loop":
        return dict(issue, severity="error", code="ROUTE_LOOP", title="路由环路: " + path)
    if status == "too_many_hops":
        return dict(issue, code="ROUTE_TOO_MANY_HOPS", title="达到跳数上限，无法验证: " + path)
    if status == "not_transit":
        peer = trace["hops"][-1]["peer_vpc_name"]
        return dict(issue, code="ROUTE_VIA_NON_TRANSIT", title="路由经过的 " + peer + " 未开启中转")
    if status in ("link_down", "dangling"):
        if len(trace["hops"]) == 1:
            return dict(issue, code="ROUTE_VIA_DOWN", title="路由的下一跳互联当前不可用")
        return dict(issue, code="TRANSIT_PATH_DOWN", title="中转路径上有互联不可用")
    return dict(issue, severity="error", code="TRANSIT_NO_ROUTE", title="中转断链: " + path)


def _subnet_overlaps(subnets, sn):
    """按地址族扫闭区间，同点先开后关，保留嵌套、重复及单地址的所有跨 VPC 冲突对。"""
    events = []
    for i, s in enumerate(subnets):
        n = sn[s["id"]]
        if n is not None:
            lo, hi = _ip_int(n)
            events.append((n.version, lo, False, i))
            events.append((n.version, hi, True, i))
    # 按 VPC 分组可整组略过自身，即便一个 VPC 内大量子网重复也无需两两比较。
    active = {}
    events.sort()
    for _, _, end, i in events:
        vid = subnets[i]["vpc_id"]
        if end:
            del active[vid][i]
            if not active[vid]:
                del active[vid]
            continue
        for other, members in active.items():
            if other != vid:
                for j in members:
                    # 与原先按输入顺序两两比较时的引用方向一致。
                    yield (subnets[j], subnets[i]) if j < i else (subnets[i], subnets[j])
        active.setdefault(vid, {})[i] = None


def analyze(vpcs, subnets, links=None, devices=None, routes=None):
    issues = []

    def legacy_ipv6(entity, ref, name, *fields):
        parts = [label + " " + str(n) for label, n in fields if n is not None and n.version == 6]
        if parts:
            issues.append(dict(severity="warn", code="LEGACY_IPV6", entity=entity, ref=ref,
                               title=name + " 含历史 IPv6 地址",
                               detail="、".join(parts) + "。保留原值供查看和导出；新增、导入和查询仅支持 IPv4。"))

    vnets = {}
    vmap = {v["id"]: v for v in vpcs}
    for v in vpcs:
        n = _net(v["cidr"])
        nets = []
        vnets[v["id"]] = nets
        if n is None:
            issues.append(dict(severity="error", code="BAD_CIDR", entity="vpc", ref=v["id"],
                               title="VPC " + v["name"] + " 主网段非法", detail=str(v["cidr"])))
        else:
            nets.append(n)
            raw = str(v["cidr"]).strip()
            if n.version == 4 and str(n) != raw:
                issues.append(dict(severity="warn", code="MISALIGNED", entity="vpc", ref=v["id"],
                                   title="VPC " + v["name"] + " 主网段未对齐",
                                   detail=raw + " 会被规范化为 " + str(n) + "，建议直接改成 " + str(n)))
        ext_raw = str(v.get("ext_cidr") or "").strip()
        ne = None
        if ext_raw:
            ne = _net(ext_raw)
            if ne is None:
                issues.append(dict(severity="error", code="VPC_EXT_BAD", entity="vpc", ref=v["id"],
                                   title="VPC " + v["name"] + " 扩展网段非法", detail=ext_raw))
            elif n is not None and ne.version == n.version and ne.overlaps(n):
                issues.append(dict(severity="error", code="VPC_EXT_OVERLAP", entity="vpc", ref=v["id"],
                                   title="VPC " + v["name"] + " 扩展网段和主网段重叠",
                                   detail=str(ne) + " 与主网段 " + str(n) + " 重叠；两段必须互不重叠"))
            else:
                nets.append(ne)
                if ne.version == 4 and str(ne) != ext_raw:
                    issues.append(dict(severity="warn", code="MISALIGNED", entity="vpc", ref=v["id"],
                                       title="VPC " + v["name"] + " 扩展网段未对齐",
                                       detail=ext_raw + " 会被规范化为 " + str(ne) + "，建议直接改成 " + str(ne)))
        legacy_ipv6("vpc", v["id"], "VPC " + v["name"], ("主网段", n), ("扩展网段", ne))
        if not v.get("res_pool_id"):
            issues.append(dict(severity="warn", code="NO_RES_POOL", entity="vpc", ref=v["id"],
                               title="VPC " + v["name"] + " 没有归属资源池",
                               detail="至少选一个资源池，否则连它部署在哪个机房都说不清"))
    deg, peer, comp_of, groups = _topo_graph(vpcs, links or [])
    link_by_id = {l["id"]: l for l in (links or [])}
    sn = {}
    for s in subnets:
        n = _net(s["cidr"])
        sn[s["id"]] = n
        if n is None:
            issues.append(dict(severity="error", code="BAD_CIDR", entity="subnet", ref=s["id"],
                               title="子网 " + s["name"] + " 网段非法", detail=str(s["cidr"])))
            continue
        legacy_ipv6("subnet", s["id"], "子网 " + s["name"], ("网段", n))
        if n.version == 4 and str(n) != str(s["cidr"]).strip():
            issues.append(dict(severity="warn", code="MISALIGNED", entity="subnet", ref=s["id"],
                               title="子网 " + s["name"] + " 网段写法未规范",
                               detail=str(s["cidr"]) + " 按 " + str(n) + " 计算，请核对后更新"))
        v = vmap.get(s["vpc_id"])
        vnets_own = vnets.get(s["vpc_id"]) or []
        if v and vnets_own and not any(_sub_of(n, x) for x in vnets_own):
            issues.append(dict(severity="error", code="SUBNET_OUT_OF_VPC", entity="subnet", ref=s["id"],
                               title="子网 " + s["name"] + " 不在其 VPC 内",
                               detail=str(n) + " 不在 " + v["name"] + " 的 " +
                                      " / ".join(str(x) for x in vnets_own) + " 内"))
    for a, b in _subnet_overlaps(subnets, sn):
        va = vmap.get(a["vpc_id"], {})
        vb = vmap.get(b["vpc_id"], {})
        detail = (str(sn[a["id"]]) + "（" + va.get("name", "?") + "）与 " +
                  str(sn[b["id"]]) + "（" + vb.get("name", "?") + "）重叠")
        if _domain(va) != _domain(vb):
            detail += "；路由域不同，仍需核实隔离措施（NAT/VRF）"
        issues.append(dict(severity="error", code="SUBNET_OVERLAP", entity="subnet", ref=a["id"],
                           title="跨 VPC 子网重叠: " + a["name"] + " <-> " + b["name"], detail=detail))
    for r in routes or []:
        legacy_ipv6("route", r["id"], "路由 #" + str(r["id"]),
                    ("目的网段", _net(r.get("dest_cidr"))), ("下一跳", _ip_host(r.get("next_hop"))))
    # 互联本身和托管端点分别检查；不要用字典覆盖掉同角色的重复记录。
    for l in (links or []):
        va, vb = vmap.get(l.get("a_vpc_id"), {}), vmap.get(l.get("b_vpc_id"), {})
        if not va or not vb:
            issues.append(dict(severity="error", code="LINK_DANGLING", entity="link", ref=l["id"],
                               title="互联关系指向了不存在的 VPC",
                               detail=l.get("name", "") + " 的某一端 VPC 已被删除"))
    if devices is not None:
        issues.extend(_cepe_issues(link_by_id, devices))
    # 连通性只检查客观连接关系，不预设中心或边缘角色。
    for v in vpcs:
        if not deg.get(v["id"]):
            issues.append(dict(severity="warn", code="VPC_ISOLATED", entity="vpc", ref=v["id"],
                               title="VPC " + v["name"] + " 没有任何互联关系",
                               detail="这个 VPC 目前是孤岛，和任何 VPC 都不通"))
    named = {v["id"]: v["name"] for v in vpcs}
    multi = [g for g in groups if len(g) > 1]
    if len(multi) > 1:
        issues.append(dict(severity="warn", code="NETWORK_FRAGMENTED", entity="vpc", ref=multi[0][0],
                           title="网络被切成 " + str(len(multi)) + " 个互不相通的连通域",
                           detail="；".join("[" + "、".join(named[i] for i in g) + "]" for g in multi) +
                                  "。这些域之间没有任何互联，跨域访问不通"))
    # ---------- 静态路由：全部由用户手工维护，这里只做一致性诊断 ----------
    space = _RouteSpace(vnets, subnets, sn)
    parsed, routes_by_vpc = _route_index(routes)
    dest_seen = {}
    source_prefixes = {vid: set(nets) for vid, nets in space.sources.items()}
    dest_links = {}
    for r, n in parsed:
        owner = vmap.get(r.get("vpc_id"))
        nm = (owner or {}).get("name", "?")
        if n is None:
            issues.append(dict(severity="error", code="ROUTE_BAD_CIDR", entity="route", ref=r["id"],
                               title="路由目的网段非法: " + str(r.get("dest_cidr")),
                               detail="所属 VPC " + nm + "，这条路由不会被任何设备采用"))
            continue
        if owner is None:
            issues.append(dict(severity="error", code="ROUTE_NO_VPC", entity="route", ref=r["id"],
                               title="路由挂在一个不存在的 VPC 上",
                               detail=str(r.get("dest_cidr")) + " 的归属 VPC 已被删除"))
            continue
        key = (r.get("vpc_id"), str(n))
        if key in dest_seen:
            issues.append(dict(severity="error", code="ROUTE_DUP_DEST", entity="route", ref=r["id"],
                               title="同一个 VPC 有两条相同目的网段的路由: " + str(n),
                               detail=nm + " 已有路由 #" + str(dest_seen[key]) +
                                      "，同一目的网段只允许一条，否则转发结果不确定"))
        else:
            dest_seen[key] = r["id"]
        landing_ids = space.owners(n, allow_container=True)
        if owner["id"] in landing_ids:
            issues.append(dict(severity="error", code="ROUTE_SELF", entity="route", ref=r["id"],
                               title="路由目的是本 VPC 自己的地址: " + str(n),
                               detail=nm + " 的子网/网段已经直连，不需要再为它配置静态路由"))
        if not r.get("link_id") and not str(r.get("next_hop") or "").strip():
            issues.append(dict(severity="error", code="ROUTE_NO_NEXT_HOP", entity="route", ref=r["id"],
                               title="路由没有下一跳",
                               detail=nm + " 到 " + str(n) + " 既没选互联，也没填网关地址，流量无处可去"))
        if r.get("link_id"):
            l = link_by_id.get(r["link_id"])
            if l is None:
                issues.append(dict(severity="error", code="ROUTE_DANGLING", entity="route", ref=r["id"],
                                   title="路由指向的互联已被删除",
                                   detail=nm + " 到 " + str(n) + " 的下一跳互联不存在"))
            elif r.get("vpc_id") not in (l.get("a_vpc_id"), l.get("b_vpc_id")):
                issues.append(dict(severity="error", code="ROUTE_WRONG_SIDE", entity="route", ref=r["id"],
                                   title="路由所属 VPC 不是该互联的端点",
                                   detail=nm + " 到 " + str(n) + " 选了互联「" + str(l.get("name")) +
                                          "」，但这条互联两端都不是 " + nm))
            elif r.get("status") == "active":
                issue = _route_issue(r, n, routes_by_vpc, link_by_id, vmap, landing_ids)
                if issue:
                    issues.append(issue)
                for vid in landing_ids:
                    if n in source_prefixes[vid]:
                        dest_links.setdefault((owner["id"], vid), set()).add(str(r["link_id"]))
        if r.get("status") == "active" and n.prefixlen:
            if not space.ranges.covering(n) and not space.ranges.starts_in(n):
                issues.append(dict(severity="warn", code="ROUTE_STALE_DEST", entity="route", ref=r["id"],
                                   title="路由目的网段不属于任何 VPC: " + str(n),
                                   detail=nm + " 的这条路由可能指向本地/对端网关；如果是对端 VPC 改过网段，"
                                          "请把它改成新网段，否则流量会黑洞"))
    # ---------- 路由前缀冲突：同 VPC 内前缀包含、但下一跳不同 ----------
    # 例：10.0.0.0/8 → 专线，同时 10.1.0.0/16 → 对等连接。明细会被汇总覆盖，去程和回程可能不一致。
    for vid, act in routes_by_vpc.items():
        for i in range(len(act)):
            for j in range(i + 1, len(act)):
                (a, na), (b, nb) = act[i], act[j]
                if na.version != nb.version or not na.prefixlen or not nb.prefixlen or na == nb:
                    continue
                if not na.overlaps(nb):
                    continue
                ka, kb = _route_next_key(a), _route_next_key(b)
                if ka == kb or ka == ("gw", "") or kb == ("gw", ""):
                    continue
                nm = (vmap.get(vid) or {}).get("name", "?")
                issues.append(dict(severity="warn", code="ROUTE_PREFIX_OVERLAP", entity="route", ref=a["id"],
                                   title="路由前缀重叠且下一跳不同: " + str(na) + " / " + str(nb),
                                   detail=nm + " 同时存在 " + str(na) + " 与 " + str(nb) +
                                          " 两条路由，前缀互相包含但下一跳不同。"
                                          "无论设备按最长匹配还是按汇总转发，去程与回程都可能走不同链路；"
                                          "请改成同一出口，或把明细路由收敛到汇总路由"))
    asym_seen = set()
    # 仅检查已登记的双向路由，互联本身不要求两端必须配路由。
    for l in (links or []):
        if l.get("status") != "active":
            continue
        va, vb = vmap.get(l.get("a_vpc_id")), vmap.get(l.get("b_vpc_id"))
        if not va or not vb:
            continue
        # 跨路由域直连：两端不在同一个 routing_domain，除非中间有 NAT/VRF，否则地址空间会互相泄漏
        if _domain(va) != _domain(vb):
            issues.append(dict(severity="warn", code="LINK_CROSS_DOMAIN", entity="link", ref=l["id"],
                               title="互联跨越了路由域: " + _domain(va) + " ↔ " + _domain(vb),
                               detail="「" + str(l.get("name")) + "」两端 " + va["name"] + "（" + _domain(va) +
                                      "）与 " + vb["name"] + "（" + _domain(vb) +
                                      "）不在同一路由域。若中间没有 NAT 或 VRF 隔离，两边的地址与路由会互相泄漏"))
        # 去回程不对称：A→B 与 B→A 都配了路由，但下一跳不是同一条互联
        pair = tuple(sorted((va["id"], vb["id"])))
        if pair not in asym_seen:
            a_dests = dest_links.get((va["id"], vb["id"]))
            b_dests = dest_links.get((vb["id"], va["id"]))
            if a_dests and b_dests and a_dests != b_dests:
                asym_seen.add(pair)
                issues.append(dict(severity="warn", code="ROUTE_ASYMMETRIC", entity="link", ref=l["id"],
                                   title="去回程路由不对称: " + va["name"] + " ↔ " + vb["name"],
                                   detail="两个方向都配了路由，但下一跳互联不一致（" + va["name"] + " 走 #" +
                                          "、#".join(sorted(a_dests)) + "，" + vb["name"] + " 走 #" +
                                          "、#".join(sorted(b_dests)) + "）。"
                                          "状态防火墙通常会丢弃非对称流量；请让两个方向走同一条链路"))
        # 不再判断「每条互联两端是否按对端子网配齐路由」：静态路由只作为手工台账和冲突检查对象，
        # 建互联不等于必须写路由，系统不催补建、也不报缺路由。
    # ---------- 设备：必须挂在一个存在的 VPC 下，IP 必须落在它的网段/子网里 ----------
    submap = {s["id"]: s for s in subnets}
    used_ip = {}
    for d in (devices or []):
        dname = "设备 " + str(d["name"])
        is_cepe = bool(str(d.get("cepe") or "").strip())
        raw_ip = str(d.get("ip") or "").strip()
        addr = _ip_host(raw_ip)
        legacy_ipv6("device", d["id"], dname, ("主机地址", addr))
        vpc = vmap.get(d.get("vpc_id"))
        if vpc is None:
            issues.append(dict(severity="error", code="DEVICE_NO_VPC", entity="device", ref=d["id"],
                               title=dname + " 没有所属 VPC",
                               detail="设备必须挂在一个存在的 VPC 下，否则它不属于任何一张网络"))
            continue
        if raw_ip and addr is None:
            issues.append(dict(severity="error", code="DEVICE_IP_BAD", entity="device", ref=d["id"],
                               title=dname + " 的管理 IP 非法", detail=str(d.get("ip"))))
        if addr is not None:
            key = (d["vpc_id"], str(addr))
            if key in used_ip:
                issues.append(dict(severity="error", code="DEVICE_DUP_IP", entity="device", ref=d["id"],
                                   title=dname + " 与 " + used_ip[key] + " 用了同一个 IP",
                                   detail=str(addr) + " 在同一个 VPC 内被两台设备占用"))
            else:
                used_ip[key] = dname
        sid = d.get("subnet_id")
        if sid:
            s = submap.get(sid)
            if s is None:
                issues.append(dict(severity="error", code="DEVICE_SUBNET_MISSING", entity="device", ref=d["id"],
                                   title=dname + " 所属子网已被删除",
                                   detail="子网删除后设备仍指向它，请重新指定子网或清空"))
            elif s["vpc_id"] != d["vpc_id"]:
                issues.append(dict(severity="error", code="DEVICE_SUBNET_OTHER_VPC", entity="device", ref=d["id"],
                                   title=dname + " 的子网不属于它所在的 VPC",
                                   detail="子网 " + str(s["name"]) + " 属于 VPC " +
                                          str((vmap.get(s["vpc_id"]) or {}).get("name", s["vpc_id"]))))
            elif addr is not None and not _ip_in(addr, sn.get(sid)):
                issues.append(dict(severity="error", code="DEVICE_IP_OUT_OF_SUBNET", entity="device", ref=d["id"],
                                   title=dname + " 的 IP 不在所属子网内",
                                   detail=str(addr) + " 不属于 " + str(s["cidr"]) +
                                          "，这个地址在子网外根本无法通信"))
            else:
                special = _special_ip(addr, sn.get(sid))
                if special:
                    issues.append(dict(severity="warn", code="DEVICE_IP_SPECIAL", entity="device", ref=d["id"],
                                       title=dname + " 使用了子网的" + special,
                                       detail=str(addr) + " 是 " + str(sn[sid]) + " 的" + special +
                                              "，不宜用作主机地址，请核实"))
        elif not is_cepe:
            own_nets = vnets.get(d["vpc_id"]) or []
            if addr is not None and not any(_ip_in(addr, x) for x in own_nets):
                issues.append(dict(severity="error", code="DEVICE_IP_OUT_OF_VPC", entity="device", ref=d["id"],
                                   title=dname + " 的 IP 不在所属 VPC 内",
                                   detail=str(addr) + " 不属于 " + " / ".join(str(x) for x in own_nets)))
            issues.append(dict(severity="warn", code="DEVICE_NO_SUBNET", entity="device", ref=d["id"],
                               title=dname + " 只挂了 VPC，没有落到子网",
                               detail="请为设备指定子网，以便核实它的网络归属"))
    order = {"error": 0, "warn": 1}
    issues.sort(key=lambda x: (order.get(x["severity"], 9), x["code"]))
    return issues


def build_data(include_issues=True):
    """读取一致快照；仅导出原始记录时可关闭体检，此时 issues 为空、诊断计数为零。"""
    conn = db()
    try:
        conn.execute("BEGIN")
        res_pools = [dict(x) for x in conn.execute("SELECT * FROM res_pools ORDER BY id")]
        vpcs = [dict(x) for x in conn.execute("SELECT * FROM vpcs ORDER BY cidr")]
        subnets = [dict(x) for x in conn.execute("SELECT * FROM subnets ORDER BY cidr")]
        links = [dict(x) for x in conn.execute("SELECT * FROM links ORDER BY id")]
        devices = [dict(x) for x in conn.execute("SELECT * FROM devices ORDER BY id")]
        routes = [dict(x) for x in conn.execute("SELECT * FROM routes ORDER BY vpc_id,dest_cidr")]
        pos = {r["vpc_id"]: dict(x=r["x"], y=r["y"])
               for r in conn.execute("SELECT vpc_id,x,y FROM topo_pos")}
        meta = {r["k"]: r["v"] for r in conn.execute("SELECT k,v FROM meta")}
    finally:
        conn.close()
    issues = analyze(vpcs, subnets, links, devices, routes) if include_issues else []
    stats = dict(
        vpcs=len(vpcs), subnets=len(subnets), links=len(links), res_pools=len(res_pools),
        devices=len(devices), routes=len(routes),
        errors=sum(1 for i in issues if i["severity"] == "error"),
        warns=sum(1 for i in issues if i["severity"] == "warn"),
    )
    return dict(res_pools=res_pools, vpcs=vpcs, subnets=subnets, links=links,
                devices=devices, routes=routes, issues=issues, stats=stats, pos=pos, meta=meta)


# Excel / WPS / Numbers 会把 = + - @ 开头的单元格当公式执行。
# VPC 名称、备注这些字段是用户自己填的，导出时必须以文本形式落地，
# 否则别人拿导出的 CSV 一打开，=HYPERLINK(...) 或 =cmd|... 就可能被触发。
_CSV_DANGEROUS = ("=", "+", "-", "@", "'", "\t", "\r", "\n")
_CSV_ESCAPE = "vpc-ipam/1"


def _csv_safe(v):
    # 同时转义原本就以单引号开头的内容，避免导回时和保护符混淆。
    if isinstance(v, str) and (v.startswith(_CSV_DANGEROUS) or v.lstrip().startswith(_CSV_DANGEROUS)):
        return "'" + v
    return v


def _write_csv_row(buf, row):
    # 注释只认未加引号的行首 #，让 #1机房 之类的名称仍是数据。
    quote = csv.QUOTE_ALL if row and str(row[0]).lstrip().startswith("#") else csv.QUOTE_MINIMAL
    csv.writer(buf, quoting=quote).writerow(row)


class _SafeWriter:
    """在导出表中标记可逆的文本转义；手写、旧版 CSV 的单引号保持原意。"""

    def __init__(self, buf):
        self.buf = buf

    def header(self, row):
        _write_csv_row(self.buf, row + ["文本转义"])

    def writerow(self, row):
        _write_csv_row(self.buf, [_csv_safe(v) for v in row] + [_CSV_ESCAPE])


def csv_export(what):
    data = build_data(include_issues=False)
    buf = io.StringIO()
    w = _SafeWriter(buf)
    vm = {v["id"]: v["name"] for v in data["vpcs"]}
    lm = {link["id"]: link for link in data["links"]}
    if what == "vpcs":
        pools = {p["id"]: p["name"] for p in data["res_pools"]}
        w.header(["名称", "主网段", "地域", "租户", "环境", "允许中转", "云厂商",
                  "云上 VPC ID", "状态", "备注", "扩展网段", "路由域", "资源池"])
        for v in data["vpcs"]:
            w.writerow([v["name"], v["cidr"], v["region"], v["tenant"], v["env"],
                        1 if v.get("transit") else 0,
                        v["cloud"], v["cloud_id"], v["status"], v["notes"], v.get("ext_cidr", ""),
                        v.get("routing_domain", ""), pools.get(v.get("res_pool_id"), "")])
    elif what == "subnets":
        w.header(["VPC", "名称", "网段", "可用区", "用途", "备注"])
        for s in data["subnets"]:
            w.writerow([vm.get(s["vpc_id"], ""), s["name"], s["cidr"], s["az"], s["purpose"], s["notes"]])
    elif what == "routes":
        w.header(["VPC", "目的网段", "互联", "下一跳", "度量", "状态", "备注",
                  "下一跳类型", "互联 ID", "对端 VPC"])
        for rt in data["routes"]:
            lid = rt["link_id"]
            link = lm.get(lid, {})
            a, b = link.get("a_vpc_id"), link.get("b_vpc_id")
            peer = b if rt["vpc_id"] == a else a if rt["vpc_id"] == b else None
            w.writerow([vm.get(rt["vpc_id"], ""), rt["dest_cidr"], link.get("name", ""),
                        "" if lid else rt["next_hop"], rt["metric"], rt["status"], rt["notes"],
                        "互联" if lid else "网关", lid or "", vm.get(peer, "")])
    elif what == "devices":
        sm = {s["id"]: s for s in data["subnets"]}
        w.header(["名称", "类型", "VPC", "子网", "IP", "型号", "状态", "横向偏移", "纵向偏移", "备注",
                  "子网网段", "受管角色", "互联 ID", "互联类型", "A 端 VPC", "B 端 VPC"])
        for d in data["devices"]:
            subnet = sm.get(d["subnet_id"], {})
            link = lm.get(d.get("link_id"), {})
            w.writerow([d["name"], d["kind"], vm.get(d["vpc_id"], ""), subnet.get("name", ""),
                        d["ip"], d["model"], d["status"], d["dx"], d["dy"], d["notes"],
                        subnet.get("cidr", ""), d.get("cepe", ""), d.get("link_id") or "",
                        link.get("kind", ""), vm.get(link.get("a_vpc_id"), ""),
                        vm.get(link.get("b_vpc_id"), "")])
    else:
        cem = {}
        for d in data["devices"]:
            if d.get("link_id") and d.get("cepe"):
                cem.setdefault(d["link_id"], {})[d["cepe"]] = d.get("ip", "")
        w.header(["名称", "类型", "A 端 VPC", "B 端 VPC", "带宽", "状态", "备注",
                  "A 端 CE 地址", "A 端 PE 地址", "B 端 CE 地址", "B 端 PE 地址", "互联 ID"])
        for l in data["links"]:
            cc = cem.get(l["id"], {})
            w.writerow([l["name"], l["kind"], vm.get(l["a_vpc_id"], ""), vm.get(l["b_vpc_id"], ""),
                        l["bandwidth"], l["status"], l["notes"],
                        cc.get("a_ce", ""), cc.get("a_pe", ""), cc.get("b_ce", ""), cc.get("b_pe", ""),
                        l["id"]])
    return "\ufeff" + buf.getvalue()


def _cepe_issues(link_by_id, devices):
    """按互联和角色核对设备，既检查缺失，也保留所有重复、错端和非法记录。"""
    slots = {}
    for d in devices:
        lid, role = d.get("link_id"), d.get("cepe")
        if lid is None and not role:
            continue
        link = link_by_id.get(lid)
        if not link or link.get("kind") not in CEPE_KINDS or role not in CEPE_KEYS:
            yield dict(severity="error", code="CEPE_INVALID", entity="device", ref=d["id"],
                       title="设备 " + str(d.get("name")) + " 的 CE/PE 关联无效",
                       detail="请核对互联 #%s 的类型、是否存在及端点角色 %s" % (lid, role or "（空）"))
            continue
        slots.setdefault((lid, role), []).append(d)
    for link in link_by_id.values():
        if link.get("kind") not in CEPE_KINDS:
            continue
        lid = link["id"]
        for role in CEPE_KEYS:
            rows = slots.get((lid, role), [])
            label = "互联 #%s「%s」%s" % (lid, link.get("name", ""), CEPE_LABELS[role])
            ref = dict(severity="error", entity="link", ref=lid)
            if not rows:
                yield dict(ref, code="CEPE_MISSING", title=label + " 缺失", detail="请在互联中补齐端点地址")
            elif len(rows) > 1:
                yield dict(ref, code="CEPE_DUPLICATE", title=label + " 重复",
                           detail="同一个角色对应多台设备：" + "、".join("#%s" % d["id"] for d in rows))
            owner = link.get(role[0] + "_vpc_id")
            for d in rows:
                which = "设备 #%s「%s」" % (d["id"], d.get("name"))
                if d.get("vpc_id") != owner:
                    yield dict(ref, code="CEPE_WRONG_SIDE", title=label + " 所属 VPC 错误",
                               detail=which + " 应挂在 VPC #%s" % owner)
                if d.get("kind") != "router" or d.get("subnet_id") is not None:
                    yield dict(ref, code="CEPE_INVALID", title=label + " 设备类型或子网错误",
                               detail=which + " 应为不挂子网的 router")
                if _cepe_ip(d.get("ip")) is None:
                    yield dict(ref, code="CEPE_BAD_IP", title=label + " 地址缺失或非法",
                               detail=which + " 必须有合法的 IPv4 地址，可带掩码")


_TRANSIT_VALUES = {
    "": 0, "0": 0, "0.0": 0, "false": 0, "no": 0, "off": 0, "否": 0,
    "1": 1, "1.0": 1, "true": 1, "yes": 1, "on": 1, "是": 1,
}


def _transit_value(raw):
    flag = "" if raw is None else str(raw).strip().lower()
    if flag not in _TRANSIT_VALUES:
        raise ValueError("允许中转应为 1、0、布尔值或留空，不能是: " + flag)
    return _TRANSIT_VALUES[flag]


def _write_int(raw, label):
    try:
        value = int(str(raw))
    except ValueError:
        raise ValueError(label + "必须是整数") from None
    if not -(1 << 63) <= value < (1 << 63):
        raise ValueError(label + "超出整数范围")
    return value


def _write_id(raw):
    if raw in (None, "", "null"):
        return None
    value = _write_int(raw, "ID")
    if value <= 0:
        raise ValueError("ID 必须是正整数")
    return value


def _write_address(raw, previous, label, *, network=False, allow_empty=False):
    """网段写网络地址；设备保留主机位和可选前缀。旧 IPv6 原样回传不算改地址。"""
    value = "" if raw is None else str(raw).strip()
    if not value:
        if allow_empty:
            return ""
        raise ValueError(label + "必填")
    net = _net(value)
    if net is not None:
        if net.version == 4:
            return str(net) if network else _cepe_ip(value)
        if value == str(previous or "").strip():
            return previous
    raise ValueError(label + "必须是合法的 IPv4" + (" 网段" if network else " 地址（可带掩码）"))


def _check_device_name(conn, vid, name, exclude_id=None):
    if conn.execute("SELECT 1 FROM devices WHERE vpc_id=? AND trim(name)=? AND id<>?",
                    (vid, name.strip(), exclude_id or 0)).fetchone():
        raise ValueError("该 VPC 里已有同名设备: " + name)


def _managed_device(device):
    return device["link_id"] is not None or bool(device["cepe"])


def _sync_cepe_devices(conn, link_id, a_id, b_id, addrs):
    """按互联和角色同步系统字段。设备名只在创建时生成，备注留给用户。"""
    existing = {}
    for d in conn.execute("SELECT * FROM devices WHERE link_id=?", (link_id,)):
        role = d["cepe"]
        if role not in CEPE_KEYS or role in existing:
            raise ValueError("该互联已有非法或重复的 CE/PE 角色，请先核对体检结果")
        existing[role] = d
    vmap = {r["id"]: r["name"] for r in conn.execute(
        "SELECT id,name FROM vpcs WHERE id IN (?,?)", (a_id, b_id))}
    new_ids = []
    for role in CEPE_KEYS:
        own, peer = (a_id, b_id) if role.startswith("a_") else (b_id, a_id)
        old = existing.get(role)
        previous = old["ip"] if old else None
        ip = _write_address(addrs.get(role, previous), previous, CEPE_LABELS[role] + " 地址")
        name = old["name"] if old else role[2:].upper() + "-" + vmap[own] + "-" + vmap[peer]
        _check_device_name(conn, own, name, old["id"] if old else None)
        if old:
            conn.execute("UPDATE devices SET ip=?, vpc_id=?, kind='router', subnet_id=NULL WHERE id=?",
                         (ip, own, old["id"]))
        else:
            cur = conn.execute("INSERT INTO devices(name,kind,vpc_id,ip,link_id,cepe)"
                               " VALUES(?,'router',?,?,?,?)", (name, own, ip, link_id, role))
            new_ids.append(cur.lastrowid)
    for nid in new_ids:
        d = conn.execute("SELECT vpc_id FROM devices WHERE id=?", (nid,)).fetchone()
        loose = conn.execute(
            "SELECT id FROM devices WHERE vpc_id=? AND (subnet_id IS NULL OR subnet_id=0) ORDER BY id",
            (d["vpc_id"],)).fetchall()
        cnt = len(loose)
        cols = 1 if cnt <= 1 else 2
        rows = (cnt + 1) // 2
        idx = [r["id"] for r in loose].index(nid)
        hh = 34 + rows * 56 + 12
        y0 = 34 + rows * 56 / 2 - hh / 2
        dx = ((idx % cols) - ((cols - 1) / 2)) * 64
        dy = y0 + (idx // cols - (rows - 1) / 2) * 56
        conn.execute("UPDATE devices SET dx=?,dy=? WHERE id=?", (dx, dy, nid))


def _check_subnet(conn, row, old):
    vid = row["vpc_id"]
    if old and old["vpc_id"] != vid and conn.execute(
            "SELECT 1 FROM devices WHERE subnet_id=?", (old["id"],)).fetchone():
        raise ValueError("该子网下已有设备，不能直接移动到其他 VPC；请先调整设备归属")
    # 历史记录可能保留主机位、点分掩码或裸 IP，不能只比较数据库原文。
    net = _net(row["cidr"])
    others = conn.execute("SELECT cidr FROM subnets WHERE vpc_id=? AND trim(name)=? AND id<>?",
                          (vid, row["name"].strip(), old.get("id", 0)))
    if net and any(_net(s["cidr"]) == net for s in others):
        raise ValueError("该 VPC 已有同名同网段的子网: " + str(net))


def _check_device(conn, row, old, payload):
    managed = old and _managed_device(old)
    if ("cepe" in payload and payload["cepe"] != old.get("cepe", "")) or (
            "link_id" in payload and _write_id(payload["link_id"]) != old.get("link_id")):
        raise ValueError("CE/PE 角色和关联互联只能通过互联维护")
    if managed:
        if any(row[k] != old[k] for k in ("vpc_id", "subnet_id", "kind", "ip")):
            raise ValueError("CE/PE 设备的归属、类型和地址只能通过互联维护")
    else:
        vid = row["vpc_id"]
        if not conn.execute("SELECT 1 FROM subnets WHERE vpc_id=?", (vid,)).fetchone():
            raise ValueError("该 VPC 还没有子网，不能往里面加设备；请先在「子网」页创建子网")
        if row.get("subnet_id") and not conn.execute(
                "SELECT 1 FROM subnets WHERE id=? AND vpc_id=?", (row["subnet_id"], vid)).fetchone():
            raise ValueError("设备的子网不存在或不属于所选 VPC")
    _check_device_name(conn, row["vpc_id"], row["name"], old.get("id"))


def _prepare_route(conn, row, old, vpc, data):
    vid = vpc["id"]
    dest = _net(row["dest_cidr"])
    if dest is not None:
        if dest in (_net(vpc["cidr"]), _net(vpc["ext_cidr"])):
            raise ValueError("目的网段不能是本 VPC 自己的网段")
        others = conn.execute("SELECT dest_cidr FROM routes WHERE vpc_id=? AND id<>?",
                              (vid, old.get("id", 0)))
        if any(_net(r["dest_cidr"]) == dest for r in others):
            raise ValueError("该 VPC 已有到 " + str(dest) + " 的路由（同一目的只允许一条）")
    if "metric" in data:
        data["metric"] = _write_int(data["metric"], "metric ")
    if row.get("link_id"):
        link = conn.execute("SELECT * FROM links WHERE id=?", (row["link_id"],)).fetchone()
        if not link:
            raise ValueError("下一跳互联不存在")
        if vid not in (link["a_vpc_id"], link["b_vpc_id"]):
            raise ValueError("该互联不连接所选 VPC")
        data["next_hop"] = ""  # 清掉旧网关，包括表单中已隐藏但仍提交的值
    else:
        hop = str(row.get("next_hop") or "").strip()
        if not hop:
            raise ValueError("不选互联时必须填写下一跳地址/网关")
        # 允许 NVA 等手填网关名称，而不是把所有下一跳强制当作 IP。
        host = hop.lstrip("[").split("]", 1)[0].split("/", 1)[0].split("%", 1)[0]
        if isinstance(_ip(host), ipaddress.IPv6Address):
            if old.get("link_id") or hop != str(old.get("next_hop") or "").strip():
                raise ValueError("下一跳仅支持 IPv4 地址或网关名称")
            hop = old["next_hop"]
        data["next_hop"] = hop


def _check_link(conn, row, old):
    a, b = row.get("a_vpc_id"), row.get("b_vpc_id")
    ok, err = _link_guard(conn, a, b, exclude_id=old.get("id"))
    if not ok:
        raise ValueError(err)
    if old and (a, b) != (old["a_vpc_id"], old["b_vpc_id"]):
        count = conn.execute("SELECT COUNT(*) FROM routes WHERE link_id=?", (old["id"],)).fetchone()[0]
        if count:
            raise ValueError("该互联下已有 %d 条静态路由，不能直接改两端；请先删除这些路由，"
                             "或保留两端另建一条互联" % count)


def _prepare_save(conn, entity, data, old, payload):
    """只写入本次提交的字段；涉及多字段的规则必须看合并后的值。"""
    for field in ("vpc_id", "a_vpc_id", "b_vpc_id", "subnet_id", "res_pool_id", "link_id"):
        if field in data:
            if field in ("subnet_id", "res_pool_id", "link_id") and data[field] in (0, "0"):
                data[field] = None
            data[field] = _write_id(data[field])
    if "name" in data:
        data["name"] = str(data["name"] or "").strip()
    if entity == "subnet" and not old:
        data.setdefault("name", "")
    if entity == "link":
        if not old and not data.get("name"):
            data["name"] = "link"
        if "kind" in data:
            data["kind"] = str(data["kind"] or "").strip()
            if not data["kind"]:
                raise ValueError("互联类型必填")
            if len(data["kind"]) > 40:
                raise ValueError("互联类型不能超过 40 个字符")
    if entity == "vpc":
        if "transit" in data:
            data["transit"] = _transit_value(data["transit"])
        if "ext_cidr" in data:
            data["ext_cidr"] = _write_address(data["ext_cidr"], old.get("ext_cidr"), "VPC 扩展网段",
                                              network=True, allow_empty=True)
    if entity in ("vpc", "subnet", "route"):
        field = "dest_cidr" if entity == "route" else "cidr"
        if not old or field in data:
            label = {"vpc": "VPC 主网段", "subnet": "子网网段", "route": "目的网段"}[entity]
            data[field] = _write_address(data.get(field), old.get(field), label, network=True)
    if entity == "device" and "ip" in data and not (old and _managed_device(old)):
        data["ip"] = _write_address(data["ip"], old.get("ip"), "设备 IP", allow_empty=True)

    row = {**old, **data}
    if entity in ("vpc", "res_pool", "device"):
        label = {"vpc": "VPC", "res_pool": "资源池", "device": "设备"}[entity]
        name = str(row.get("name") or "").strip()
        if not name:
            raise ValueError(label + " 名称必填")
        if entity != "device" and conn.execute(
                "SELECT 1 FROM " + TABLE[entity] + " WHERE trim(name)=? AND id<>?",
                (name, old.get("id", 0))).fetchone():
            raise ValueError("已有同名" + label + ": " + name)
    if entity in ("device", "subnet", "route"):
        vpc = conn.execute("SELECT * FROM vpcs WHERE id=?", (row.get("vpc_id"),)).fetchone()
        if not vpc:
            raise ValueError("必须归属一个存在的 VPC")
        if entity == "device":
            _check_device(conn, row, old, payload)
        elif entity == "subnet":
            _check_subnet(conn, row, old)
        else:
            _prepare_route(conn, row, old, vpc, data)
    elif entity == "vpc":
        main, extra = _net(row["cidr"]), _net(row.get("ext_cidr"))
        if main and extra and main.version == extra.version and main.overlaps(extra):
            raise ValueError("VPC 扩展网段不能和主网段重叠")
    elif entity == "link":
        _check_link(conn, row, old)
        if not data and row.get("kind") not in CEPE_KINDS:
            raise ValueError("该互联类型不使用 CE/PE 地址")
    return row


def _save_entity(conn, entity, payload):
    table = TABLE[entity]
    data = {k: payload[k] for k in FIELDS[entity] if k in payload}
    addresses = {k: payload[k] for k in CEPE_KEYS if k in payload} if entity == "link" else {}
    if not data and not addresses:
        raise ValueError("没有可保存的字段")
    if any(isinstance(value, (list, dict)) for value in data.values()):
        raise ValueError("字段值不能是数组或对象")
    rid = _write_id(payload.get("id"))
    old = {}
    if rid is not None:
        result = conn.execute("SELECT * FROM " + table + " WHERE id=?", (rid,)).fetchone()
        if result is None:
            raise ValueError("记录不存在或已被删除")
        old = dict(result)
    row = _prepare_save(conn, entity, data, old, payload)
    if old:
        if data:  # 允许仅修改互联的某个 CE/PE 地址
            sets = ", ".join(k + "=?" for k in data)
            conn.execute("UPDATE " + table + " SET " + sets + " WHERE id=?", list(data.values()) + [rid])
    else:
        if entity == "vpc":
            data["created_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        cols, ph = ", ".join(data), ", ".join("?" for _ in data)
        rid = conn.execute("INSERT INTO " + table + "(" + cols + ") VALUES(" + ph + ")",
                           list(data.values())).lastrowid
    if entity == "link":
        if row.get("kind") in CEPE_KINDS:
            _sync_cepe_devices(conn, rid, row["a_vpc_id"], row["b_vpc_id"], addresses)
        elif old.get("kind") in CEPE_KINDS:
            conn.execute("DELETE FROM devices WHERE link_id=?", (rid,))
    return rid


def save_entity(entity, payload):
    if not isinstance(entity, str) or entity not in TABLE:
        return False, "未知实体"
    if not isinstance(payload, dict):
        return False, "保存数据必须是对象"
    try:
        # 读旧值、判重、主记录与端点写入共用一次写事务；异常退出统一回滚。
        with WRITE_LOCK, closing(db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            rid = _save_entity(conn, entity, payload)
        return True, rid
    except ValueError as e:
        return False, str(e)
    except sqlite3.IntegrityError as e:
        return False, "数据库约束冲突: " + str(e)
    except OverflowError:
        return False, "字段值超出整数范围"


# 没有表头时按这个顺序逐列取；有表头时按表头列名取（见 import_csv）
IMPORT_COLS = {
    "vpc":    ["name", "cidr", "region", "tenant", "env", "transit", "cloud", "cloud_id",
               "notes", "ext_cidr", "routing_domain", "status"],
    "subnet": ["vpc", "name", "cidr", "az", "purpose", "notes"],
    "device": ["name", "kind", "vpc", "subnet", "ip", "model", "status", "notes", "dx", "dy"],
}

# 这些新增关系只按表头读取，避免挤占旧的无表头位置（含历史角色占位）。
_MANAGED_COLS = ("cepe", "link_id", "link_kind", "link_a", "link_b")
_IMPORT_EXTRA = {
    "vpc": {"res_pool"},
    "subnet": set(),
    "device": {"subnet_cidr", *_MANAGED_COLS},
}

# 表头列名 → 内部字段名。导出文件带表头，这样导出的 CSV 能直接导回去。
IMPORT_ALIAS = {
    "name": "name", "vpc": "vpc", "vpc_name": "vpc", "vpcs": "vpc", "vpc_id": "vpc",
    "subnet": "subnet", "subnet_name": "subnet", "cidr": "cidr",
    "kind": "kind", "ip": "ip", "model": "model", "status": "status",
    "notes": "notes", "note": "notes", "az": "az", "purpose": "purpose",
    "region": "region", "tenant": "tenant", "env": "env",
    "cloud": "cloud", "cloud_id": "cloud_id", "ext_cidr": "ext_cidr",
    "routing_domain": "routing_domain", "dx": "dx", "dy": "dy",
    "transit": "transit", "allow_transit": "transit",
    "res_pool": "res_pool", "res_pool_name": "res_pool", "subnet_cidr": "subnet_cidr",
    "cepe": "cepe", "link_id": "link_id", "link_kind": "link_kind",
    "a_vpc": "link_a", "b_vpc": "link_b",
}

# 中文表头 → 内部字段名，和 IMPORT_ALIAS 一起组成识别表。
# 模板和导出都用中文列名，但老英文表头的 CSV 仍然要能导进来，所以两边都认。
IMPORT_ALIAS_CN = {
    "名称": "name", "名字": "name", "主网段": "cidr", "网段": "cidr",
    "地域": "region", "区域": "region", "租户": "tenant", "环境": "env",
    "允许中转": "transit", "中转": "transit",
    "云厂商": "cloud", "云上vpcid": "cloud_id", "云上vpc": "cloud_id",
    "备注": "notes", "说明": "notes", "扩展网段": "ext_cidr",
    "路由域": "routing_domain", "可用区": "az", "用途": "purpose",
    "类型": "kind", "设备类型": "kind", "型号": "model", "状态": "status",
    "子网": "subnet", "子网名称": "subnet", "横向偏移": "dx", "纵向偏移": "dy",
    "资源池": "res_pool", "资源池名称": "res_pool", "子网网段": "subnet_cidr", "子网cidr": "subnet_cidr",
    "受管角色": "cepe", "互联id": "link_id", "互联类型": "link_kind",
    "a端vpc": "link_a", "b端vpc": "link_b", "文本转义": "_escape",
    "带宽": "bandwidth", "a端": "a", "b端": "b", "目的网段": "dest_cidr",
    "下一跳": "next_hop", "度量": "metric", "互联": "link",
}


def _hdr_key(s):
    """表头归一化：去掉空格（含全角）、转小写，这样「云上 VPC ID」和「云上vpcid」都能认。"""
    return str(s or "").strip().lower().replace(" ", "").replace("\u3000", "")


_ALIAS_ALL = {}
for _k, _v in list(IMPORT_ALIAS.items()) + list(IMPORT_ALIAS_CN.items()):
    _ALIAS_ALL[_hdr_key(_k)] = _v


# ── 导入模板 ────────────────────────────────────────────────────────────────
# 模板列顺序。比 IMPORT_COLS 少 dx/dy 这种拓扑私有字段，人能直接填。
TEMPLATE_HEADS = {
    "vpc": ["名称", "主网段", "地域", "租户", "环境", "允许中转", "云厂商",
            "云上 VPC ID", "备注", "扩展网段", "路由域", "资源池"],
    "subnet": ["VPC", "名称", "网段", "可用区", "用途", "备注"],
    "device": ["名称", "类型", "VPC", "子网", "IP", "型号", "状态", "备注", "子网网段"],
}

# 示例行必须用 # 注释掉：导入器会跳过 # 开头的行。
# 旧版弹窗把示例行预填进文本框，用户直接点「导入」会真的建出一个 biz-e-prod。
TEMPLATE_DEMO = {
    "vpc": "biz-e-prod,10.0.144.0/20,华东1,业务E,prod,0,aliyun,vpc-xxxxxx,新业务E生产,10.1.144.0/20,,",
    "subnet": "biz-e-prod,web,10.0.144.0/24,az1,应用层,",
    "device": "sw-e-01,switch,biz-e-prod,web,10.0.144.10,S5560,active,接入交换机,10.0.144.0/24",
}

TEMPLATE_TIPS = {
    "vpc": [
        "一行一个 VPC。「名称」和「主网段」必填，主网段直接写边界网段，如 10.0.144.0/20。",
        "「环境」填 prod / test / dev；所有 VPC 平等，不区分中心或边缘。",
        "「允许中转」填 1 表示允许中转，填 0 或留空表示不允许；「扩展网段」可选。",
        "「资源池」可选；请先建好对应的资源池，再填写其唯一名称。",
        "「路由域」可选，留空为 default；不同域表示 NAT / VRF 隔离。",
        "「云厂商」可填 aliyun / tencent / aws / huawei / idc；「云上 VPC ID」是云上 VPC 的实例 ID。",
    ],
    "subnet": [
        "一行一个子网。「VPC」列填 VPC 的「名字」或「网段」，该 VPC 必须已经在台账里。",
        "子网名称可以留空；同一 VPC 下名称和规范网段都相同的记录会跳过。",
        "子网网段要落在所属 VPC 的主网段或扩展网段内，否则体检会报 SUBNET_OUT_OF_VPC。",
        "「可用区」填 AZ，「用途」填 web / app / db / mgmt 之类，都是自由文本。",
    ],
    "device": [
        "一行一台设备。「VPC」列填 VPC 名字或网段，该 VPC 必须已经有子网才能放设备。",
        "「类型」只能是 firewall / router / switch / server（也认「防火墙/路由器/交换机/服务器」）。",
        "同名或空名子网请填「子网网段」；子网名和网段都留空表示不挂子网。",
        "IP 可填 IPv4 地址（可带前缀）或留空；受管 CE/PE 请在互联页创建，不按普通设备导入。",
        "「状态」填 active / standby / offline。",
    ],
}


def template_csv(entity):
    """生成某个实体的导入模板（CSV，带 UTF-8 BOM，Excel 双击打开不乱码）。"""
    heads = TEMPLATE_HEADS.get(entity)
    if not heads:
        return None
    buf = io.StringIO()
    buf.write("# vpc-ipam 批量导入模板 · " + entity.upper() + "\n")
    for tip in TEMPLATE_TIPS.get(entity, []):
        buf.write("# " + tip + "\n")
    buf.write('# 以 # 开头的是说明；首列数据如 "#1机房" 请加双引号。已有记录跳过，不覆盖。\n')
    buf.write("# 网段仅支持 IPv4，会自动对齐到网段边界。\n")
    buf.write("# 填完直接存成 .xlsx 上传，或「另存为 CSV」上传，两种都认。\n")
    buf.write(",".join(heads) + "\n")
    buf.write("# " + TEMPLATE_DEMO.get(entity, "") + "\n")
    return "\ufeff" + buf.getvalue()


def decode_text_file(raw):
    """把上传的字节解码成文本。

    中文 Windows 上 Excel「另存为 CSV」默认是 GBK，用户多半不知道；
    这里按 UTF-8(BOM) → UTF-8 → GB18030 依次试，免得导入进来一片乱码。
    """
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _local(tag):
    """去掉 XML 命名空间，只留标签名。"""
    return tag.rsplit("}", 1)[-1]


def xlsx_rows(raw):
    """用标准库解析 .xlsx 的第一个工作表，返回 [[单元格文本, ...], ...]。

    只实现导入需要的这一小块 OOXML（sharedStrings / inlineStr / 数字单元格）。
    不引 openpyxl 是为了保住「零依赖、一个 python3 就能跑」这个卖点。
    """
    from decimal import Decimal, InvalidOperation

    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        names = zf.namelist()
        if sum(item.file_size for item in zf.infolist() if item.filename.endswith(".xml")) > 2 * MAX_IMPORT_BODY:
            raise OverflowError("工作簿 XML 解压后超过 64 MiB，请拆分后再上传")
        sheet_path = None
        rid = ""
        try:
            wb = ET.fromstring(zf.read("xl/workbook.xml"))
            for el in wb.iter():
                if _local(el.tag) == "sheet":
                    for k, v in el.attrib.items():
                        if _local(k) == "id":
                            rid = v
                    break
        except Exception:
            rid = ""
        rels = {}
        if "xl/_rels/workbook.xml.rels" in names:
            try:
                rel_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                for el in rel_root.iter():
                    if _local(el.tag) == "Relationship":
                        rels[el.attrib.get("Id", "")] = el.attrib.get("Target", "")
            except Exception:
                rels = {}
        target = (rels.get(rid) or "").lstrip("/")
        if target:
            sheet_path = target if target.startswith("xl/") else "xl/" + target
        if not sheet_path or sheet_path not in names:
            cands = sorted(n for n in names
                           if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            sheet_path = cands[0] if cands else None
        if not sheet_path:
            raise ValueError("工作簿里没有工作表")

        shared = []
        if "xl/sharedStrings.xml" in names:
            try:
                root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in root.iter():
                    if _local(si.tag) == "si":
                        shared.append("".join(t.text or "" for t in si.iter()
                                              if _local(t.tag) == "t"))
            except Exception:
                shared = []

        sheet = ET.fromstring(zf.read(sheet_path))
        rows = []
        chars = 0
        for row in sheet.iter():
            if _local(row.tag) != "row":
                continue
            number = int(row.get("r", len(rows) + 1))
            if number <= len(rows) or number > 1048576:
                raise ValueError("工作表行号无效")
            # 在预演 CSV 中留空行，保留工作表原始行号；避免把第 8 行误报为第 2 行。
            rows.extend([[]] * (number - len(rows) - 1))
            cells = {}
            for c in row:
                if _local(c.tag) != "c":
                    continue
                col = 0
                for ch in c.attrib.get("r", ""):
                    if ch.isalpha():
                        col = col * 26 + (ord(ch.upper()) - 64)
                    else:
                        break
                if col > 16384:
                    raise ValueError("工作表列号无效")
                col = col - 1 if col else len(cells)
                t = c.attrib.get("t", "")
                val = ""
                if t == "inlineStr":
                    val = "".join(x.text or "" for x in c.iter() if _local(x.tag) == "t")
                else:
                    for x in c:
                        if _local(x.tag) == "v":
                            val = x.text or ""
                            break
                    if t == "s" and val != "":
                        try:
                            val = shared[int(val)]
                        except (ValueError, IndexError):
                            val = ""
                    elif val and t in ("", "n"):
                        # Excel 数值 1 / 1.0 / 1E0 等价，不对文本格强行做浮点转换。
                        try:
                            numeric = Decimal(val)
                            if numeric in (0, 1):
                                val = str(int(numeric))
                        except (InvalidOperation, ValueError):
                            pass
                cells[col] = val
                chars += len(val)
            width = max(cells, default=-1) + 1
            chars += width
            if chars > MAX_IMPORT_BODY:
                raise OverflowError("展开后的表格超过 32 MiB，请拆分后再上传")
            rows.append([cells.get(i, "") for i in range(width)] if any(cells.values()) else [])
        return rows


def rows_to_csv(rows):
    """把二维表写回 CSV 文本，好复用 import_csv 的表头识别和逐行校验。"""
    buf = io.StringIO()
    for row in rows:
        if not row:
            buf.write("\n")
        elif str(row[0]).startswith("# ") and _CSV_ESCAPE not in row:
            # 模板说明和示例均以「# 空格」开头；不可给示例加引号后当成数据。
            buf.write(str(row[0]).replace("\n", " ").replace("\r", " ") + "\n")
        else:
            _write_csv_row(buf, row)
    return buf.getvalue()


def _import_fields(entity, head, parts):
    """按本实体的白名单取列。只有带版本标记的导出行才解码文本保护符。"""
    if head:
        row = {k: parts[i] if i < len(parts) else "" for i, k in enumerate(head) if k}
        if row.pop("_escape", "") == _CSV_ESCAPE:
            return {k: v[1:] if v.startswith("'") and _csv_safe(v[1:]) == v else v
                    for k, v in row.items()}
        return {k: v.strip() for k, v in row.items()}

    cols = IMPORT_COLS[entity]
    parts = [p.strip() for p in parts]
    if entity == "vpc" and len(parts) > 5:
        # 只有旧角色、旧列数或「空占位 + 布尔值」才左移，不能吞掉非法中转值。
        flag = parts[5].lower()
        legacy = flag in ("hub", "spoke") or len(parts) == len(cols) + 1
        if not flag and len(parts) > 6 and parts[6] and parts[6].lower() in _TRANSIT_VALUES:
            legacy = True
        if legacy:
            parts.pop(5)
    if len(parts) > len(cols):
        raise ValueError("字段过多，最多 " + str(len(cols)) + " 列")
    return dict(zip(cols, parts + [""] * (len(cols) - len(parts))))


def _import_net(value, label):
    net = _net(value)
    if net is None or net.version != 4:
        raise ValueError(label + "非法，仅支持 IPv4: " + value)
    return net


def _import_vpc(row, pools):
    if not row.get("name", "").strip():
        raise ValueError("名称为空")
    main = _import_net(row.get("cidr", ""), "主网段")
    row["cidr"] = str(main)
    if row.get("ext_cidr", "").strip():
        extra = _import_net(row["ext_cidr"], "扩展网段")
        if main.overlaps(extra):
            raise ValueError("扩展网段不能和主网段重叠")
        row["ext_cidr"] = str(extra)
    else:
        row["ext_cidr"] = ""
    row["transit"] = _transit_value(row.get("transit"))
    pool = row.pop("res_pool", "").strip()
    if pool:
        ids = pools.get(pool, [])
        if len(ids) != 1:
            raise ValueError(("多个同名资源池: " if ids else "找不到资源池，请先创建: ") + pool)
        row["res_pool_id"] = ids[0]
    row["created_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    row["status"] = row.get("status") or "active"


def _import_vpc_id(ref, by_name, by_cidr):
    candidates = by_name.get(ref.strip())
    if not candidates:
        net = _net(ref)
        if net is not None and net.version != 4:
            raise ValueError("VPC 网段仅支持 IPv4: " + ref)
        candidates = by_cidr.get(str(net), set())
    if len(candidates) != 1:
        reason = "对应多个 VPC，请填写唯一 VPC 名称: " if candidates else "找不到 VPC: "
        raise ValueError(reason + ref)
    return next(iter(candidates))


def _check_managed_endpoint(conn, row, fields):
    """ID 只供原库对账；跨库按两端名称和类型认互联，A/B 方向反过来也可核对。"""
    role = fields["cepe"]
    kind = fields["link_kind"]
    a, b = fields["link_a"], fields["link_b"]
    if role not in CEPE_KEYS or not a or not b or a == b or kind not in CEPE_KINDS:
        raise ValueError("受管 CE/PE 缺少有效角色、互联类型或两端 VPC，请核对互联")
    if row["kind"] != "router" or row.get("subnet") or row.get("subnet_cidr") or not row["ip"]:
        raise ValueError("受管 CE/PE 必须是有 IPv4 地址且不挂子网的路由器")
    links = conn.execute(
        "SELECT l.*, a.name AS a_name FROM links l JOIN vpcs a ON l.a_vpc_id=a.id "
        "JOIN vpcs b ON l.b_vpc_id=b.id WHERE l.kind=? "
        "AND ((a.name=? AND b.name=?) OR (a.name=? AND b.name=?))",
        (kind, a, b, b, a)).fetchall()
    if len(links) != 1:
        raise ValueError(("匹配到多条互联，请核对: " if links else "找不到受管互联，请先重建: ") + a + " ↔ " + b)
    link = links[0]
    if link["a_name"] != a:
        role = ("b" if role[0] == "a" else "a") + role[1:]
    endpoints = conn.execute("SELECT * FROM devices WHERE link_id=? AND cepe=?",
                             (link["id"], role)).fetchall()
    owner = link[role[0] + "_vpc_id"]
    if (len(endpoints) != 1 or owner != row["vpc_id"] or endpoints[0]["vpc_id"] != owner
            or endpoints[0]["subnet_id"] or endpoints[0]["kind"] != "router"
            or _cepe_ip(endpoints[0]["ip"]) != row["ip"]):
        raise ValueError("受管 CE/PE 缺失或归属、IP 与互联不符，请在互联页核对")


def _import_device(conn, row, subnets):
    """返回 True 表示已匹配自动生成的端点，仅跳过，不覆盖或另建普通设备。"""
    if not row.get("name", "").strip():
        raise ValueError("设备名称为空")
    kind = (row.get("kind") or "switch").strip().lower()
    row["kind"] = {"防火墙": "firewall", "路由器": "router", "交换机": "switch",
                   "服务器": "server"}.get(kind, kind)
    if row["kind"] not in ("firewall", "router", "switch", "server"):
        raise ValueError("设备类型只能是 firewall/router/switch/server")
    ip = row.get("ip", "").strip()
    row["ip"] = _cepe_ip(ip) if ip else ""
    if row["ip"] is None:
        raise ValueError("设备 IP 仅支持合法 IPv4 地址（可带前缀）或留空: " + ip)
    managed = {k: row.pop(k, "").strip() for k in _MANAGED_COLS}
    if any(managed.values()):
        _check_managed_endpoint(conn, row, managed)
        return True
    notes = row.get("notes", "")
    if row["kind"] == "router" and notes.startswith("互联「") and any(
            notes.endswith("」的 " + label + " 地址（自动生成）") for label in CEPE_LABELS.values()):
        raise ValueError("旧版受管 CE/PE 缺少互联信息，请在互联页重建或使用新版导出表核对")
    if not subnets:
        raise ValueError("该 VPC 还没有子网，不能导入设备")
    name = row.pop("subnet", "").strip()
    cidr = row.pop("subnet_cidr", None)
    if cidr:
        cidr = str(_import_net(cidr, "子网网段"))
    if name or cidr:
        matches = [sid for sid, sname, net in subnets
                   if (not name or name == sname) and (not cidr or cidr == net)]
        if not matches:
            raise ValueError("该 VPC 下找不到匹配的子网: " + name + " " + (cidr or ""))
        if len(matches) != 1:
            raise ValueError("匹配到多个子网，请填写能唯一定位的子网名称和子网网段")
        row["subnet_id"] = matches[0]
    elif cidr is None and any(not sname for _, sname, _ in subnets):
        raise ValueError("该 VPC 有空名子网，请补「子网网段」列；明确不挂载时两列都留空")
    row["status"] = row.get("status") or "active"
    for key in ("dx", "dy"):
        if not row.get(key):
            row.pop(key, None)
    return False


def _import_records(conn, entity, head, records, errors, skipped):
    # 同一事务内建索引。旧库未对齐的 CIDR 也按规范值匹配，既不改旧值也不重复新增。
    by_name, by_cidr, subnets, pools = {}, {}, {}, {}
    seen = set()
    for v in conn.execute("SELECT id,name,cidr,ext_cidr FROM vpcs"):
        by_name.setdefault(v["name"].strip(), set()).add(v["id"])
        if entity != "vpc":
            for raw in (v["cidr"], v["ext_cidr"]):
                net = _net(raw)
                if net is not None:
                    by_cidr.setdefault(str(net), set()).add(v["id"])
    if entity == "vpc":
        seen.update(by_name)
        for p in conn.execute("SELECT id,name FROM res_pools"):
            pools.setdefault(p["name"].strip(), []).append(p["id"])
    else:
        for s in conn.execute("SELECT id,vpc_id,name,cidr FROM subnets"):
            vid, name, cidr = s["vpc_id"], s["name"].strip(), str(_net(s["cidr"]))
            if entity == "device":
                subnets.setdefault(vid, []).append((s["id"], name, cidr))
            else:
                seen.add((vid, name, cidr))
    if entity == "device":
        seen.update((d["vpc_id"], d["name"].strip()) for d in conn.execute("SELECT vpc_id,name FROM devices"))

    inserted = 0
    for idx, parts in records:
        try:
            row = _import_fields(entity, head, parts)
            name = row.get("name", "").strip()
            if entity == "vpc":
                _import_vpc(row, pools)
                key = name
            else:
                vid = _import_vpc_id(row.pop("vpc", ""), by_name, by_cidr)
                row["vpc_id"] = vid
                if entity == "subnet":
                    row.setdefault("name", "")
                    row["cidr"] = str(_import_net(row.get("cidr", ""), "子网网段"))
                    key = (vid, name, row["cidr"])
                else:
                    if _import_device(conn, row, subnets.get(vid, [])):
                        skipped.append(idx)
                        continue
                    key = (vid, name)
            if key in seen:
                skipped.append(idx)
                continue
            # 即使以后新增了表头别名，写库也只取当前实体的字段。
            keys = [k for k in FIELDS[entity] if k in row]
            if entity == "vpc":
                keys.append("created_at")
            conn.execute("INSERT INTO " + TABLE[entity] + "(" + ", ".join(keys) + ") VALUES(" +
                         ", ".join("?" for _ in keys) + ")", [row[k] for k in keys])
            inserted += 1
            seen.add(key)
        except ValueError as exc:
            errors.append({"line": idx, "error": str(exc)})
        except sqlite3.IntegrityError as exc:
            errors.append({"line": idx, "error": "约束冲突: " + str(exc)})
    return inserted


# csv.field_size_limit 是进程级选项，串行保护解析阶段并及时恢复；不让默认 128 KiB
# 把上限内的大字段误报为 CSV 格式错误。
_CSV_READ_LOCK = threading.Lock()


def import_csv(entity, text, dry_run=False, *, worksheet_rows=False):
    """CSV 按原文起始行定位；工作簿每条记录占一行，包括空行和多行单元格。"""
    cols = IMPORT_COLS.get(entity)
    if not cols:
        return {"ok": False, "error": "不支持的导入类型", "inserted": 0, "errors": []}
    lines = io.StringIO(str(text).lstrip("\ufeff"), newline="")
    parsed = []
    line_no = 1
    with _CSV_READ_LOCK:
        old_limit = csv.field_size_limit(MAX_IMPORT_BODY)
        try:
            for first in lines:
                start_line = line_no
                if not first.strip() or first.lstrip().startswith("#"):
                    line_no += 1
                    continue
                # reader 自行消费带引号字段中的换行，注释仅在记录起始处识别。
                reader = csv.reader(chain((first,), lines), strict=True)
                parts = next(reader)
                parsed.append((start_line, parts))
                line_no += 1 if worksheet_rows else reader.line_num
        except csv.Error as exc:
            return {"ok": False, "inserted": 0, "skipped": 0, "skipped_lines": [], "dry_run": dry_run,
                    "error": "CSV 格式错误", "errors": [{"line": start_line, "error": str(exc)}]}
        finally:
            csv.field_size_limit(old_limit)

    head = None
    allowed = set(cols) | _IMPORT_EXTRA[entity] | {"_escape"}
    for hi, (number, parts) in enumerate(parsed[:5]):
        mapped = [_ALIAS_ALL.get(_hdr_key(c)) for c in parts]
        head_keys = [k for k in mapped if k in allowed]
        if len(head_keys) < 2 or not ("name" in head_keys or "vpc" in head_keys):
            continue
        head = [k if k in allowed else None for k in mapped]
        used = set()
        for k, title in zip(head, parts):
            if k and k in used:
                msg = "表头重复列: " + title
                return {"ok": False, "inserted": 0, "skipped": 0, "skipped_lines": [], "dry_run": dry_run,
                        "error": msg, "errors": [{"line": number, "error": msg}]}
            used.add(k)
        parsed = parsed[hi + 1:]
        break

    errors, skipped = [], []
    with closing(db()) as conn, WRITE_LOCK:
        conn.execute("BEGIN IMMEDIATE")
        inserted = _import_records(conn, entity, head, parsed, errors, skipped)
        if dry_run:
            conn.rollback()
        else:
            conn.commit()
    return {"ok": True, "inserted": inserted, "skipped": len(skipped),
            "skipped_lines": skipped, "errors": errors, "dry_run": dry_run}


def delete_entity(entity, rid):
    if not isinstance(entity, str) or entity not in TABLE:
        return False, "未知实体"
    try:
        rid = _write_id(rid)
        with WRITE_LOCK, closing(db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if entity == "device":
                device = conn.execute("SELECT link_id,cepe FROM devices WHERE id=?", (rid,)).fetchone()
                if device and _managed_device(device):
                    raise ValueError("CE/PE 设备不能单独删除，请通过互联维护")
            cur = conn.execute("DELETE FROM " + TABLE[entity] + " WHERE id=?", (rid,))
            if not cur.rowcount:
                raise ValueError("记录不存在或已被删除")
        return True, None
    except ValueError as e:
        return False, str(e)
    except sqlite3.IntegrityError as e:
        return False, "数据库约束冲突: " + str(e)


class Handler(BaseHTTPRequestHandler):
    server_version = APP_NAME + "/" + VERSION

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _body(self, limit=None):
        length = self.headers.get('Content-Length', '0')
        if not length.isascii() or not length.isdecimal():
            raise ValueError('请求体长度无效')
        n = int(length)
        if n > (limit or MAX_BODY):
            return None
        if not n:
            return {}
        payload = json.loads(self.rfile.read(n).decode('utf-8'))
        if not isinstance(payload, dict):
            raise ValueError('请求必须是 JSON 对象')
        return payload

    def _cross_site(self):
        """判断是不是别的站点发来的写请求（CSRF）。

        这个服务没有任何鉴权，安全性完全依赖「只有本机能访问」。
        浏览器允许跨站直接 POST text/plain（不发预检），所以必须自己看 Origin：
        只要 Origin 存在且和本机地址不一致，就当成跨站请求拒掉。
        没有 Origin 的请求（curl、脚本、CSV 导入工具）放行——它们不是浏览器发起的。
        """
        origin = self.headers.get("Origin")
        if not origin:
            return False
        allowed = {"http://" + self.headers.get("Host", ""),
                   "https://" + self.headers.get("Host", "")}
        return origin not in allowed

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if SMOKE_ID and u.path == "/api/smoke":
            return self._send(200, {"instance": SMOKE_ID, "port": self.server.server_port,
                                    "version": VERSION, "frozen": FROZEN})
        if u.path in ("/", "/index.html"):
            path = os.path.join(WEB_DIR, "index.html")
            if not os.path.exists(path):
                return self._send(500, "缺少 web/index.html", "text/plain; charset=utf-8")
            with open(path, "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/export.js":
            with open(os.path.join(WEB_DIR, "export.js"), "rb") as f:
                return self._send(200, f.read(), "text/javascript; charset=utf-8")
        if u.path == "/api/data":
            return self._send(200, build_data())
        if u.path == "/api/export":
            what = (q.get("what") or ["vpcs"])[0]
            if what not in ("vpcs", "subnets", "links", "devices", "routes"):
                what = "vpcs"
            fname = "vpc-ipam-" + what + "-" + datetime.now().strftime("%Y%m%d-%H%M") + ".csv"
            return self._send(200, csv_export(what), "text/csv; charset=utf-8",
                              {"Content-Disposition": 'attachment; filename="' + fname + '"'})
        if u.path == "/api/template":
            entity = (q.get("entity") or ["vpc"])[0]
            text = template_csv(entity)
            if text is None:
                return self._send(400, {"ok": False, "error": "entity 只能是 vpc / subnet / device"})
            # 两个文件名都给：老浏览器用 ASCII 那个，支持 RFC 5987 的用中文那个
            disp = ("attachment; filename=\"vpc-ipam-import-template-" + entity +
                    ".csv\"; filename*=UTF-8''" + quote("vpc-ipam-导入模板-" + entity + ".csv"))
            return self._send(200, text, "text/csv; charset=utf-8",
                              {"Content-Disposition": disp})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        if self._cross_site():
            return self._send(403, {"ok": False,
                                    "error": "拒绝跨站请求：本服务没有鉴权，只接受本机页面发起的写操作"})
        limit = {
            "/api/topo/export": MAX_EXPORT_BODY,
            "/api/import_file": MAX_UPLOAD_BODY,
            "/api/import": MAX_IMPORT_BODY,
        }.get(u.path, MAX_BODY)
        try:
            body = self._body(limit)
        except (UnicodeError, ValueError):
            return self._send(400, {"ok": False, "error": "请求体长度或 JSON 对象无效"})
        if body is None:
            return self._send(413, {"ok": False, "error": "请求体过大（上限 " + str(limit) + " 字节）"})
        if not isinstance(body, dict):
            return self._send(400, {"ok": False, "error": "请求必须是对象"})
        if u.path in ("/api/save", "/api/delete", "/api/import", "/api/import_file"):
            if not isinstance(body.get("entity"), str):
                return self._send(400, {"ok": False, "error": "请选择操作对象"})
        if u.path == "/api/save":
            ok, res = save_entity(body["entity"], body.get("data"))
            if ok:
                return self._send(200, {"ok": True, "id": res})
            return self._send(400, {"ok": False, "error": res})
        if u.path == "/api/delete":
            ok, err = delete_entity(body["entity"], body.get("id"))
            if ok:
                return self._send(200, {"ok": True})
            return self._send(400, {"ok": False, "error": err})
        if u.path == "/api/autolink":
            return self._send(410, {"ok": False, "error": "「一键挂到 HUB」功能已移除"})
        if u.path == "/api/topo/save":
            ok, res = save_positions(body.get("positions"))
            return self._send(200 if ok else 400, {"ok": ok, **res})
        if u.path == "/api/meta":
            k = str(body.get("key") or "").strip()
            if not k:
                return self._send(400, {"ok": False, "error": "key 不能为空"})
            conn = db()
            try:
                with WRITE_LOCK:
                    conn.execute("INSERT INTO meta(k,v) VALUES(?,?) "
                                 "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                                 (k, str(body.get("value") or "")))
                    conn.commit()
            finally:
                conn.close()
            return self._send(200, {"ok": True})
        if u.path == "/api/topo/reset":
            ok, res = reset_positions()
            return self._send(200, {"ok": True})
        if u.path == "/api/path":
            res = path_query(body.get("src_vpc_id"), body.get("target"))
            if res.get("ok"):
                return self._send(200, res)
            return self._send(400, res)
        if u.path == "/api/ip":
            res = ip_query(body.get("q") if "q" in body else body.get("ip") or body.get("target"))
            if res.get("ok"):
                return self._send(200, res)
            return self._send(400, res)
        if u.path == "/api/topo/export":
            try:
                payload, mime = topo_export(body)
            except (ValueError, TypeError, KeyError, OverflowError):
                return self._send(400, {"ok": False, "error": "拓扑格式或图元数据无效"})
            filename = "topology." + body["format"]
            return self._send(200, payload, mime, {"Content-Disposition": f'attachment; filename="{filename}"'})
        if u.path == "/api/import":
            entity = str(body.get("entity") or "").strip()
            text = body.get("text") or ""
            if entity not in IMPORT_COLS:
                return self._send(400, {"ok": False, "error": "entity 只能是 vpc / subnet / device"})
            if not isinstance(text, str) or not text.strip():
                return self._send(400, {"ok": False, "error": "内容为空"})
            dry_run = body.get("dry_run", False)
            if not isinstance(dry_run, bool):
                return self._send(400, {"ok": False, "error": "dry_run 必须是布尔值"})
            worksheet = body.get("worksheet_rows", False)
            if not isinstance(worksheet, bool):
                return self._send(400, {"ok": False, "error": "worksheet_rows 必须是布尔值"})
            return self._send(200, import_csv(entity, text, dry_run=dry_run, worksheet_rows=worksheet))
        if u.path == "/api/import_file":
            # 收上传的模板文件：.xlsx 用标准库解包，.csv/.txt 按编码猜。
            # 一律只做「预演」并把解析出来的 CSV 文本回给前端，用户在界面上确认后再走 /api/import 真正写入。
            entity = str(body.get("entity") or "").strip()
            if entity not in IMPORT_COLS:
                return self._send(400, {"ok": False, "error": "entity 只能是 vpc / subnet / device"})
            fname = str(body.get("filename") or "")
            b64 = str(body.get("b64") or "")
            if not b64:
                return self._send(400, {"ok": False, "error": "没有收到文件内容"})
            try:
                raw = base64.b64decode(b64, validate=True)
            except Exception:
                return self._send(400, {"ok": False, "error": "文件内容解码失败"})
            if len(raw) > MAX_IMPORT_FILE:
                return self._send(413, {"ok": False, "error": "原始文件超过 8 MiB，请拆分后再上传"})
            low = fname.lower()
            if low.endswith(".xls"):
                return self._send(400, {"ok": False,
                                        "error": "不支持老版 .xls，请在 Excel 里另存为 .xlsx 或 CSV 再上传"})
            worksheet = low.endswith((".xlsx", ".xlsm"))
            try:
                if worksheet:
                    text = rows_to_csv(xlsx_rows(raw))
                else:
                    text = decode_text_file(raw)
            except OverflowError as e:
                return self._send(413, {"ok": False, "error": str(e)})
            except Exception as e:
                return self._send(400, {"ok": False, "error": "解析文件失败: " + str(e)})
            text = str(text).replace("\r\n", "\n")
            if not text.strip():
                return self._send(400, {"ok": False, "error": "文件里没有可导入的内容"})
            # 确认写入同一份预演文本；按实际 JSON 转义后的字节数校验（含工作表行号模式）。
            payload = {"entity": entity, "text": text}
            if worksheet:
                payload["worksheet_rows"] = True
            submit = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            if len(submit.encode("utf-8")) > MAX_IMPORT_BODY:
                return self._send(413, {"ok": False, "error": "解析后的导入请求超过 32 MiB，请拆分后再上传"})
            preview = import_csv(entity, text, dry_run=True, worksheet_rows=worksheet)
            return self._send(200, {"ok": True, "filename": fname, "text": text,
                                    "worksheet_rows": worksheet, "preview": preview})
        return self._send(404, {"error": "not found"})


def _log(msg):
    """把启动信息写进数据目录的 vpc-ipam.log。

    打包成窗口模式（console=False）后 sys.stdout / sys.stderr 是空写入器，
    用户双击启动失败时什么都看不到；有了这个文件，冒烟测试和排障都有据可查。
    """
    try:
        d = os.path.dirname(DB_PATH) or "."
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "vpc-ipam.log"), "a", encoding="utf-8") as f:
            f.write(datetime.now().strftime("%Y-%m-%d %H:%M:%S") + " " + msg + "\n")
    except Exception:
        pass


def _say(msg):
    """print 的安全版本。

    Windows 窗口模式（console=False）下 PyInstaller 会把 sys.stdout 置成 None，
    直接 print 会抛 AttributeError，把刚起来的进程带崩。
    """
    try:
        if sys.stdout is not None:
            print(msg, flush=True)
    except Exception:
        pass


def _fatal(msg):
    """打包运行时用系统原生弹窗报错——双击启动的用户看不到控制台。
    刻意不依赖 tkinter：很多 Python 发行版不带 Tk，弹窗失败就等于静默崩溃。

    设了 VPC_IPAM_NO_DIALOG=1 就不弹窗，只写 stderr：CI / 无桌面环境里
    原生弹窗会永久阻塞，进程看起来"启动了但打不开"。"""
    _log(msg)
    if sys.stderr is not None:
        try:
            print(msg, file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass
    if os.environ.get("VPC_IPAM_NO_DIALOG"):
        return
    try:
        if sys.platform == "darwin":
            import subprocess
            safe = msg.replace("\\", "\\\\").replace('"', '\\"')
            subprocess.run(
                ["osascript", "-e",
                 'display dialog "' + safe + '" with title "' + APP_NAME +
                 '" buttons {"确定"} default button 1 with icon caution'],
                timeout=120, check=False)
            return
        if os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, msg, APP_NAME, 0x10)
            return
    except Exception:
        pass


def _reset_existing_db():
    """先验证演示库和独立快照，再由 SQLite 事务替换内容，原路径始终指向同一文件。"""
    with closing(sqlite3.connect(":memory:")) as demo, closing(db()) as current:
        demo.row_factory = sqlite3.Row
        _init_db(demo, True)
        current.execute("PRAGMA busy_timeout=0")
        current.execute("PRAGMA locking_mode=EXCLUSIVE")
        try:
            current.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise ValueError("无法独占数据库，请先关闭使用它的程序：" + str(exc)) from exc
        # EXCLUSIVE 模式在提交后仍持有锁；backup() 要求连接不在写事务内。
        current.commit()
        if current.execute("PRAGMA journal_mode").fetchone()[0] not in ("delete", "persist", "truncate"):
            raise ValueError("当前日志模式不支持原地重置；请使用独立的 VPC_IPAM_DB 路径创建演示库")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        fd, backup_path = tempfile.mkstemp(prefix=os.path.basename(DB_PATH) + ".bak-" + stamp + "-",
                                           dir=os.path.dirname(os.path.abspath(DB_PATH)))
        os.close(fd)
        try:
            with closing(sqlite3.connect(backup_path)) as backup:
                current.backup(backup)
                if backup.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("旧库备份完整性校验失败，已停止重置")
        except Exception:
            os.remove(backup_path)
            raise
        _log("--reset 前已备份旧库 -> " + backup_path)
        _say("已备份旧数据库: " + backup_path)
        demo.backup(current)


def _bind_server(host, want_port, tries=20):
    """普通启动可顺延；冒烟只允许绑定指定端口，不能误测另一实例。"""
    if not 0 <= want_port <= 65535:
        raise ValueError("端口必须在 0 到 65535 之间")
    last = None
    for i in range(1 if SMOKE_ID else min(tries, 65536 - want_port)):
        port = want_port + i
        try:
            server = ThreadingHTTPServer((host, port), Handler)
            return server, server.server_port
        except OSError as e:
            last = e
            continue
    raise last


def main():
    ap = argparse.ArgumentParser(description="vpc-ipam —— VPC 地址与互联拓扑台账")
    ap.add_argument("--port", type=int, default=8848)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--reset", action="store_true", help="先备份已有数据库，再重建演示数据")
    ap.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    args = ap.parse_args()

    if not VERSION:
        _fatal("读取版本资源 VERSION 失败：\n" + VERSION_ERROR)
        return 1
    _log("启动 版本=" + VERSION + " frozen=" + str(FROZEN) + " 参数=" + repr(sys.argv[1:]))
    _log("数据目录=" + DB_PATH)

    # 打包运行时数据目录可能还不存在，必须先建，否则 sqlite 打不开
    db_dir = os.path.dirname(DB_PATH)
    if db_dir:
        try:
            os.makedirs(db_dir, exist_ok=True)
        except Exception as e:
            _fatal("无法创建数据目录：\n" + str(e) + "\n\n路径：" + db_dir)
            return 1

    try:
        if args.reset and os.path.exists(DB_PATH):
            _reset_existing_db()
        else:
            init_db(demo=args.reset)
    except Exception as e:
        _fatal("数据库初始化失败：\n" + str(e) + "\n\n路径：" + DB_PATH)
        return 1
    _log("数据库就绪")

    try:
        srv, port = _bind_server(args.host, args.port)
    except Exception as e:
        _fatal("无法监听 " + args.host + ":" + str(args.port) + "：\n" + str(e))
        return 1

    url = "http://" + args.host + ":" + str(port)
    _log("已监听 " + url)
    _say(APP_NAME + " 已启动: " + url)
    _say("数据库: " + DB_PATH)
    _say("按 Ctrl+C 停止")

    # 双击启动（打包版）自动开浏览器；源码运行默认不开，保持脚本原有行为
    if FROZEN and not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        if SMOKE_ID:
            # Windows 单文件包有父子两个进程；让子进程主动退出，父进程才能清理解包目录。
            srv.timeout = 0.25
            while os.path.isfile(os.path.join(_user_data_dir(), ".smoke-running")):
                srv.handle_request()
        else:
            srv.serve_forever()
    except KeyboardInterrupt:
        _say("已停止")
    finally:
        srv.server_close()
    _log("已退出")
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
