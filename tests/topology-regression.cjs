'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname, '../web/index.html'), 'utf8');
const source = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/g)]
  .map(m => m[1]).find(script => script.includes('function reload()'));
new vm.Script(source);
function section(start, end) {
  const a = source.indexOf(start), b = source.indexOf(end, a + start.length);
  assert.ok(a >= 0 && b > a, start);
  return source.slice(a, b);
}
// Run the production entry point. Only instrument call counts and draft state;
// no browser, network, timers or application database are involved.
const entry = section('// Approved flat perspective topology.', '\nreload();');
const script = new vm.Script(section('var KINDNAME=', 'function esc(') +
  section('function pathSets(', 'function pathSourceOptions(') + entry
    .replace(/function (unrooted|layered|routeAll|markup)\([^)]*\)\s*\{/g,
      (header, fn) => header + 'calls.' + fn + '++;')
    .replace('window.topologyExportGraph=exportGraph;',
      'window.inspectView=()=>({current,drafts,autoOnly,factor});$&'));
const json = v => JSON.parse(JSON.stringify(v));
const link = (id, a, b, kind = 'peering') => ({id, a_vpc_id:a, b_vpc_id:b, kind, status:'active'});
function fixture(ids, pairs, pos = {}) {
  return {vpcs:ids.map(id => ({id,name:'VPC ' + id,cidr:'test/' + id})), pos,
    links:pairs.map((pair, i) => link(i + 1, ...pair)), subnets:[], routes:[], devices:[]};
}
const components = () => fixture([1,2,3,4], [[1,2],[3,4]]);
const sharedPrefs = () => new Map([['vpc-perspective-prefs', '{"layoutPolicy":"shared"}']]);
const answer = (saved, skipped = []) => ({ok:!!saved.length,body:{ok:!!saved.length,
  saved:saved.length,saved_ids:saved,skipped:skipped.length,skipped_ids:skipped}});

