'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const html = readFileSync(join(__dirname, '../web/index.html'), 'utf8');
function section(start, end) {
  const i = html.indexOf(start), j = html.indexOf(end, i + start.length);
  assert.ok(i >= 0 && j > i, start);
  return html.slice(i, j);
}
const forms = new vm.Script([
  section('var KINDNAME=', 'function api('),
  section('var DEVKIND=', 'function topoSvg('),
  section('function linkCepe(', 'function viewLinks('),
  section('function devSubnetOpts(', '// Approved flat perspective topology.')
].join('\n'));
const tick = () => new Promise(resolve => setImmediate(resolve));
const plain = v => JSON.parse(JSON.stringify(v));
const report = (dry_run, inserted = 1, errors = [], skipped = 0) =>
  ({ ok: true, dry_run, inserted, errors, skipped, skipped_lines: [] });
const uploaded = (text, preview = report(true)) => ({ ok: true, text, preview });
const link = { id: 8, name: 'A<->B', a_vpc_id: 1, b_vpc_id: 2, kind: 'peering', status: 'disabled' };
const route = { id: 9, vpc_id: 1, dest_cidr: '198.51.100.0/24', next_hop: '192.0.2.1', status: 'disabled' };
const roles = ['a_ce', 'a_pe', 'b_ce', 'b_pe'];
const endpoints = () => roles.map((cepe, i) => ({ id: i+10, name: cepe, vpc_id: i<2?1:2, link_id: 8,
  kind: 'router', cepe, ip: '203.0.113.'+(i+1)+'/30', status: 'standby', model: 'R', notes: 'manual' }));

