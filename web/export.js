// Uses the same world coordinates as topoInner, independent of pan and zoom.
(function () {
  'use strict';
  const pad = 32;

  function download(blob, fmt) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'VPC-拓扑图.' + fmt;
    document.body.appendChild(a);
    try { a.click(); } finally {
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 30000);
    }
  }

  async function raster(svg, world, background, fmt) {
    const box = world.getBBox();
    const w = Math.ceil(box.width + 2 * pad), h = Math.ceil(box.height + 2 * pad);
    // Keep oversized graphs within browser canvas size and memory limits.
    const scale = Math.min(2, 8192 / w, 8192 / h, Math.sqrt(16000000 / (w * h)));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.floor(w * scale));
    canvas.height = Math.max(1, Math.floor(h * scale));
    const copy = svg.cloneNode(true);
    const styles = ['fill','fill-opacity','stroke','stroke-width','stroke-opacity',
      'stroke-linecap','stroke-linejoin','stroke-dasharray','opacity','filter',
      'font-family','font-size','font-weight','text-anchor','paint-order','color'];
    const targets = [copy, ...copy.querySelectorAll('*')];
    [svg, ...svg.querySelectorAll('*')].forEach((el, i) => {
      const css = getComputedStyle(el);
      for (const key of styles) targets[i].style.setProperty(key, css.getPropertyValue(key));
    });
    copy.querySelector('#topo-world').removeAttribute('transform');
    copy.setAttribute('viewBox', [box.x - pad, box.y - pad, w, h].join(' '));
    copy.setAttribute('width', canvas.width);
    copy.setAttribute('height', canvas.height);
    copy.style.background = getComputedStyle(svg).backgroundImage;
    const xml = new XMLSerializer().serializeToString(copy);
    const url = URL.createObjectURL(new Blob([xml], {type:'image/svg+xml;charset=utf-8'}));
    try {
      const img = new Image();
      img.src = url;
      await img.decode();
      const ctx = canvas.getContext('2d');
      if (!ctx) throw new Error('画布创建失败');
      ctx.fillStyle = background;
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(img, 0, 0);
      const mime = fmt === 'jpg' ? 'image/jpeg' : 'image/png';
      const blob = await new Promise(resolve => canvas.toBlob(resolve, mime, 0.95));
      if (!blob || blob.type !== mime) throw new Error('图片编码失败');
      return blob;
    } finally {
      URL.revokeObjectURL(url);
      canvas.width = canvas.height = 0;
    }
  }

  // Retain dragged positions unless they cover a heading, another device or a border.
  function devices(b, sub, color, nodes) {
    const top = sub.y + LAY.subHead, bottom = sub.y + sub.h;
    const w = b.devs.length > 1 ? Math.min(60, sub.w / 2 - 8) : sub.w - 16;
    const h = Math.min(34, LAY.rowH - 6);
    function place(d, offset) {
      return {id:'device-' + d.id, kind:'device', w, h,
        x:sub.x + sub.w / 2 + (offset.dx || 0) - w / 2,
        y:sub.y + sub.h / 2 + (offset.dy || 0) - h / 2,
        label:clipSvg(d.name, w - 6, 9), fontSize:9, fillColor:color('--bg2'),
        strokeColor:color(DEVCOLOR[d.kind] || '--accent'), textColor:color('--text')};
    }
    const placed = b.devs.map(d => place(d, d));
    const overlaps = placed.some((p, i) => p.y < top || p.y + h > bottom ||
      p.x < sub.x || p.x + w > sub.x + sub.w || placed.some((q, j) => j < i &&
        Math.abs(p.x - q.x) < w + 2 && Math.abs(p.y - q.y) < h + 2));
    if (!overlaps) nodes.push(...placed);
    else b.devs.forEach((d, i) => nodes.push(place(d, slotInBox(b, i, b.devs.length))));
  }

  function describe(color, background) {
    const nodes = [], edges = [], zones = new Map();
    let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
    function include(x, y) {
      left = Math.min(left, x); top = Math.min(top, y);
      right = Math.max(right, x); bottom = Math.max(bottom, y);
    }
    for (const v of DATA.vpcs) {
      const p = TOPO.pos[v.id];
      if (!p) continue;
      const L = layoutOf(v), id = 'vpc-' + v.id;
      zones.set(id, {p, L});
      include(p.x - L.hw, p.y - L.hh);
      include(p.x + L.hw, p.y + L.hh);
      const hub = v.role === 'hub';
      nodes.push({id, kind:'vpc', x:p.x-L.hw, y:p.y-L.hh, w:L.hw*2, h:L.hh*2,
        label:[clipSvg(v.name + (hub ? ' · HUB' : ''), L.hw*2-16, 11), vpcCidrText(v)].join('\n'),
        fontSize:11, fillColor:color('--panel'), strokeColor:color(hub ? '--hub' : '--accent'),
        textColor:color('--text')});
      for (const b of L.boxes) {
        if (b.empty) continue;
        const w = b.devs.length ? b.hw*2 : Math.min(b.hw*2, 120);
        const h = b.devs.length ? b.hh*2 : 74;
        const sub = {id:'subnet-' + (b.loose ? 'loose-' + v.id : b.sid), kind:'subnet',
          x:p.x + b.x - w/2, y:p.y + b.y - h/2, w, h,
          label:[clipSvg(b.name, w-16, 9), b.cidr].filter(Boolean).join('\n'), fontSize:9,
          fillColor:color('--panel2'), strokeColor:color(b.loose ? '--loose' : '--gridline'),
          textColor:color('--sublabel')};
        nodes.push(sub);
        devices(b, sub, color, nodes);
      }
    }
    if (!nodes.length) throw new Error('暂无可导出的拓扑');
    for (const l of DATA.links || []) {
      const source = 'vpc-' + l.a_vpc_id, target = 'vpc-' + l.b_vpc_id;
      const a = zones.get(source), b = zones.get(target);
      if (!a || !b) continue;
      const seg = zoneEdge(a.p, a.L, b.p, b.L);
      include(seg.x1, seg.y1); include(seg.x2, seg.y2);
      edges.push({id:'edge-' + l.id, source, target, label:kindLabel(l.kind),
        strokeColor:color(LINKCOLOR[l.kind] || '--dim'), ...seg});
    }
    for (const n of nodes) { n.x += pad-left; n.y += pad-top; }
    for (const e of edges) {
      e.x1 += pad-left; e.x2 += pad-left; e.y1 += pad-top; e.y2 += pad-top;
    }
    return {pageW:Math.ceil(right-left+2*pad), pageH:Math.ceil(bottom-top+2*pad),
      background, nodes, edges};
  }

  window.exportTopology = async function (fmt) {
    try {
      const svg = topoSvg(), world = topoWorld();
      if (!svg || !world || !world.querySelector('.tnd')) throw new Error('暂无可导出的拓扑');
      if (TOPO.edit) throw new Error('请先结束重命名');
      const theme = getComputedStyle(svg);
      function color(key) {
        const name = key.replace(/^var\((--[\w-]+)\)$/, '$1');
        const value = name.startsWith('--') ? theme.getPropertyValue(name).trim() : name;
        if (!/^#[a-f0-9]{6}$/i.test(value)) throw new Error('无法解析主题色：' + name);
        return value.toUpperCase();
      }
      const background = color('--bg2');
      if (fmt === 'png' || fmt === 'jpg') {
        download(await raster(svg, world, background, fmt), fmt);
        return;
      }
      if (fmt !== 'drawio' && fmt !== 'vsdx') throw new Error('不支持的导出格式');
      const res = await fetch('/api/topo/export', {method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({format:fmt, desc:describe(color, background)})});
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error || err.message || 'HTTP ' + res.status);
      }
      const blob = await res.blob();
      if (!blob.size) throw new Error('导出文件为空');
      download(blob, fmt);
    } catch (err) {
      toast('拓扑导出失败：' + err.message, 'err');
    }
  };
})();
