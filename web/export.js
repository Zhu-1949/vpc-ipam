// One immutable graph snapshot drives every format; pan, zoom and focus are UI-only.
(function () {
  'use strict';
  const formats = new Set(['png', 'jpg', 'drawio', 'vsdx']);

  function download(blob, fmt, scope) {
    const a = document.createElement('a');
    const url = URL.createObjectURL(blob);
    a.href = url;
    a.download = 'VPC-拓扑图-' + (scope === 'global' ? '全局' : '当前视角') + '.' + fmt;
    document.body.appendChild(a);
    try { a.click(); } finally {
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    }
  }

  function number(value, label, positive) {
    const n = Number(value);
    if (value == null || value === '' || !Number.isFinite(n) || Math.abs(n) > 1000000 || (positive && n <= 0)) {
      throw new Error(label + '无效或越界');
    }
    return n;
  }

  function colorResolver() {
    // Read theme tokens only, never clone the focused/dimmed on-screen SVG.
    const theme = getComputedStyle(document.getElementById('topo') || document.documentElement);
    return function color(input) {
      let value = String(input || '').trim();
      const token = value.match(/^var\((--[\w-]+)\)$/);
      if (token || value.startsWith('--')) value = theme.getPropertyValue(token ? token[1] : value).trim();
      if (/^#[a-f0-9]{3}$/i.test(value)) value = '#' + value.slice(1).split('').map(c => c + c).join('');
      const rgb = value.match(/^rgb\(\s*(\d+)\s*[, ]\s*(\d+)\s*[, ]\s*(\d+)\s*\)$/i);
      if (rgb && rgb.slice(1).every(c => Number(c) <= 255)) {
        value = '#' + rgb.slice(1).map(c => Number(c).toString(16).padStart(2, '0')).join('');
      }
      if (!/^#[a-f0-9]{6}$/i.test(value)) throw new Error('无法解析主题色：' + input);
      return value.toUpperCase();
    };
  }

  function describe(graph, color) {
    if (!graph || !Array.isArray(graph.nodes) || !Array.isArray(graph.edges) || !graph.nodes.length) {
      throw new Error('暂无可导出的拓扑');
    }
    if (graph.nodes.length + graph.edges.length > 30000) throw new Error('图元过多，暂不支持导出');
    const ids = new Set();
    const nodes = graph.nodes.map(n => {
      const id = String(n.id == null ? '' : n.id);
      if (!id || ids.has(id)) throw new Error('节点无效或重复');
      ids.add(id);
      return {id, kind:n.kind || n.type || 'vpc',
        x:number(n.x, '节点横坐标'), y:number(n.y, '节点纵坐标'),
        w:number(n.w, '节点宽度', true), h:number(n.h, '节点高度', true),
        label:String(n.label == null ? (n.text == null ? '' : n.text) : n.label),
        fontSize:number(n.fontSize == null ? 12 : n.fontSize, '字号', true),
        fillColor:color(n.fillColor || n.fill || '--panel'),
        strokeColor:color(n.strokeColor || n.stroke || '--accent'),
        textColor:color(n.textColor || n.color || '--text')};
    });
    const edges = graph.edges.map((e, i) => {
      const source = String(e.source == null ? e.from : e.source);
      const target = String(e.target == null ? e.to : e.target);
      if (!ids.has(source) || !ids.has(target)) throw new Error('连线端点不存在');
      const raw = e.points || [{x:e.x1,y:e.y1},{x:e.x2,y:e.y2}];
      if (!Array.isArray(raw) || raw.length < 2 || raw.length > 1000) throw new Error('连线折点无效');
      const points = raw.map(p => ({x:number(p.x, '折点横坐标'), y:number(p.y, '折点纵坐标')}));
      const first = points[0], last = points[points.length - 1];
      const edge = {id:String(e.id == null ? 'edge-' + i : e.id), source, target, points,
        x1:first.x, y1:first.y, x2:last.x, y2:last.y,
        label:String(e.label == null ? '' : e.label),
        strokeColor:color(e.strokeColor || e.color || '--dim'), dashed:!!e.dashed};
      if (e.labelX != null) edge.labelX = number(e.labelX, '标签横坐标');
      if (e.labelY != null) edge.labelY = number(e.labelY, '标签纵坐标');
      return edge;
    });
    return {pageW:number(graph.pageW == null ? graph.width : graph.pageW, '画布宽度', true),
      pageH:number(graph.pageH == null ? graph.height : graph.pageH, '画布高度', true),
      background:color(graph.background || '--bg2'), nodes, edges};
  }

  async function raster(svgText, desc, fmt) {
    if (typeof svgText !== 'string' || !svgText.trim()) throw new Error('缺少完整拓扑图像');
    const parsed = new DOMParser().parseFromString(svgText, 'image/svg+xml');
    const svg = parsed.documentElement;
    if (svg.localName !== 'svg' || parsed.querySelector('parsererror')) throw new Error('拓扑图像格式无效');
    // The graph producer owns geometry and styles. Do not measure the viewport,
    // call getBBox(), or copy UI focus opacity into the exported image.
    svg.setAttribute('viewBox', '0 0 ' + desc.pageW + ' ' + desc.pageH);
    svg.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    const scale = Math.min(2, 8192 / desc.pageW, 8192 / desc.pageH, Math.sqrt(16000000 / (desc.pageW * desc.pageH)));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.floor(desc.pageW * scale));
    canvas.height = Math.max(1, Math.floor(desc.pageH * scale));
    svg.setAttribute('width', canvas.width);
    svg.setAttribute('height', canvas.height);
    const xml = new XMLSerializer().serializeToString(svg);
    const url = URL.createObjectURL(new Blob([xml], {type:'image/svg+xml;charset=utf-8'}));
    try {
      const img = new Image();
      img.src = url;
      await img.decode();
      const ctx = canvas.getContext('2d');
      if (!ctx) throw new Error('画布创建失败');
      ctx.fillStyle = desc.background;
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      const mime = fmt === 'jpg' ? 'image/jpeg' : 'image/png';
      const blob = await new Promise(resolve => canvas.toBlob(resolve, mime, 0.95));
      if (!blob || blob.type !== mime) throw new Error('图片编码失败');
      return blob;
    } finally {
      URL.revokeObjectURL(url);
      canvas.width = canvas.height = 0;
    }
  }

  window.exportTopology = async function (fmt, scope = 'current') {
    try {
      if (!formats.has(fmt)) throw new Error('不支持的导出格式');
      if (scope !== 'current' && scope !== 'global') throw new Error('不支持的导出范围');
      if (typeof TOPO !== 'undefined' && TOPO.edit) throw new Error('请先结束重命名');
      if (typeof window.topologyExportGraph !== 'function') throw new Error('拓扑尚未就绪，请刷新后重试');
      // current means the complete selected perspective, not the visible screen.
      // The producer must ignore temporary line focus for both current and global.
      const graph = await window.topologyExportGraph(scope);
      const desc = describe(graph, colorResolver());
      if (fmt === 'png' || fmt === 'jpg') {
        download(await raster(graph.svg, desc, fmt), fmt, scope);
        return true;
      }
      const res = await fetch('/api/topo/export', {method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({format:fmt, desc})});
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error || err.message || 'HTTP ' + res.status);
      }
      const blob = await res.blob();
      if (!blob.size) throw new Error('导出文件为空');
      download(blob, fmt, scope);
      return true;
    } catch (err) {
      toast('拓扑导出失败：' + (err && err.message || String(err)), 'err');
      return false;
    }
  };
})();
