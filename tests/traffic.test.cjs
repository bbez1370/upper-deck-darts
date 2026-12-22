const test = require('node:test');
const assert = require('node:assert/strict');
const { pageFor, nextIdentity, privacyDisabled, IDLE, ROTATE } = require('../static/traffic.js');
let counter = 0;
const uuid = () => '00000000-0000-4000-8000-' + String(++counter).padStart(12,'0');
test('only known page categories; never names or query parameters', () => {
  assert.equal(pageFor('/','standings'),'Standings');
  assert.equal(pageFor('/','playerprofile'),'Player Profiles');
  assert.equal(pageFor('/profiles','anything'),'Player Profiles');
  assert.equal(pageFor('/register.html'),'Registration');
  assert.equal(pageFor('/league-info','leagueinfo'),'League Info');
  assert.equal(pageFor('/','constructor'),'Home');
});
test('shared visitor, distinct visit after idle threshold, monthly rotation', () => {
  const first = nextIdentity(null,1000,uuid);
  const next = nextIdentity(first,1000+IDLE-1,uuid);
  assert.equal(next.visit_id,first.visit_id);
  const later = nextIdentity(next,next.last+IDLE,uuid);
  assert.notEqual(later.visit_id,first.visit_id);
  assert.equal(later.visitor_id,first.visitor_id);
  const rotated = nextIdentity(later,first.created+ROTATE,uuid);
  assert.notEqual(rotated.visitor_id,first.visitor_id);
  assert.notEqual(rotated.visit_id,later.visit_id);
});
test('invalid stored identity is replaced', () => {
  const result = nextIdentity({visitor_id:'bad',visit_id:'bad'},1000,uuid);
  assert.match(result.visitor_id,/^[0-9a-f-]{36}$/);
});
test('opt-out, DNT, GPC, basic bot rejection', () => {
  assert.equal(privacyDisabled({},false),false);
  assert.equal(privacyDisabled({},true),true);
  assert.equal(privacyDisabled({globalPrivacyControl:true},false),true);
  assert.equal(privacyDisabled({doNotTrack:'1'},false),true);
  assert.equal(privacyDisabled({userAgent:'Googlebot'},false),true);
  assert.equal(privacyDisabled({webdriver:true},false),true);
});

test('browser tracker records transitions only, never submits identifying URLs', async () => {
  const vm = require('node:vm');
  const fs = require('node:fs');
  const source = fs.readFileSync(require.resolve('../static/traffic.js'),'utf8');
  const calls = [], storage = new Map();
  let section = 'home', observe;
  const count = {textContent:''};
  const toggle = {addEventListener(){},setAttribute(){}};
  const ctx = {
    location:{pathname:'/',search:'?player=private-name'},
    navigator:{userAgent:'Firefox'},
    document:{visibilityState:'visible',getElementById:id=>id==='trafficVisits'?count:toggle,
      querySelector:()=>({id:section}),querySelectorAll:()=>[{}],addEventListener(){}},
    localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
    MutationObserver:class {constructor(fn){observe=fn} observe(){}},
    window:{crypto:{randomUUID:uuid},addEventListener(){}},crypto:{randomUUID:uuid},
    fetch:async (url,opts)=>{calls.push({url,opts});return {ok:true,json:async()=>[{visits:1}]}},
  };
  vm.runInNewContext(source,ctx);
  await new Promise(resolve=>setImmediate(resolve));
  await observe();
  section='standings'; await observe();
  await observe();
  const posts=calls.filter(c=>c.opts.method==='POST').map(c=>JSON.parse(c.opts.body));
  assert.equal(posts.length,2);
  assert.deepEqual(posts.map(p=>p.page),['Home','Standings']);
  assert.equal(posts[0].visit_id,posts[1].visit_id);
  assert.equal(Object.keys(posts[0]).sort().join(','),'event_id,page,visit_id,visitor_id');
  assert.equal(count.textContent,'1');
  storage.set('upper-deck-traffic-opt-out','1');
  section='community'; await observe();
  assert.equal(calls.filter(c=>c.opts.method==='POST').length,2);
});
