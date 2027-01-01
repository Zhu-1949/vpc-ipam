const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const html = fs.readFileSync(require('node:path').join(__dirname, '../web/index.html'),'utf8');
const scripts = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/g)].map(m=>m[1]).filter(Boolean);
for(const script of scripts)new vm.Script(script);
const source = scripts.find(s=>s.includes('function reload()'));
function section(start,end){
  const a=source.indexOf(start), b=source.indexOf(end,a+start.length);
  assert.ok(a>=0 && b>a, start);
  return source.slice(a,b);
}
const handler=section('function layoutStorageKey(', 'function viewKey(')+
  section("$('saveLayout').onclick=async", '// New resources');
const storeKey='vpc:1';
function setup(shared=true){
  const button={}, log=[], writes=[];
  const data={vpcs:[1,2,3].map(id=>({id})),pos:{3:{x:300,y:400}}};
  const c={$:()=>button,root:{isConnected:true},pickerEvents:new AbortController(),
    endLineFocus(){},endNodeInspection(){},confirm:()=>true,tip:m=>log.push(m),
    state:{view:'single',anchor:1},viewKey:s=>'vpc:'+s.anchor,
    current:{graph:{ids:new Set([1,2])},layout:{pos:new Map([[1,{x:17,y:21}],[2,{x:27,y:31}]]),shiftX:7,shiftY:1}},
    prefs:{layoutPolicy:shared?'shared':'independent'},perspectiveSavePending:false,
    positionStore:{[storeKey]:{3:{x:30,y:40}},'vpc:8':{8:{x:8,y:8}}},
    drafts:{[storeKey]:{1:{x:10,y:20},2:{x:20,y:30},3:{x:13,y:14}}},
    autoOnly:new Set([storeKey]),TOPO:{pos:{}},window:{DATA:data},
    readLocal:(key,fallback)=>key==='vpc-perspective-layouts'?c.positionStore:fallback,
    writeLocal:(k,v)=>{writes.push([k,v]);return true;}
  };
  let finish, sent;
  c.postJson=(path,body)=>{assert.equal(path,'/api/topo/save');sent=body.positions;return new Promise(r=>{finish=r;});};
  vm.runInNewContext(handler,c);
  const done=(ok=true,body={ok,saved:2,saved_ids:[1,2],skipped:0,skipped_ids:[]})=>finish({ok,body});
  return {c,button,log,writes,save:()=>button.onclick(),finish:done,sent:()=>JSON.parse(JSON.stringify(sent))};
}
const json=v=>JSON.parse(JSON.stringify(v));
async function main(){
  {
    const s=setup(), p=s.save();
    assert.deepEqual(s.sent(),[{vpc_id:1,x:10,y:20},{vpc_id:2,x:20,y:30}]);
    s.c.drafts[storeKey][1]={x:999,y:777};
    await s.save();assert.equal(s.log.length,1);s.finish();await p;
    assert.deepEqual(s.c.drafts[storeKey],{1:{x:999,y:777},3:{x:13,y:14}});
    assert.deepEqual(json(s.c.window.DATA.pos),{1:{x:10,y:20},2:{x:20,y:30},3:{x:300,y:400}});
    assert.equal(s.button.disabled,false);assert.match(s.log.at(-1),/仍有未保存/);
  }
  {
    const s=setup(), p=s.save();s.c.drafts[storeKey]={};s.finish();await p;
    assert.ok(s.c.autoOnly.has(storeKey));
  }
  {
    const s=setup(), p=s.save();s.c.state.anchor=3;s.finish();await p;assert.equal(s.log.length,0);
  }
  for(const ok of [true,false]){
    const s=setup(), p=s.save();s.c.pickerEvents.abort();s.c.root.isConnected=false;
    s.c.$=()=>{throw Error('卸载后访问 DOM');};s.finish(ok);await p;
    assert.equal(s.log.length,0);assert.equal(s.c.perspectiveSavePending,false);
  }
  {
    const s=setup(), p=s.save();s.finish(false);await p;
    assert.ok(s.c.drafts[storeKey][2]);assert.deepEqual(json(s.c.window.DATA.pos),{3:{x:300,y:400}});
    assert.equal(s.button.disabled,false);assert.match(s.log.at(-1),/失败/);
  }
  {
    const s=setup(), p=s.save();s.finish(true,{});await p;
    assert.ok(s.c.drafts[storeKey][1]);assert.ok(s.c.drafts[storeKey][2]);
    assert.deepEqual(json(s.c.window.DATA.pos),{3:{x:300,y:400}});assert.match(s.log.at(-1),/失败/);
  }
  {
    const s=setup(), p=s.save();s.finish(true,{ok:true,saved:1,saved_ids:[1],skipped:1,skipped_ids:[2]});await p;
    assert.deepEqual(json(s.c.window.DATA.pos),{1:{x:10,y:20},3:{x:300,y:400}});
    assert.deepEqual(s.c.drafts[storeKey],{2:{x:20,y:30},3:{x:13,y:14}});assert.match(s.log.at(-1),/跳过 1/);
  }
  {
    const s=setup(false);await s.save();
    assert.deepEqual(json(s.writes),[['vpc-perspective-layouts:vpc:1',{1:{x:10,y:20},2:{x:20,y:30},3:{x:30,y:40}}]]);
    assert.ok(s.c.positionStore['vpc:8'][8]);assert.deepEqual(s.c.drafts[storeKey],{3:{x:13,y:14}});
    assert.deepEqual(s.c.window.DATA.pos,{3:{x:300,y:400}});
  }
  {
    const s=setup(false);s.c.writeLocal=()=>false;await s.save();
    assert.deepEqual(s.c.positionStore[storeKey],{3:{x:30,y:40}});assert.ok(s.c.drafts[storeKey][2]);
  }
  const ctx={DATA:{devices:[]},vm:new Map([[1,{cidr:'192.0.2.0/28'}],[2,{cidr:'192.0.2.16/28'}]]),
    title:id=>String(id),esc:s=>String(s),rr:()=>[]};
  vm.runInNewContext(section('var KINDNAME=','function esc(')+section('const priv=','const esc=')+section('function linkDetailContent','// A line focus'),ctx);
  const compact=section('],d=roundPath(points),x=(points[0].x','  edge.innerHTML=').match(/,band=(.*?),bandWidth=/)[1];
  for(const [k,text,cepe] of [['vpn','VPN',true],['cn2_1124','CN2-1124',true],['cloud_dedicated','云专网',true],['peering','对等连接',false],['other','other',false]]){
    ctx.l={id:30,kind:k,a_vpc_id:1,b_vpc_id:2,bandwidth:'10M'};
    ctx.DATA.devices=['a_ce','a_pe','b_ce','b_pe'].map((cepe,i)=>({link_id:30,vpc_id:i<2?1:2,cepe,ip:'192.0.2.'+(40+i)+'/30'}));
    const detail=ctx.linkDetailContent(ctx.l);assert.equal(vm.runInNewContext(compact,ctx),text+' · 10M');
    for(const d of ctx.DATA.devices)assert.equal(detail.includes(d.ip),cepe);
    assert.equal(detail.includes(ctx.vm.get(1).cidr),!cepe);
    if(cepe){ctx.DATA.devices.pop();assert.match(ctx.linkDetailContent(ctx.l),/未登记/);}
  }
  const mainEl={},valid={stats:{},issues:[],vpcs:[],links:[],devices:[],routes:[],subnets:[]};
  const boot={document:{getElementById:()=>mainEl},DATA:null,PATH:null,PATH_REQ:0,render(){boot.rendered=boot.DATA;},toast:msg=>{boot.msg=msg;}};
  vm.runInNewContext(section('var loadRequest=','function render()'),boot);
  for(const bad of [async()=>{throw Error('network');},async()=>({ok:false,body:valid}),async()=>({ok:true,body:{}})]){
    boot.api=bad;assert.equal(await boot.reload(),false);assert.equal(boot.DATA,null);assert.match(mainEl.innerHTML,/onclick="reload\(\)"/);
  }
  boot.api=async()=>({ok:true,body:valid});assert.equal(await boot.reload(),true);assert.equal(boot.rendered,valid);
  boot.api=async()=>{throw Error('network');};assert.equal(await boot.reload(),false);assert.equal(boot.DATA,valid);assert.match(boot.msg,/刷新失败/);
  console.log('PASS: inline scripts parse; shared save snapshots, new drags, hidden nodes, reset, view switch, double save, detached success/failure, retryable save, local merge/quota; five line types and missing CE/PE; first-load network/HTTP/shape failures, successful retry and retained data.');
}
main().catch(err=>{console.error(err);process.exitCode=1;});