// Small DOM fixture: mount real form markup and drive its handlers. No browser, network or disk data.
function setup(extra = {}) {
  const requests = [], readers = [], notices = [], timers = [], nodes = {}, controls = [];
  const attrs = raw => Object.fromEntries([...raw.matchAll(/([\w-]+)(?:="([^"]*)")?/g)].map(m => [m[1], m[2] ?? '']));
  const decode = v => v.replaceAll('&quot;', '"').replaceAll('&gt;', '>').replaceAll('&lt;', '<').replaceAll('&amp;', '&');
  function element(tag, a = {}) {
    const el = { tag, id: a.id, value: decode(a.value || ''), style: {}, checked: 'checked' in a,
      disabled: 'disabled' in a, hidden: 'hidden' in a, isConnected: true, files: [],
      setAttribute(k,v) { a[k]=v; }, removeAttribute(k) { delete a[k]; }, getAttribute: k => a[k],
      focus() { doc.activeElement = el; }, matches: () => false, getClientRects: () => [1],
      appendChild(option) { el.added = option; }, addEventListener(k,fn) { el[k] = fn; },
      querySelector: () => null, querySelectorAll: () => [], contains: () => false,
      set innerHTML(markup) {
        this.html = markup;
        if (tag !== 'select') return;
        this.options = [...markup.matchAll(/<option([^>]*)>([^<]*)<\/option>/g)].map(m => attrs(m[1]));
        this.value = decode((this.options.find(o => 'selected' in o) || this.options[0])?.value || '');
      }
    };
    if (el.id) nodes[el.id] = el;
    return el;
  }
  const doc = { body: element('body'), getElementById: id => nodes[id] || null, createElement: element, addEventListener() {} };
  doc.activeElement = doc.body;
  for (const id of ['main','nav','accessux-modal-alert','accessux-modal-status','accessux-modal-toasts']) element('div', {id});
  const dialog = element('dialog', {id:'modalBg'});
  dialog.close = () => { dialog.open=false; }; dialog.showModal = () => { dialog.open=true; };
  const modal = element('div', {id:'modal'});
  function clear() {
    for (const el of controls.splice(0)) { el.isConnected=false; if (el.id) delete nodes[el.id]; }
  }
  Object.defineProperties(modal, {
    textContent: { set: clear },
    innerHTML: { set(markup) {
      clear(); modal.html = markup;
      for (const m of markup.matchAll(/<(select|textarea|button|input|div|h3)\b([^>]*)>/g)) {
        const [,tag,raw] = m, a = attrs(raw);
        if (tag === 'div' && !a.id) continue;
        const el = element(tag,a); controls.push(el);
        if (!['select','button','textarea'].includes(tag)) continue;
        const value = markup.slice(m.index + m[0].length, markup.indexOf('</'+tag+'>', m.index));
        if (tag === 'select') el.innerHTML=value;
        else if (tag === 'textarea') el.value=decode(value.replace(/\r\n?/g,'\n').replace(/^\n/,''));
        else el.textContent=value;
      }
    } }
  });
  modal.querySelector = selector => {
    if (selector.includes('.primary')) return controls.findLast(el => /primary|delete-confirm/.test(el.getAttribute('class')));
    if (selector.includes('h3')) return controls.find(el => el.tag === 'h3');
    if (selector.includes('initial')) return controls.find(el => el.getAttribute('data-accessux-initial') != null);
    return null;
  };
  modal.querySelectorAll = () => controls.filter(el => ['button','select','input','textarea'].includes(el.tag));
  class FileReader {
    readAsDataURL(file) { this.readyState=1; this.file=file; readers.push(this); }
    complete(b64='YQ==') { this.readyState=2; this.result='data:text/csv;base64,'+b64; this.onload(); }
    abort() { this.aborted=true; this.readyState=2; this.onabort(); }
    fail() { this.readyState=2; this.onerror(); }
  }
  const DATA = { vpcs: [{id:1,name:'A',cidr:'192.0.2.0/24',status:'offline',res_pool_id:1},
    {id:2,name:'C',cidr:'198.51.100.0/24',status:'active',res_pool_id:1}],
    subnets: [{id:3,vpc_id:1,name:'web',cidr:'192.0.2.0/30'}], links:[], devices:[], routes:[],
    res_pools:[{id:1,name:'old'}], ...extra };
  const app = { document: doc, DATA, FileReader, AbortController, TextEncoder, TAB:'vpcs', ISFS:false,
    MutationObserver: class { observe() {} }, setTimeout(fn) { timers.push(fn); }, clearTimeout() {},
    boxOfV: () => ({}), slotInBox: () => ({dx:1,dy:2}), ipLedgerIcon: () => '', devIconSvg: () => '',
    reloads: 0, reload() { app.reloads++; return Promise.resolve(true); }, toast(msg) { notices.push(msg); },
    api(path, {body, signal}) {
      return new Promise((resolve, reject) => requests.push({ path, body:JSON.parse(body), signal, reject,
        respond(payload={ok:true,id:42},ok=true) { resolve({ok,body:payload}); } }));
    },
    postJson(path, data) { return app.api(path,{body:JSON.stringify(data)}); }
  };
  forms.runInNewContext(app);
  function pick(name, size=1) { nodes.imp_file.files=[{name,size}]; return nodes.imp_file.onchange(); }
  function type(value) { nodes.imp_txt.value=value; nodes.imp_txt.oninput(); }
  const submit = () => modal.querySelector('.primary');
  return { app, DATA, nodes, dialog, modal, submit, requests, notices, readers, timers, pick, type };
}

test('F07: editing unrelated fields preserves imported multi-line notes in all six forms', async () => {
  const {app,DATA,nodes,requests}=setup({links:[{...link}],routes:[{...route}],
    devices:[{id:4,vpc_id:1,name:'fw',kind:'firewall',subnet_id:3,ip:'192.0.2.1',status:'active'}]});
  for(const [entity,table] of [['Vpc','vpcs'],['Subnet','subnets'],['Device','devices'],
        ['Link','links'],['Route','routes'],['ResPool','res_pools']]){
    const row=DATA[table][0];row.notes='\nline 1\r\n# line 2 & <text>\n';
    app['edit'+entity](row.id);
    const field=nodes[entity==='Device'?'f_dnotes':'f_notes'];
    assert.equal(field.tag,'textarea');assert.equal(field.value,'\nline 1\n# line 2 & <text>\n');
    const saving=app['save'+entity](row.id);
    assert.equal(requests.at(-1).body.data.notes,row.notes,entity);
    requests.at(-1).respond();await saving;
  }
});

test('A04/U02: double submission is exclusive and rejected, malformed and HTTP failures are retryable', async () => {
  const { app, nodes, requests, submit, dialog } = setup();
  app.editSubnet(); nodes.f_name.value='web'; nodes.f_cidr.value='192.0.2.125/255.255.255.128';
  const first=app.saveSubnet(0); app.saveSubnet(0);
  assert.equal(requests.length,1); assert.equal(requests[0].body.data.cidr,'192.0.2.0/25');
  assert.ok(submit().disabled && nodes.f_name.disabled);
  assert.ok(!nodes.modal.querySelectorAll().find(el => el.textContent==='取消').disabled);
  requests[0].reject(new TypeError('offline')); await first;
  assert.equal(submit().disabled,false); assert.equal(nodes.f_name.value,'web');
  assert.match(nodes.form_error.textContent,/失败.*重试/);
  for (const [result,ok,pattern] of [[null,true,/响应格式/],[{},true,/响应格式/],[{ok:false,error:'冲突'},false,/冲突/]]) {
    const p=app.saveSubnet(0); requests.at(-1).respond(result,ok); await p;
    assert.ok(dialog.open && !submit().disabled); assert.match(nodes.form_error.textContent,pattern);
  }
  nodes.f_cidr.value='192.0.2.128/25'; const p=app.saveSubnet(0);
  assert.equal(requests.at(-1).body.data.cidr,'192.0.2.128/25'); requests.at(-1).respond(); await p;
  assert.equal(dialog.open,false); assert.equal(app.reloads,1);
});

test('U01: late inline pool success, stale failures and old saves cannot touch a replacement including a busy one', async () => {
  for (const inline of [true,false]) for (const fail of [true,false]) {
    const { app, nodes, requests, notices, dialog, DATA, submit }=setup();
    app.editVpc(1); nodes.f_res_new.value='slow';
    const a=inline ? app.addResInline() : app.saveVpc(1);
    app.saveVpc(1); assert.equal(requests.length,1); assert.equal(submit().disabled,true);
    if (inline) dialog.cancel({preventDefault(){}});
    app.editVpc(2); const b=app.saveVpc(2);
    if (fail) requests[0].reject(new Error('offline')); else requests[0].respond({ok:true,id:8});
    await a; assert.ok(dialog.open && submit().disabled); assert.equal(nodes.f_res_pool.value,'1');
    assert.equal(DATA.res_pools.length,1); assert.deepEqual(notices,[]); assert.equal(app.reloads,0);
    assert.ok(nodes.form_error.hidden); assert.equal(requests[1].body.data.res_pool_id,'1');
    requests[1].respond(); await b; assert.equal(dialog.open,false);
  }
});

test('N06: VPC status, custom environment, link name and disabled state survive notes-only edits', async () => {
  const { app, nodes, requests, modal, DATA }=setup({links:[{...link,name:'manual-line'}]});
  DATA.vpcs[0].env='legacy'; app.editVpc(1); assert.match(modal.html,/offline/);
  nodes.f_res_new.value='new'; const pool=app.addResInline(); requests[0].respond({ok:true,id:7}); await pool;
  nodes.f_notes.value='changed'; const vpc=app.saveVpc(1);
  const v=requests[1].body.data; assert.equal(v.status,'offline'); assert.equal(v.env,'legacy');
  assert.equal(v.notes,'changed'); assert.equal(String(v.res_pool_id),'7'); requests[1].respond(); await vpc;
  app.editLink(8); assert.match(modal.html,/manual-line.*disabled/); nodes.f_bw.value='8G';
  const save=app.saveLink(8); const l=requests[2].body.data;
  assert.equal(l.name,'manual-line'); assert.equal(l.status,'disabled'); assert.equal(l.bandwidth,'8G');
  requests[2].respond(); await save;
  DATA.links=[]; app.editLink(0,1); nodes.f_b.value='2'; const add=app.saveLink(0);
  assert.equal(requests[3].body.data.name,'A<->C'); assert.equal(requests[3].body.data.status,'active');
  requests[3].respond(); await add;
});

test('N05: hand-entered gateway ↔ link is exclusive and equal link names identify the current peer', async () => {
  const { app, nodes, requests, DATA }=setup({links:[link,{...link,id:10,b_vpc_id:3}],routes:[route]});
  DATA.vpcs.push({id:3,name:'B'}); app.editRoute(9); assert.equal(nodes.f_hop.value,'192.0.2.1');
  assert.match(nodes.f_link.html,/#8.*→ C.*#10.*→ B/);
  nodes.f_link.value='8'; app.routeNextHop(); assert.equal(nodes.f_hop.value,''); assert.ok(nodes.f_hop.disabled);
  nodes.f_hop.value='stale'; const first=app.saveRoute(9);
  assert.equal(requests[0].body.data.next_hop,''); assert.equal(requests[0].body.data.link_id,'8');
  requests[0].respond(); await first; DATA.routes=[{...route,link_id:8}];
  assert.match(app.routeHopText(DATA.routes[0]),/#8.*→ C/); assert.doesNotMatch(app.viewRoutes(),/192\.0\.2\.1/);
  app.editRoute(9); assert.equal(nodes.f_hop.value,''); nodes.f_link.value=''; app.routeNextHop();
  assert.equal(nodes.f_hop.disabled,false); await app.saveRoute(9);
  assert.equal(requests.length,1); assert.match(nodes.form_error.textContent,/网关/);
  nodes.f_hop.value='NVA:west'; const second=app.saveRoute(9);
  assert.equal(requests[1].body.data.link_id,null); assert.equal(requests[1].body.data.next_hop,'NVA:west');
  requests[1].respond(); await second;
});

test('N07: all managed device roles are locked, not separately deletable, and send only manual fields', async () => {
  const { app, nodes, DATA, requests }=setup({devices:endpoints()});
  assert.doesNotMatch(app.viewDevices(),/delEntity/);
  for (const d of DATA.devices) {
    app.delEntity('device',d.id); assert.ok(!nodes['accessux-delete-confirm']); app.editDevice(d.id);
    for (const field of ['f_dkind','f_dvpc','f_dsub','f_dip']) { assert.ok(nodes[field].disabled); nodes[field].value=''; }
    nodes.f_dnotes.value='keep'; const p=app.saveDevice(d.id);
    assert.deepEqual(requests.at(-1).body.data,{id:d.id,name:d.name,model:'R',notes:'keep',status:'standby'});
    requests.at(-1).respond(); await p;
  }
});

test('U03: keyboard-accessible selector and drag preset support four ordinary kinds', async () => {
  const { app, nodes, requests, modal }=setup();
  for (const [kind,label] of Object.entries({switch:'交换机',firewall:'防火墙',server:'服务器',router:'路由器'})) {
    app.editDevice(0,{kind:'server'}); assert.match(modal.html,/<label for="f_dkind">设备类型/);
    assert.equal(nodes.f_dkind.tag,'select'); assert.ok(!nodes.f_dkind.disabled); assert.equal(nodes.f_dkind.value,'server');
    assert.equal(nodes.f_dkind.options.length,4); assert.ok(nodes.f_dkind.html.includes(label));
    nodes.f_dname.value=kind; nodes.f_dkind.value=kind; const p=app.saveDevice(0);
    const d=requests.at(-1).body.data; assert.equal(d.kind,kind); assert.equal(d.ip,'');
    requests.at(-1).respond(); await p;
  }
});

test('U01/U02: device plus peering keeps partial failure and cancellation never starts the next write', async () => {
  const { app,nodes,requests,modal }=setup();
  for (const cancel of [true,false]) {
    app.editDevice(0); nodes.f_dname.value='node'; nodes.f_dpeer_on.checked=true; nodes.f_dpeer.value='2';
    const p=app.saveDevice(0); if (cancel) app.closeModal(); requests.at(-1).respond(); await tick();
    if (cancel) assert.equal(requests.length,1);
    else { assert.equal(requests.at(-1).body.entity,'link'); requests.at(-1).reject(new Error('down')); }
    await p;
  }
  assert.match(modal.html,/设备已保存.*对等连接未确认成功/); assert.doesNotMatch(modal.html,/saveDevice/);
});

test('U01/U02: delete is exclusive and retryable, and stale completion is ignored', async () => {
  const { app, nodes, requests,dialog }=setup(); app.delEntity('subnet',3);
  const button=nodes['accessux-delete-confirm']; const p=button.onclick(); button.onclick(); assert.equal(requests.length,1);
  requests[0].reject(new Error('network')); await p; assert.ok(!button.disabled); assert.match(nodes.form_error.textContent,/删除失败/);
  const retry=button.onclick(); app.closeModal(); app.editVpc(1); requests[1].respond({ok:true}); await retry;
  assert.ok(dialog.open); assert.equal(nodes.f_name.value,'A'); assert.equal(app.reloads,0);
});

test('I01/I02: IPv4 host extraction and ranges use full syntax, both mask conventions and CIDR boundaries', () => {
  const {app}=setup();
  for (const [text,n,start,end] of [
    ['192.0.2.125',32,125,125],['192.0.2.125/025',25,0,127],['192.0.2.125/255.255.255.128',25,0,127],
    ['192.0.2.125/0.0.0.127',25,0,127],['192.0.2.125/255.255.255.255',32,125,125],['192.0.2.125/31',31,124,125]
  ]) {
    assert.equal(app.ipToInt(text),0xc000027d);
    assert.deepEqual(plain(app.netRange(text)),{s:0xc0000200+start,e:0xc0000200+end,n});
  }
  for (const suffix of ['0','0.0.0.0']) assert.deepEqual(plain(app.netRange('255.255.255.255/'+suffix)),{s:0,e:4294967295,n:0});
  for (const text of ['','192.0.2.1/24more','192.0.2.1/24/8','192.0.02.1/24','192.0.2.1/','1.1.1.256',
    '192.0.2.1/255.255.255.00','192.0.2.1/255.0.255.0','192.0.2.1/0.0.0.8','192.0.2.1/ 8','192.0.2.1/+8',
    '192.0.2.1/33','1.2.3','192.0.2.1/1e1','192.0.2.1/24.0','2001:db8::1/64']) {
    assert.equal(app.netRange(text),null,text); assert.ok(Number.isNaN(app.ipToInt(text)),text);
  }
});

test('I01/I03: real overlap is red even across domains, malformed and old subnets never imply safety', () => {
  const {app, DATA, nodes}=setup(); DATA.subnets[0].cidr='192.0.2.125/255.255.255.128';
  DATA.subnets.push({id:4,vpc_id:2,cidr:'192.0.2.64/26'}); app.editLink(0); nodes.f_b.value='2';
  const hint=() => { app.lnkWarn(); return nodes.lnk_warn.textContent; };
  assert.match(hint(),/重叠.*192\.0\.2\.0\/25/); DATA.vpcs[1].routing_domain='outside';
  assert.match(hint(),/SUBNET_OVERLAP.*需核实.*LINK_CROSS_DOMAIN/); assert.equal(nodes.lnk_warn.style.color,'var(--err)');
  DATA.subnets[1].cidr='198.51.100.1'; assert.match(hint(),/需核实/);
  for (const cidr of ['192.0.2.1/24zzz','2001:db8::/64','']) {
    DATA.subnets[1].cidr=cidr; assert.match(hint(),/待核对/); assert.doesNotMatch(hint(),/可以建立连接|按 NAT/);
  }
  DATA.vpcs[1].routing_domain=''; DATA.subnets[1].cidr='192.0.2.127'; assert.match(hint(),/重叠/);
});

test('I02/I04: blank management IP, duplicate host, prefix, network, broadcast, /31 and /32', async () => {
  const {app, DATA, nodes,requests}=setup({devices:[{id:5,vpc_id:1,name:'peer',ip:'192.0.2.1/27'}]});
  app.editDevice(0); const check=ip => { nodes.f_dip.value=ip; app.devCheck(); return nodes.f_dchk.textContent; };
  assert.match(check(''),/DEVICE_NO_SUBNET/); nodes.f_dsub.value='3'; assert.match(check(''),/已挂到/);
  assert.match(check('192.0.2.1'),/地址重复/); assert.match(check('192.0.2.9/24'),/不在子网/);
  assert.match(check('192.0.2.0/28'),/网络地址/); assert.match(check('192.0.2.3/24'),/广播地址/);
  for (const n of [31,32]) {
    DATA.subnets[0].cidr='192.0.2.0/'+n; assert.match(check('192.0.2.0'),/不预留首末地址/);
    if (n===31) assert.doesNotMatch(check('192.0.2.1'),/广播地址/);
  }
  nodes.f_dname.value='new'; check('192.0.2.1/33'); await app.saveDevice(0); assert.equal(requests.length,0);
  check('192.0.2.9/255.255.255.0'); const p=app.saveDevice(0);
  assert.equal(requests[0].body.data.ip,'192.0.2.9/24'); requests[0].respond(); await p;
});

test('IPv4-only writes preserve unchanged historical IPv6 across VPC, subnet, route, device and CE/PE edits', async () => {
  const devices=endpoints(); devices[0].ip='2001:db8::1/64';
  devices.push({id:20,vpc_id:1,name:'legacy',kind:'switch',ip:'2001:db8::2',status:'offline'});
  const {app, DATA, nodes,requests}=setup({devices, links:[{...link,kind:'vpn'}],
    routes:[{...route,dest_cidr:'2001:db8:10::/64',next_hop:'2001:db8::4'}]});
  DATA.vpcs[0].cidr='2001:db8::/48'; DATA.vpcs[0].ext_cidr='2001:db8:1::/48'; DATA.subnets[0].cidr='2001:db8::/64';
  for (const [entity,id,fields] of [['Vpc',1,{f_cidr:'cidr',f_ext_cidr:'ext_cidr'}],['Subnet',3,{f_cidr:'cidr'}],
    ['Route',9,{f_dest:'dest_cidr',f_hop:'next_hop'}],['Device',20,{f_dip:'ip'}],['Link',8,{f_ace:'a_ce'}]]) {
    app['edit'+entity](id); const n=requests.length, same={};
    for (const [field,key] of Object.entries(fields)) {
      same[key]=nodes[field].value; assert.match(same[key],/^2001:db8:/);
      nodes[field].value='2001:db8:ffff::1'; await app['save'+entity](id);
      assert.equal(requests.length,n); assert.match(nodes.form_error.textContent,/IPv6/); nodes[field].value=same[key];
    }
    nodes[entity==='Device'?'f_dnotes':'f_notes'].value='unrelated'; const p=app['save'+entity](id);
    for (const [key,val] of Object.entries(same)) assert.equal(requests[n].body.data[key],val);
    requests[n].respond(); await p;
  }
  for (const hop of ['::','::1','2001:db8::5/64','fe80::1%en0','[::ffff:192.0.2.1]','[2001:db8::1]:443']) {
    assert.throws(() => app.normalizeFormAddresses('route',{dest_cidr:'192.0.2.0/24',next_hop:hop}),/IPv6/);
  }
  assert.throws(() => app.normalizeFormAddresses('vpc',{cidr:'2001:db8::/48'}),/IPv6/);
  const changed={id:20,ip:'192.0.2.9/27'}; app.normalizeFormAddresses('device',changed); assert.equal(changed.ip,'192.0.2.9/27');
});

test('F04: preview B wins over a late A, and only the exact raw preview text can be committed once', async () => {
  const {app, nodes, requests, readers, dialog, pick}=setup(); app.importModal('device');
  assert.match(nodes.imp_txt.value,/备注,子网网段/); assert.ok(nodes.imp_go.disabled);
  const a=pick('A.csv'); readers[0].complete(); await tick(); assert.equal(requests[0].path,'/api/import_file');
  const b=pick('B.csv'); assert.ok(requests[0].signal.aborted); assert.ok(nodes.imp_go.disabled);
  assert.equal(nodes.imp_txt.value,''); app.doImport('device'); assert.equal(requests.length,1);
  readers[1].complete(); await tick(); assert.equal(requests[1].body.filename,'B.csv');
  const text='  # B\nB,server,A,web,192.0.2.2\n'; requests[1].respond(uploaded(text)); await b;
  requests[0].respond(uploaded('A')); await a; assert.equal(nodes.imp_txt.value,text);
  assert.match(nodes.imp_prev.textContent,/B\.csv/); assert.equal(nodes.imp_go.disabled,false);
  const p=nodes.imp_go.onclick(); app.doImport('device'); assert.equal(requests.length,3);
  assert.deepEqual(requests[2].body,{entity:'device',text}); assert.ok(nodes.imp_file.disabled && nodes.imp_go.disabled);
  requests[2].respond(report(false)); await p; assert.equal(dialog.open,false); assert.equal(app.reloads,1);
});

test('F07: worksheet row numbers survive confirmation but not edits to the CSV text', async () => {
  const {app,nodes,requests,readers,pick,type}=setup();
  const text='name,cidr,notes\nA,192.0.2.1,"one\ntwo"';
  for (const edit of [false,true]) {
    app.importModal('vpc'); const pickFile=pick('sparse.xlsx'); readers.at(-1).complete(); await tick();
    requests.at(-1).respond({...uploaded(text),worksheet_rows:true}); await pickFile;
    if(edit){type(text+'\n');const preview=nodes.imp_check.onclick();requests.at(-1).respond(report(true));await preview;}
    const go=nodes.imp_go.onclick();
    assert.deepEqual(requests.at(-1).body,edit?{entity:'vpc',text:text+'\n'}:{entity:'vpc',text,worksheet_rows:true});
    requests.at(-1).respond(report(false));await go;
  }
});

test('F04: read abort, file error, oversized file, invalid preview, and close while pending cannot revive previous data', async () => {
  const {app,nodes,requests,readers,pick}=setup(); app.importModal('vpc');
  assert.match(nodes.imp_txt.value,/路由域,资源池/); const a=pick('A.csv'),b=pick('B.csv'); await a;
  assert.ok(readers[0].aborted); readers[0].complete(); readers[1].fail(); await b;
  assert.ok(nodes.imp_go.disabled); assert.match(nodes.imp_prev.textContent,/读取失败/);
  await pick('C.csv',8*1024*1024+1); assert.equal(readers.length,2); assert.match(nodes.imp_prev.textContent,/8 MiB/);
  const c=pick('D.csv'); readers.at(-1).complete(); await tick();
  requests.at(-1).respond(uploaded('oops',{ok:false,error:'格式错误',errors:[{line:3,error:'字段重复'}]})); await c;
  assert.match(nodes.imp_prev.textContent,/第 3 行：字段重复/); app.doImport('vpc'); assert.equal(requests.length,1);
  const d=pick('E.csv'); readers.at(-1).complete(); await tick(); app.closeModal(); app.importModal('device');
  assert.ok(requests.at(-1).signal.aborted); requests.at(-1).respond(uploaded('E')); await d;
  assert.match(nodes.imp_txt.value,/子网网段/); assert.ok(nodes.imp_go.disabled);
});

test('F04: edited or pasted text invalidates previews; a second, explicit confirmation is required', async () => {
  const {app,nodes,requests,readers,pick,type}=setup(); app.importModal('subnet');
  const f=pick('A.csv'); readers[0].complete(); await tick(); requests[0].respond(uploaded('A')); await f;
  type('new'); assert.ok(nodes.imp_go.disabled); assert.match(nodes.imp_prev.textContent,/重新预演/);
  app.doImport('subnet'); assert.equal(requests.length,1); const obsolete=nodes.imp_check.onclick();
  type('edited'); requests.at(-1).respond(report(true)); await obsolete; assert.ok(nodes.imp_go.disabled);
  const next=nodes.imp_check.onclick(); assert.deepEqual(requests.at(-1).body,{entity:'subnet',text:'edited',dry_run:true});
  requests.at(-1).respond(report(true)); await next; assert.equal(nodes.imp_go.disabled,false);
  nodes.imp_txt.value='unconfirmed'; app.doImport('subnet'); assert.ok(nodes.imp_go.disabled); assert.equal(requests.length,3);
});

test('F08: raw 8 MiB goes through, UTF-8 JSON file and text limits include names, escaping and metadata', async () => {
  const {app,nodes,requests,readers,pick}=setup(), unit=1024*1024; app.importModal('vpc');
  const file=pick('中文.csv',8*unit); readers[0].complete('A'.repeat(4*Math.ceil(8*unit/3))); await tick();
  assert.equal(requests.length,1); assert.equal(requests[0].body.filename,'中文.csv');
  requests[0].respond(uploaded('A')); await file; assert.equal(nodes.imp_go.disabled,false);
  for (const [key,mib,base] of [['b64',12,{entity:'vpc',filename:'中文.csv'}],['text',32,{entity:'vpc'}]]) {
    const payload={...base,[key]:'行\n"'};
    payload[key]+='x'.repeat(mib*unit-Buffer.byteLength(JSON.stringify(payload)));
    assert.equal(Buffer.byteLength(app.importBody(payload,mib)),mib*unit);
    payload[key]+='x'; assert.throws(() => app.importBody(payload,mib),new RegExp(mib+' MiB'));
  }
});

test('U02: network and invalid JSON errors allow retry; mixed results remain until acknowledged', async () => {
  const {app,nodes,requests,dialog,type,timers}=setup(); app.importModal('vpc'); type('edited');
  const preview=nodes.imp_check.onclick(); requests[0].reject(new SyntaxError('json')); await preview;
  assert.match(nodes.imp_prev.textContent,/预演失败/); assert.ok(nodes.imp_go.disabled && !nodes.imp_check.disabled);
  const retry=nodes.imp_check.onclick(); requests[1].respond(report(true,1,[{line:4,error:'地址非法'}])); await retry;
  assert.match(nodes.imp_prev.textContent,/第 4 行/);
  for (const error of [new SyntaxError('json'),new Error('network'),null]) {
    const p=app.doImport('vpc'); if(error) requests.at(-1).reject(error); else requests.at(-1).respond({ok:true}); await p;
    assert.ok(dialog.open && !nodes.imp_go.disabled); assert.match(nodes.imp_out.textContent,/导入失败/);
  }
  const go=nodes.imp_go.onclick(); requests.at(-1).respond(report(false,1,[{line:4,error:'地址非法'}],1)); await go;
  assert.match(nodes.imp_out.textContent,/成功写入 1 条，跳过 1 条，1 行出错\n· 第 4 行：地址非法/);
  assert.ok(dialog.open && nodes.imp_go.disabled && nodes.imp_txt.readOnly); assert.equal(app.reloads,1);
  assert.equal(timers.length,0); assert.equal(nodes.imp_close.textContent,'确认并关闭');
  nodes.imp_check.onclick(); assert.ok(!nodes.imp_txt.readOnly && nodes.imp_go.disabled); assert.equal(nodes.imp_txt.value,'edited');
});

test('U01/U02: closing during import isolates late success or failure from a new dialog', async () => {
  for (const fail of [true,false]) {
    const {app,nodes,requests,dialog,type}=setup(); app.importModal('vpc'); type('old');
    const preview=nodes.imp_check.onclick(); requests[0].respond(report(true)); await preview;
    const go=nodes.imp_go.onclick(); app.closeModal(); app.importModal('vpc'); type('replacement');
    if (fail) requests[1].reject(new Error('late')); else requests[1].respond(report(false)); await go;
    assert.equal(nodes.imp_txt.value,'replacement'); assert.equal(nodes.imp_out.textContent,'');
    assert.ok(dialog.open && !nodes.imp_check.disabled); assert.equal(app.reloads,0);
  }
});

test('F04: changing the visible value during an outstanding preview invalidates the snapshot even without input events', async () => {
  const {app,nodes,requests,pick,type,readers}=setup(); app.importModal('vpc');
  type('manual A'); const a=nodes.imp_check.onclick(); nodes.imp_txt.value='manual B';
  requests[0].respond(report(true)); await a; assert.equal(nodes.imp_txt.value,'manual B'); assert.ok(nodes.imp_go.disabled);
  const file=pick('A.csv'); readers[0].complete(); await tick(); nodes.imp_txt.value='manual C';
  requests[1].respond(uploaded('A')); await file; assert.equal(nodes.imp_txt.value,'manual C');
  app.doImport('vpc'); assert.equal(requests.length,2); assert.ok(nodes.imp_go.disabled);
});

test('F04: a textarea may normalize CR/LF but the original file preview is what gets written', async () => {
  const {app,nodes,requests,pick,readers}=setup(); app.importModal('device'); let value='';
  Object.defineProperty(nodes.imp_txt,'value',{get:()=>value,set:v=>{value=v.replace(/\r\n?/g,'\n');}});
  const raw='  A,server,A,web,192.0.2.1\r\n'; const p=pick('A.csv'); readers[0].complete(); await tick();
  requests[0].respond(uploaded(raw)); await p; assert.notEqual(nodes.imp_txt.value,raw);
  const go=nodes.imp_go.onclick(); assert.equal(requests[1].body.text,raw); requests[1].respond(report(false)); await go;
});

test('N07/I04: health help explains managed endpoints, hop limits, IPv6 and special addresses', () => {
  const {app}=setup({stats:{errors:0,warns:0},issues:[]}); app.ipamUxHeading=app.ipamUxEmpty=()=>'';
  const help=app.viewHealth();
  for (const code of ['CEPE_INVALID','CEPE_MISSING','CEPE_DUPLICATE','CEPE_WRONG_SIDE','CEPE_BAD_IP',
    'ROUTE_TOO_MANY_HOPS','DEVICE_IP_SPECIAL','DEVICE_NO_SUBNET','LEGACY_IPV6']) assert.ok(help.includes(code),code);
});
