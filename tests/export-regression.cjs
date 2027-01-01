// Run with Node 20; optionally supply the actual exported script from the package.
// This exercises the real producer and download entry, not a browser image decoder.
'use strict';
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

const html = readFileSync(join(__dirname, '../web/index.html'), 'utf8');
const source = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/g)]
  .map(m => m[1]).find(s => s.includes('function exportGraph('));
assert.ok(source, 'missing topology model');
function section(start, end) {
  const a = source.indexOf(start), b = source.indexOf(end, a + start.length);
  assert.ok(a >= 0 && b > a, start);
  return source.slice(a, b);
}

// Like ui-regression.cjs, load the real inline model without starting the UI.
const producer = new vm.Script([
  section('var KINDNAME=', 'function esc('),
  section('function layoutStorageKey(', 'const params=new URLSearchParams('),
  section('function exportGraph(', 'const resizeObserver='),
  'const current = modelFor(state);',
  section('window.topologyExportGraph=', 'window.perspectiveUi=')
].join('\n'), {filename: 'topology-model.js'});

function data() {
  const vpcs = [], links = [], pos = {};
  for (let id = 1; id <= 10; id++) {
    vpcs.push({id, name: `VPC ${id}`, cidr: `192.0.2.${(id-1)*16}/28`});
    pos[id] = {x: 180 + ((id-1) % 5) * 400, y: id <= 5 ? 120 : 340};
    links.push({id, a_vpc_id: id, b_vpc_id: id % 10 + 1,
      kind: id === 1 ? 'cloud_dedicated' : 'peering', bandwidth: '10M'});
    if (id <= 5) links.push({id: id+10, a_vpc_id: id, b_vpc_id: id+5, kind: 'vpn'});
  }
  return {vpcs, links, pos, routes: [], devices: [], subnets: []};
}

function setup(script) {
  const requests = [], downloads = [], errors = [], urls = new Set();
  const window = {DATA: data()};
  const colors = {
    '--canvas': '#abc', '--paper': '#FFFFFF', '--text': '#112233', '--line': '#667788',
    '--priv': 'rgb(0, 51, 68)', '--peer': '#223344', '--select': '#AABBCC', '--accent': '#DDEEFF'
  };
  const root = {appendChild() {}};
  const document = {
    body: root, getElementById: () => root,
    createElement(tag) {
      if (tag === 'a') return {click() { downloads.push(this.download); }, remove() {}};
      assert.equal(tag, 'div');
      const container = {remove() {}};
      container.firstElementChild = {
        container, style: {setProperty() {}}, querySelectorAll: () => [],
        setAttribute() {}, removeAttribute() {}, insertAdjacentHTML() {}
      };
      return container;
    }
  };
  const ctx = vm.createContext({
    window, document, root, Blob,
    state: {view: 'single', anchor: 1, expanded: new Set([1])},
    prefs: {layoutPolicy: 'shared'}, positionStore: {}, autoOnly: new Set(), drafts: {},
    lineFocus: null, nodeInspection: null,
    getComputedStyle: () => ({getPropertyValue: name => colors[name] || ''}),
    XMLSerializer: class { serializeToString(svg) { return svg.container.innerHTML; } },
    URL: {createObjectURL(blob) { urls.add(blob); return blob; }, revokeObjectURL: url => urls.delete(url)},
    setTimeout: fn => fn(), toast: message => errors.push(message),
    async fetch(url, options) {
      requests.push({url, method: options.method, body: JSON.parse(options.body)});
      return {ok: true, blob: async () => new Blob(['fixture'])};
    }
  });
  producer.runInContext(ctx);
  script.runInContext(ctx);
  return {window, requests, downloads, errors, urls};
}

async function exercise(script) {
  const {window, requests, downloads, errors, urls} = setup(script);
  const {exportTopology, topologyExportGraph} = window;
  assert.equal(typeof exportTopology, 'function');
  assert.equal(await exportTopology('vsdx', 'global'), true, errors.join('; '));
  assert.equal(await exportTopology('drawio'), true, errors.join('; '));
  assert.equal(requests.length, 2, 'expected both export requests');
  assert.deepEqual(downloads, ['VPC-拓扑图-全局.vsdx', 'VPC-拓扑图-当前视角.drawio']);
  assert.equal(urls.size, 0);
  for (const [i, format, scope, nodes, edges] of [[0, 'vsdx', 'global', 10, 15], [1, 'drawio', 'current', 4, 3]]) {
    const {url, method, body} = requests[i];
    assert.equal(url, '/api/topo/export');
    assert.equal(method, 'POST');
    assert.equal(body.format, format);
    const model = topologyExportGraph(scope), desc = body.desc;
    assert.equal(model.nodes.length, nodes);
    assert.equal(model.edges.length, edges);
    assert.equal(desc.nodes.length, nodes);
    assert.equal(desc.edges.length, edges);
    assert.equal(desc.pageW, model.width);
    assert.equal(desc.pageH, model.height);
    assert.equal(desc.background, '#AABBCC');
    const ids = new Set(desc.nodes.map(n => n.id));
    assert.equal(ids.size, nodes);
    assert.deepEqual([...ids], Array.from(model.nodes, n => n.id));
    assert.deepEqual(desc.edges.map(e => e.id), Array.from(model.edges, e => e.id));
    for (const edge of desc.edges) {
      const raw = model.edges.find(item => item.id === edge.id);
      assert.ok(ids.has(edge.source) && ids.has(edge.target));
      assert.equal(edge.source, raw.from);
      assert.equal(edge.target, raw.to);
      assert.deepEqual(edge.points, JSON.parse(JSON.stringify(raw.points)));
      assert.equal(edge.dashed, edge.id === 'l1');
      assert.equal(edge.strokeColor, edge.dashed ? '#003344' : '#223344');
      if (edge.dashed) {
        assert.equal(edge.label, '10M');
        assert.ok(Number.isFinite(edge.labelX) && Number.isFinite(edge.labelY));
      }
    }
  }
  assert.deepEqual(errors, []);
  const invalid = topologyExportGraph('current');
  invalid.edges[0].from = 'missing';
  window.topologyExportGraph = () => invalid;
  assert.equal(await exportTopology('vsdx'), false);
  assert.equal(requests.length, 2);
  assert.equal(downloads.length, 2);
  assert.match(errors[0], /端点/);
}

async function main() {
  const filename = process.argv[2] || join(__dirname, '../web/export.js');
  const compile = text => new vm.Script(text, {filename});
  assert.throws(() => compile('window.exportTopology = ;'), SyntaxError);
  await assert.rejects(exercise(compile('window.exportTopology = async () => true;')), /expected both export requests/);
  await exercise(compile(readFileSync(filename, 'utf8')));
  console.log('PASS: external export.js; real global (10/15) and current (4/3) models; VSDX/draw.io; bad script and endpoint rejected.');
}

// A broken script may return a never-settled promise and leave no event-loop handles.
process.exitCode = 1;
main().then(() => { process.exitCode = 0; }, err => console.error(err));