// Minimal DOM for the node/line groups that the real markup() emits.
function element(classes = '', id) {
  const names = new Set(classes.split(' ').filter(Boolean));
  const el = {dataset:{id:String(id)},attributes:{},children:[],events:{},hidden:true,
    style:{setProperty(k,v){this[k]=v;},removeProperty(k){delete this[k];}},
    classList:{add:(...a)=>a.forEach(x=>names.add(x)),remove:(...a)=>a.forEach(x=>names.delete(x)),
      contains:n=>names.has(n),toggle:(n,b)=>b ? names.add(n) : names.delete(n)},
    setAttribute(k,v){this.attributes[k]=String(v);if(k==='class'){names.clear();this.classList.add(...v.split(' '));}},
    getAttribute(k){return this.attributes[k];},hasAttribute(k){return k in this.attributes;},
    removeAttribute(k){delete this.attributes[k];},
    addEventListener(k,f){this.events[k]=f;},setPointerCapture(){},focus(){},close(){},
    insertAdjacentHTML(){},closest(selector){return this.matches(selector) ? this : null;},
    getBoundingClientRect:()=>({left:0,top:0,bottom:100,right:100,width:100,height:100}),
    appendChild(n){n.remove();n.parent=this;this.children.push(n);return n;},
    remove(){if(this.parent)this.parent.children=this.parent.children.filter(n=>n!==this);},
    cloneNode(){const n=element([...names].join(' '));n.attributes={...this.attributes};return n;},
    after(n){this.parent.appendChild(n);},
    matches(s){const key=s.match(/\[data-id="(\d+)"\]/);return (!key || key[1]===this.dataset.id) &&
      [...s.matchAll(/\.([\w-]+)/g)].every(m=>names.has(m[1]));},
    querySelectorAll(s){return this.children.filter(n=>s.split(',').some(q=>n.matches(q)));},
    querySelector(s){return this.querySelectorAll(s)[0] || null;}
  };
  return el;
}
function browser(data, {store = new Map(), anchor, memory, width = 940, height = 540} = {}) {
  const els = new Map(), get = id => {if (!els.has(id)) els.set(id,element()); return els.get(id);};
  const root=element(), scene=get('scene'), vp=get('viewport'), lines=get('lines'), nodes=get('nodes');
  const calls={unrooted:0,layered:0,routeAll:0,markup:0}, posts=[], exports=[], edits=[], alerts=[];
  root.isConnected=true;root.querySelector=s=>get(s.replace(/^#p-/,''));
  root.querySelectorAll=scene.querySelectorAll=s=>[...lines.querySelectorAll(s),...nodes.querySelectorAll(s)];
  Object.assign(vp,{clientWidth:width,clientHeight:height,scrollLeft:0,scrollTop:0,
    scrollTo(x,y){this.scrollLeft=x;this.scrollTop=y;},
    scrollBy(x,y){this.scrollTo(this.scrollLeft+x,this.scrollTop+y);}});
  function host(el) {
    Object.defineProperty(el,'innerHTML',{set(markup){
      this.firstElementChild=element();this.firstElementChild.raw=markup;
      if(this!==scene)return;
      lines.children=[];nodes.children=[];
      for(const m of markup.matchAll(/<g class="(node|expand|lineAction)" data-action="[^"]+" data-id="(\d+)"/g)){
        const group=element(m[1],m[2]);
        if(m[1]==='lineAction'){group.innerHTML='wire';group.appendChild(element('wire'));lines.appendChild(group);}
        else nodes.appendChild(group);
      }
    }});
    return el;
  }
  host(scene);
  const ctx={DATA:data,PATH:null,TOPO:{pos:{}},calls,URLSearchParams,AbortController,Math,
    location:{hash:anchor ? '#vpc='+anchor : ''},perspectiveMemory:memory,
    document:{getElementById:()=>root,body:element(),querySelector:()=>null,
      addEventListener(type,fn){if(type==='keydown')this.keydown=fn;},
      createElement:()=>host(element()),createElementNS:()=>element()},
    getComputedStyle:()=>({getPropertyValue:()=> '#147f7d'}),
    XMLSerializer:class {serializeToString(el){return el.raw;}},ResizeObserver:class{observe(){}disconnect(){}},
    localStorage:{getItem:k=>store.get(k)??null,setItem:(k,v)=>store.set(k,v)},
    render(){},paintTopo(){},addEventListener(){},setTimeout(){},clearTimeout(){},
    confirm:()=>true,toast:msg=>alerts.push(msg),paletteHtml:()=>'',DEVKIND:{router:1},
    editVpc:(...a)=>edits.push(['vpc',...a]),editDevice:(...a)=>edits.push(['device',...a]),
    routeHopText:r=>'互联 #'+r.link_id+' → VPC 2',
    exportTopology:(...args)=>exports.push(args),
    postJson:async(url,payload)=>{assert.equal(url,'/api/topo/save');posts.push(json(payload.positions));
      return answer(payload.positions.map(p=>p.vpc_id));}};
  ctx.window=ctx;script.runInNewContext(ctx);ctx.bindTopo();
  const ui=ctx.perspectiveUi, view=()=>ctx.inspectView(), node=id=>nodes.querySelector('.node[data-id="'+id+'"]');
  function drag(id,dx,dy){
    const e={target:node(id),button:0,clientX:0,clientY:0,pointerId:1};vp.onpointerdown(e);
    e.clientX=dx*view().factor;e.clientY=dy*view().factor;vp.onpointermove(e);vp.onpointerup(e);
  }
  return {ctx,store,ui,view,get,vp,scene,lines,nodes,root,calls,posts,exports,edits,alerts,node,drag,
    graph:scope=>ctx.topologyExportGraph(scope),click:id=>get(id).onclick(),
    change:view=>{get('viewMode').value=view;get('viewMode').onchange();},
    edge:id=>lines.querySelector('[data-id="'+id+'"]'),snapshot:()=>json(ui.snapshot()),
    message:()=>get('toast').textContent};
}
function noOverlap(nodes){
  for(const [i,a] of nodes.entries())for(let j=0;j<i;j++){
    const b=nodes[j];assert.ok(Math.abs(a.x-b.x)>=a.w || Math.abs(a.y-b.y)>=a.h, a.id+' overlaps '+b.id);
  }
}

test('Escape returns from full canvas when saving lost button focus; dialogs retain priority',async()=>{
  const b=browser(fixture([1,2],[[1,2]]));b.click('full');await b.click('saveLayout');
  const doc=b.ctx.document,event={key:'Escape',target:doc.body,preventDefault(){this.defaultPrevented=true;}};
  b.get('prefs').open=true;doc.keydown(event);assert.ok(b.get('sheet').classList.contains('full'));
  b.get('prefs').open=false;doc.keydown(event);assert.ok(event.defaultPrevented);
  assert.equal(b.get('sheet').classList.contains('full'),false);
});

test('active adapter: drag and drop, focus, save and export use the original model',async()=>{
  const b=browser(fixture([1,2,3],[[1,2],[2,3]]),{anchor:1});
  assert.match(b.ctx.topoHtml(),/id="perspectiveRoot"/);
  for(const kind of ['__vpc__','router'])b.vp.events.drop({target:b.node(2),preventDefault(){},dataTransfer:{getData:()=>kind}});
  assert.deepEqual(json(b.edits),[['vpc'],['device',0,{kind:'router',vpc_id:2}]]);
  const initial=b.graph().nodes;b.drag(2,50,10);assert.equal(b.posts.length,0);
  const moved=b.graph().nodes;assert.equal(moved[1].x,initial[1].x+50);
  b.ui.openLine(2);assert.equal(b.snapshot().focus,2);assert.equal(b.snapshot().ids.length,3);
  assert.deepEqual(b.graph().nodes,moved);assert.equal(b.graph('global').nodes.length,3);
  b.click('closeFocus');assert.deepEqual(b.graph().nodes,moved);
  for(const fmt of ['png','jpg','drawio','vsdx']){b.get('format').value=fmt;b.click('export');assert.deepEqual(b.exports.at(-1),[fmt,'current']);}
  await b.click('saveLayout');assert.match(b.message(),/独立布局已保存/);assert.equal(b.posts.length,0);
});

test('one active topology entry and one four-format export handler, with no SVG rebinding',()=>{
  for(const name of ['topoHtml','bindTopo','paintTopo']){
    assert.equal((source.match(new RegExp('function\\s+'+name+'\\s*\\(', 'g'))||[]).length,1);
    assert.doesNotMatch(source,new RegExp('\\b'+name+'\\s*='));
  }
  assert.equal((entry.match(/\$\('export'\)\.onclick\s*=/g)||[]).length,1);
  assert.doesNotMatch(entry,/exportedSvg|image\/svg\+xml/);
});

test('reloading an expanded chain only restores reachable expanded ancestors',()=>{
  const b=browser(fixture([1,2,3,4],[[1,2],[2,3]]),{anchor:1});
  b.ui.action('expand',2);assert.deepEqual(b.snapshot().ids,[1,2,3]);
  b.ui.cleanup();const memory=b.ctx.perspectiveMemory;
  for(const [ids,pairs,visible] of [
    [[1,2,3,4],[[2,3]],[1]],
    [[1,2,3,4],[[1,4],[4,2],[2,3]],[1,4]], // unexpanded 4 blocks the obsolete route to 2
    [[1,3,4],[],[1]]
  ]){
    const fresh=browser(fixture(ids,pairs),{memory});
    assert.deepEqual(fresh.snapshot().expanded,[1]);assert.deepEqual(fresh.snapshot().ids,visible);
    assert.deepEqual(json(fresh.graph().nodes.map(n=>n.id)),visible.map(id=>'v'+id));
    assert.equal(fresh.graph().edges.length,visible.length-1);
    assert.equal(fresh.graph('global').nodes.length,ids.length);
    fresh.change('global');assert.deepEqual(fresh.snapshot().ids,ids);
  }
  const rerouted=browser(fixture([1,2,3,4],[[1,4],[4,2],[2,3]]),{memory});
  rerouted.ui.action('expand',4);assert.deepEqual(rerouted.snapshot().ids,[1,4,2]);
});

test('saving disjoint shared views reserves hidden coordinates and persists only visible IDs',async()=>{
  const data=components(),b=browser(data,{store:sharedPrefs(),anchor:1});
  await b.click('saveLayout');const first=json(data.pos);
  b.ui.action('observe',3);await b.click('saveLayout');
  assert.deepEqual(b.posts.map(rows=>rows.map(p=>p.vpc_id)),[[1,2],[3,4]]);
  assert.deepEqual(json(data.pos[1]),first[1]);assert.deepEqual(json(data.pos[2]),first[2]);
  const global=b.graph('global');noOverlap(global.nodes);assert.equal(global.edges.length,2);
  for(const n of global.nodes){
    const saved=data.pos[n.id.slice(1)];assert.equal(n.x+n.w/2,saved.x);assert.equal(n.y+n.h/2,saved.y);
  }
  b.change('global');assert.deepEqual(b.graph().nodes,global.nodes);
  assert.deepEqual(json(browser(data).graph().nodes),json(global.nodes));
});

test('overlapping saved components shift together without changing storage on render or export',()=>{
  const data=components();data.pos={1:{x:154,y:190},2:{x:582,y:190},3:{x:154,y:190},4:{x:582,y:190}};
  const baseline=json(data.pos),b=browser(data);const {nodes}=b.graph('global');noOverlap(nodes);
  assert.equal(nodes[3].x-nodes[2].x,428);assert.equal(nodes[3].y,nodes[2].y);
  assert.match(b.message(),/重叠/);assert.deepEqual(data.pos,baseline);
  const local=browser(data,{anchor:3,store:sharedPrefs()});
  assert.ok(local.view().current.layout.pos.get(3).y>190);assert.deepEqual(data.pos,baseline);
  const connected=browser(fixture([1,2],[[1,2]],{1:{x:10,y:50},2:{x:10,y:50}}));
  noOverlap(connected.graph().nodes);
});

test('shared save finishing on a different view cannot allow stale overlapping coordinates',async()=>{
  const b=browser(components(),{anchor:1,store:sharedPrefs()});let finish;
  b.ctx.postJson=()=>new Promise(resolve=>{finish=resolve;});
  const first=b.click('saveLayout');b.ui.action('observe',3);finish(answer([1,2]));await first;
  const hidden=b.ctx.DATA.pos[1];let sent;
  b.ctx.postJson=async(_,body)=>{sent=body;return answer([3,4]);};
  await b.click('saveLayout');assert.equal(sent,undefined);assert.match(b.message(),/核对/);
  await b.click('saveLayout');assert.ok(sent.positions[0].y>hidden.y);noOverlap(b.graph('global').nodes);
});

test('two tabs save different independent views without rewriting other or legacy data',async()=>{
  const store=new Map([['vpc-perspective-layouts',JSON.stringify({'vpc:1':{1:{x:360,y:210},4:{x:300,y:888}}})]]);
  const legacy=store.get('vpc-perspective-layouts');
  const a=browser(components(),{anchor:1,store}),b=browser(components(),{anchor:3,store});
  assert.equal(a.view().current.layout.pos.get(1).x,360);
  b.drag(3,65,12);await b.click('saveLayout');const other=store.get('vpc-perspective-layouts:vpc:3');
  a.drag(1,30,0);await a.click('saveLayout');assert.equal(store.get('vpc-perspective-layouts'),legacy);
  assert.ok(other);assert.equal(store.get('vpc-perspective-layouts:vpc:3'),other);
  const persisted=JSON.parse(store.get('vpc-perspective-layouts:vpc:1'));
  assert.equal(persisted[1].x,390);assert.equal(persisted[4].y,888);
  const fresh=browser(components(),{anchor:3,store});assert.equal(fresh.view().current.layout.pos.get(3).x,JSON.parse(other)[3].x);
});

test('same-view conflict retains drafts; a change confined to a hidden point merges',async()=>{
  const store=new Map(),key='vpc-perspective-layouts:vpc:1';
  const a=browser(components(),{anchor:1,store}),b=browser(components(),{anchor:1,store});
  let locked; a.ctx.navigator={locks:{request:async(name,fn)=>{locked=name;return fn();}}};
  b.drag(1,88,2);await b.click('saveLayout');const other=store.get(key);
  a.drag(1,32,0);await a.click('saveLayout');assert.equal(locked,key);
  assert.match(a.message(),/其他标签页/);assert.equal(store.get(key),other);assert.ok(a.view().drafts['vpc:1'][1]);
  const later=browser(components(),{anchor:1,store});
  store.set(key,JSON.stringify({...JSON.parse(other),4:{x:300,y:480}}));
  later.drag(1,19,0);await later.click('saveLayout');assert.equal(JSON.parse(store.get(key))[4].y,480);
  assert.equal(JSON.parse(store.get(key))[1].x,JSON.parse(other)[1].x+19);
});

const query=()=>({forward:{links:[1,2,3],vpcs:[1,2,3,4]},reverse:{links:[3,4],vpcs:[4,3,1]},
  query:{src_vpc_id:1},target:{vpc_id:4}});
test('path updates and clears preserve the graph and restore all directions through focus',()=>{
  const b=browser(fixture([1,2,3,4],[[1,2,'cloud_dedicated'],[2,3],[3,4],[3,1]]),{width:380});
  function check(){
    for(const [i,name] of ['path-fwd','path-fwd','path-both','path-rev'].entries()){
      assert.ok(b.edge(i+1).classList.contains('p-path'));assert.ok(b.edge(i+1).classList.contains(name));
    }
    assert.equal(b.edge(3).querySelectorAll('.path-both-rev').length,1);
    assert.ok(b.node(1).classList.contains('path-src'));assert.ok(b.node(4).classList.contains('path-dst'));
    assert.ok(b.node(3).classList.contains('path-rev-vpc'));assert.ok(b.node(2).classList.contains('path-fwd-vpc'));
  }
  const before={...b.calls};b.ctx.PATH=query();b.ctx.paintTopo();b.ui.refresh();check();assert.deepEqual(b.calls,before);
  b.ui.action('node',1);b.ui.action('closeDetail');check();
  b.ui.openLine(3);check();b.ui.action('closeDetail');check();
  b.ui.openLine(1);b.click('fit');check();b.click('closeFocus');check();
  b.ui.openLine(4);b.ui.action('node',3);check();b.ui.action('closeDetail');check();
  b.ctx.PATH=null;b.ctx.paintTopo();
  for(const e of b.lines.children)for(const name of ['p-path','path-fwd','path-rev','path-both'])assert.ok(!e.classList.contains(name));
  assert.equal(b.edge(3).querySelectorAll('.path-both-rev').length,0);assert.ok(!b.node(1).classList.contains('path-src'));
  assert.equal(b.calls.routeAll,before.routeAll);assert.equal(b.calls.unrooted,before.unrooted);
  assert.match(html,/.lineAction.p-path .wire{[^}]*stroke-dasharray:none/);
  assert.match(html,/.path-rev .wire{[^}]*stroke-dasharray:7 4/);
  assert.match(html,/.path-both-rev{[^}]*stroke-dasharray:7 5/);
});

test('inspecting a temporarily visible endpoint restores the original projection and path classes',()=>{
  const b=browser(fixture([1,2,3],[[1,2],[2,3]]),{anchor:1});
  b.ctx.PATH=query();b.ctx.paintTopo();b.ui.openLine(2);b.ui.action('node',3);
  assert.ok(b.edge(2).classList.contains('path-fwd'));assert.equal(b.graph().nodes.length,2);
  b.click('back');assert.deepEqual(b.snapshot().ids,[1,2]);assert.ok(b.edge(1).classList.contains('path-fwd'));
});

test('route detail and filtering share the resolved next-hop formatter',()=>{
  const data=components();data.routes=[{id:12,vpc_id:1,link_id:1,dest_cidr:'network',next_hop:'stale',metric:10}];
  const b=browser(data);b.ui.openLine(1);assert.match(b.get('details').innerHTML,/互联 #1 → VPC 2/);
  b.click('closeFocus');b.ui.action('node',1);b.ui.action('tab',0,'routes');
  b.get('details').events.input({target:{id:'p-detailFilter',value:'VPC 2'}});
  assert.match(b.get('records').innerHTML,/互联 #1 → VPC 2/);assert.doesNotMatch(b.get('records').innerHTML,/stale/);
});

test('fit covers a long chain, very distant pins and a short viewport; zoom reaches an absolute range',()=>{
  const ids=Array.from({length:40},(_,i)=>i+1),chain=fixture(ids,ids.slice(1).map(i=>[i-1,i]));
  const long=browser(chain,{anchor:1,width:380,height:240});
  for(let i=2;i<40;i++)long.ui.action('expand',i);
  assert.ok(long.view().current.layout.w>13000);
  const far=browser(fixture([1,2],[[1,2]],{1:{x:-95000,y:-160000},2:{x:74000,y:260000}}),{width:180,height:100});
  for(const b of [long,far]){
    b.click('fit');const svg=b.scene.firstElementChild,fit=b.view().factor;
    assert.ok(fit<.05&&fit>0);assert.ok(parseFloat(svg.style.width)<=b.vp.clientWidth);
    assert.ok(parseFloat(svg.style.height)<=b.vp.clientHeight);
    b.click('minus');assert.ok(b.view().factor<fit);
    for(let i=0;i<100;i++)b.click('plus');assert.equal(b.view().factor,3.5);
    b.ui.openLine(1);b.click('closeFocus');assert.equal(b.view().factor,3.5);
    b.click('fit');assert.equal(b.view().factor,fit);
  }
});

test('zero, absent or contradictory acknowledgements retain drafts and never report success',async()=>{
  for(const reply of [answer([],[1,2]),{ok:true,body:{ok:true,saved:0}},{ok:true,body:{}},answer([1,1]),answer([1,9])]){
    const b=browser(components(),{anchor:1,store:sharedPrefs()});b.click('reset');b.drag(1,20,10);
    b.ctx.postJson=async()=>reply;await b.click('saveLayout');
    assert.ok(b.view().drafts['vpc:1'][1]);assert.ok(b.view().autoOnly.has('vpc:1'));
    assert.deepEqual(b.ctx.DATA.pos,{});assert.deepEqual(b.ctx.TOPO.pos,{});
    assert.match(b.message(),/失败/);assert.doesNotMatch(b.message(),/已保存/);assert.equal(b.get('saveLayout').disabled,false);
  }
});

test('partial acknowledgements clear only confirmed drafts, successful retry clears the rest',async()=>{
  const b=browser(components(),{anchor:1,store:sharedPrefs()});b.click('reset');b.drag(1,12,5);b.drag(2,8,2);
  b.ctx.postJson=async()=>answer([1],[2]);await b.click('saveLayout');
  assert.deepEqual(Object.keys(b.ctx.DATA.pos),['1']);assert.deepEqual(Object.keys(b.ctx.TOPO.pos),['1']);
  assert.deepEqual(Object.keys(b.view().drafts['vpc:1']),['2']);assert.match(b.message(),/跳过 1.*未保存/);
  assert.ok(b.view().autoOnly.has('vpc:1'));
  b.ctx.postJson=async()=>answer([2,1]);await b.click('saveLayout');
  assert.deepEqual(Object.keys(b.ctx.DATA.pos),['1','2']);assert.deepEqual(Object.keys(b.view().drafts['vpc:1']),[]);
  assert.ok(!b.view().autoOnly.has('vpc:1'));assert.doesNotMatch(b.message(),/未保存/);
});

test('slow confirmation does not clear a newer drag or a newer reset',async()=>{
  for(const reset of [false,true]){
    const b=browser(components(),{anchor:1,store:sharedPrefs()});b.drag(1,12,4);let finish;
    b.ctx.postJson=()=>new Promise(resolve=>{finish=resolve;});const pending=b.click('saveLayout');
    await b.click('saveLayout');assert.match(b.message(),/正在保存/);
    if(reset)b.click('reset');else b.drag(1,20,8);
    finish(answer([1,2]));await pending;assert.match(b.message(),/未保存/);
    if(reset)assert.ok(b.view().autoOnly.has('vpc:1'));else assert.ok(b.view().drafts['vpc:1'][1]);
  }
});

function ring(count,edges){
  const ids=Array.from({length:count},(_,i)=>i+1),pairs=[];
  for(let hop=1;pairs.length<edges;hop++)for(let i=0;i<count&&pairs.length<edges;i++)pairs.push([i+1,(i+hop)%count+1]);
  return fixture(ids,pairs);
}
for(const [n,m] of [[10,15],[50,100],[200,500],[500,1500]]){
  test('global '+n+' VPC / '+m+' links: no pairwise full-edge scoring or repeated layout on path refresh',()=>{
    const data=ring(n,m);let reads=0;
    for(const edge of data.links){
      const a=edge.a_vpc_id;Object.defineProperty(edge,'a_vpc_id',{get(){reads++;return a;}});
    }
    const b=browser(data);assert.equal(b.calls.unrooted,1);assert.equal(b.calls.routeAll,1);
    assert.equal(b.view().current.graph.ids.size,n);assert.equal(b.view().current.paths.size,m);
    // A count rather than a wall-clock threshold catches the old O(V²E) loop on slow and fast hosts.
    assert.ok(reads<m*80,'too many repeated full edge scans: '+reads);
    const before={...b.calls};b.ctx.PATH=query();b.ctx.paintTopo();assert.deepEqual(b.calls,before);
    const graph=b.graph('global');assert.equal(graph.nodes.length,n);assert.equal(graph.edges.length,m);noOverlap(graph.nodes);
    for(const e of graph.edges){
      assert.ok(e.points.length>=2);assert.ok(e.points.every(p=>Number.isFinite(p.x)&&Number.isFinite(p.y)));
      for(let i=1;i<e.points.length;i++)assert.ok(e.points[i-1].x===e.points[i].x||e.points[i-1].y===e.points[i].y);
    }
    assert.equal(b.calls.routeAll,1);assert.equal(b.calls.unrooted,1);
  });
}
test('complete pins bypass auto layout on mount, drag, highlight and export; reset is explicit',()=>{
  const data=ring(8,12);for(let id=1;id<=8;id++)data.pos[id]={x:id*400,y:190};
  const b=browser(data);assert.equal(b.calls.unrooted,0);assert.equal(b.calls.layered,0);
  b.drag(4,30,80);assert.equal(b.view().current.layout.pos.get(4).x,1630);assert.equal(b.calls.unrooted,0);
  const before={...b.calls};b.ctx.PATH=query();b.ctx.paintTopo();assert.deepEqual(b.calls,before);
  b.graph('global');assert.equal(b.calls.routeAll,before.routeAll);assert.equal(b.calls.unrooted,0);
  b.click('reset');assert.equal(b.calls.unrooted,1);assert.equal(data.pos[4].x,1600);
  const local=browser(data,{anchor:1,store:sharedPrefs()});assert.equal(local.calls.layered,0);
});

test('unfixed drag reuses automatic assignment; irregular manual positions avoid an unbounded grid',()=>{
  const data=ring(200,500),b=browser(data);b.drag(1,7,9);assert.equal(b.calls.unrooted,1);
  for(let id=1;id<=200;id++)data.pos[id]={x:id*395,y:id*84};
  const manual=browser(data);assert.equal(manual.calls.unrooted,0);assert.equal(manual.view().current.paths.size,500);
  assert.equal(manual.view().current.layout.pos.get(200).x,79000);
});

test('empty data does not attempt layout or save',async()=>{
  const b=browser(fixture([],[]));b.click('fit');b.click('plus');b.ui.refresh();await b.click('saveLayout');
  assert.deepEqual(b.snapshot().ids,[]);assert.equal(b.calls.unrooted,0);assert.equal(b.calls.layered,0);
  assert.equal(b.posts.length,0);assert.equal(b.get('saveLayout').disabled,true);assert.equal(b.graph().nodes.length,0);
});

test('an earlier unsaved component leaves the exact later pinned coordinates intact',()=>{
  const original=browser(components()),first=original.view().current.layout.pos.get(1);
  const data=components();data.pos={3:{x:first.x,y:first.y},4:{x:first.x+430,y:first.y}};
  const b=browser(data);noOverlap(b.graph().nodes);
  for(const id of [3,4]){
    const p=b.view().current.layout.pos.get(id);assert.equal(p.x,data.pos[id].x);assert.equal(p.y,data.pos[id].y);
  }
});

test('a partial reset confirmation keeps its accepted point on later drags',async()=>{
  const b=browser(components(),{anchor:1,store:sharedPrefs()});b.click('reset');b.drag(1,15,6);b.drag(2,7,0);
  b.ctx.postJson=async()=>answer([1],[2]);await b.click('saveLayout');
  b.drag(2,6,3);const p=b.view().current.layout.pos.get(1);
  assert.equal(p.x,b.ctx.DATA.pos[1].x);assert.equal(p.y,b.ctx.DATA.pos[1].y);
});
