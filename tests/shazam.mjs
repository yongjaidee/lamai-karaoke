// node --test tests/shazam.mjs
// Last-resort Shazam discovery fallback contract, exercised through the real
// findLyrics/renderCandidates/loadLyrics/handleCmd code in static/index.html
// (same vm-extraction approach as captions.mjs). The native WKWebView search
// and lyrics fetch are mocked at the bridge boundary; live WKWebView behaviour
// is verified separately.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import vm from 'node:vm';

const html = await readFile(new URL('../static/index.html', import.meta.url), 'utf8');

// Slice A: the shazam discovery helpers (empty until the feature exists).
function sliceA() {
  const s = html.indexOf('// === shazam-discovery-start ===');
  const e = html.indexOf('// === shazam-discovery-end ===');
  return s >= 0 && e > s ? html.slice(s, e) : '';
}
// Slice B: findLyrics + renderCandidates (up to the next function).
function sliceB() {
  const s = html.indexOf('async function findLyrics');
  const e = html.indexOf('function renderLyrics');
  assert.ok(s >= 0 && e > s, 'finder slice markers present');
  return html.slice(s, e);
}
// Slice C: the real loadLyrics (import path -> PUT /lyrics/import).
function sliceLoad() {
  const s = html.indexOf('async function loadLyrics');
  const e = html.indexOf('// LRCLIB');
  assert.ok(s >= 0 && e > s, 'loadLyrics slice markers present');
  return html.slice(s, e);
}
// Slice D: the real handleCmd (remote importLyrics / shazamSelect resolution).
function sliceCmd() {
  const s = html.indexOf('function handleCmd');
  const e = html.indexOf('function applyRemoteState');
  assert.ok(s >= 0 && e > s, 'handleCmd slice markers present');
  return html.slice(s, e);
}

const META = { title: 'บอกกันได้ไหม (Love Language)', artist: 'Earth Patravee', track: 'บอกกันได้ไหม' };
const HIT = { url: 'https://www.shazam.com/song/6778062913/x', id: '6778062913', title: 'บอกกันได้ไหม (Love Language)', artist: 'Earth Patravee' };

function setup({ items = [], errors = [], meta = META, bridge = true, remotes = false, apiImpl = null } = {}) {
  const elements = {};
  const $ = id => elements[id] ??= {
    style: {}, hidden: false, value: '', innerHTML: '', textContent: '',
    querySelectorAll: () => [], prepend() {}, replaceChildren() {},
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    setAttribute(k, v) { this[k] = String(v); },
  };
  const calls = { postMessage: [], loadLyrics: [], api: [], remoteCmd: [], reportImport: [] };
  const handlers = {};
  if (bridge) handlers.shazamSearch = { postMessage: m => calls.postMessage.push(m) };

  const api = apiImpl ?? (async (url, opts) => {
    calls.api.push({ url, opts });
    return { items, errors, query: 'บอกกันได้ไหม Earth Patravee', duration: 250 };
  });
  const ctx = {
    $, api, webkit: bridge ? { messageHandlers: handlers } : undefined, player: { song: { id: 'v1', duration: 250 }, meta },
    lyrics: { finder: null, pending: null, loadedFor: null, idx: -1 },
    REMOTE: remotes, remoteCmd: (cmd, args) => calls.remoteCmd.push([cmd, args]), pushStateSoon() {}, esc: t => String(t),
    fmt: s => String(s), loadLyrics: (...a) => calls.loadLyrics.push(a),
    showFinder() {}, displayLyrics() {}, reportImport: (request, ok) => calls.reportImport.push({ request, ok }),
    openPaste() { calls.openPaste = (calls.openPaste || 0) + 1; },
    cancelShazamSelection() {},
    document: { createTextNode: t => ({ t }) },
    AbortController: globalThis.AbortController, URL, setTimeout, clearTimeout,
    lyrFindCtl: null, findTimer: null, console,
  };
  ctx.window = ctx; // window === global for __lamaiShazamReply registration
  // The real loadLyrics declaration shadows the ctx.loadLyrics spy; the import
  // spy is reportImport, the PUT itself is captured through calls.api.
  vm.runInNewContext(sliceA() + '\n' + sliceB() + '\n' + sliceLoad() + '\n' + sliceCmd(), ctx);
  return { ctx, $, calls, handlers };
}

// Resolve a pending bridge request the way the Swift app would.
function reply(ctx, reqId, payload) {
  ctx.window.__lamaiShazamReply(reqId, payload);
}

test('a primary playback hit needs no Shazam; manual search still offers all three', async () => {
  const items = [{id:1, track:'t',artist:'a',source:'LRCLIB'}, {id:'sz:9',track:'t',artist:'a',source:'Siamzone'}];
  const {ctx,calls,$} = setup({apiImpl:async url => url.endsWith('/lyrics') ?
    {found:true,plain:'fixture',source:'LRCLIB'} : {items,query:'default',hasMatch:true}});
  await ctx.loadLyrics();
  assert.equal(calls.postMessage.length,0);
  await ctx.findLyrics('',true);
  assert.equal(calls.postMessage.length,1);
  reply(ctx,calls.postMessage[0].reqId,{ok:true,results:[HIT]}); await tick();
  for(const label of ['LRCLIB','Siamzone','Shazam']) assert.ok($('lyrCands').innerHTML.includes(label));
  assert.equal(calls.postMessage.length,1); // no automatic import in the finder
  assert.ok(!html.includes('#lyricsFind[data-match'));
});

test('finder offers manual corrections even if the upload lacks artist credits', async () => {
  const {ctx,calls,$}=setup({meta:{title:'月の駅'},items:[]});
  await ctx.findLyrics('',true);
  const msg=calls.postMessage[0]; assert.equal(msg.query,'月の駅');
  reply(ctx,msg.reqId,{ok:true,results:[edition('71')]}); await tick();
  assert.match($('lyrCands').innerHTML,/data-shazam="71"/);
  assert.doesNotMatch($('lyrCands').innerHTML,/aria-current="true"/);
  assert.equal(calls.postMessage.length,1);
});

test('manual search uses edited keywords and can correct the original artist', async () => {
  const {ctx,calls,$}=setup({items:[{id:'sz:9',track:'t',artist:'a',source:'Siamzone'}],errors:['LRCLIB']});
  await ctx.findLyrics('月の駅 Lúa Branca');
  const msg=calls.postMessage[0]; assert.equal(msg?.query,'月の駅 Lúa Branca');
  reply(ctx,msg.reqId,{ok:true,results:[edition('71')]}); await tick();
  assert.match($('lyrCands').innerHTML,/data-shazam="71"/);
  assert.match($('lyrCands').innerHTML,/data-id="sz:9"/);
  assert.equal(calls.postMessage.length,1);
});

test('Heart is Home: unrelated suggestions stay selectable but do not suppress Shazam', async () => {
  const meta = {title:'กี่ฤดู (Heart Is Home) - Earth Patravee [Official MV]', track:'', artist:'', channel:'EarthPatravee'};
  const items = [{id:23557823, track:'กี่ฤดู (feat. ตูน BODYSLAM)', artist:'Taitosmith', source:'LRCLIB'},
                 {id:17423290, track:'Timehop', artist:'Earth Patravee', source:'LRCLIB'}];
  const {ctx,calls,$}=setup({meta,apiImpl:async()=>({items,hasMatch:false,query:'กี่ฤดู Earth Patravee'})});
  await ctx.findLyrics('',true);
  assert.equal(calls.postMessage.length,1);
  const msg=calls.postMessage[0];
  assert.equal(msg.query,'กี่ฤดู (Heart Is Home) Earth Patravee');
  const hit={title:'กี่ฤดู (Heart is Home)',artist:'Earth Patravee',url:'https://www.shazam.com/song/6778062919/%E0%B8%81%E0%B8%A4%E0%B8%94-heart-is-home?tab=lyrics'};
  reply(ctx,msg.reqId,{ok:true,results:[hit]});
  await new Promise(r=>setImmediate(r));
  const html=$('lyrCands').innerHTML;
  assert.match(html,/data-shazam="6778062919"/);
  assert.match(html,/data-id="23557823"/);
  assert.ok(html.indexOf('data-shazam') < html.indexOf('data-id='));
  assert.equal(importPuts(calls).length,0);
});

const pop = {title:'ปาฏิหาริย์ที่รอคอย - ป๊อป ปองกูล', artist:'',track:'',channel:'นอนฟังเพลง'};
const popHit = {id:'1792990686',title:'ปาฏิหาริย์ที่รอคอย',artist:'Pop Pongkool',url:'https://www.shazam.com/song/1792990686/%E0%B8%9B%E0%B8%B2%E0%B8%8F%E0%B8%AB%E0%B8%B2%E0%B8%A3%E0%B8%A2%E0%B8%97%E0%B8%A3%E0%B8%AD%E0%B8%84%E0%B8%AD%E0%B8%A2'};
const miss = async url => url.endsWith('/lyrics') ? {found:false,errors:[]} : {items:[],query:'default',hasMatch:false};

test('Thai upload: prefer an explicit artist alias over the uploader, never over a structured artist', () => {
  const {ctx}=setup();
  for (const name of ['ป๊อป ปองกูล','ป๊อบ ปองกูล','Pop Pongkool']) {
    const meta={...pop,title:`${popHit.title} - ${name}`};
    assert.equal(ctx.shazamQueryFor(meta,''),`${popHit.title} Pop Pongkool`);
    assert.equal(ctx.shazamValidResults([popHit,{...popHit,artist:'Wrong'}],meta).length,1);
    assert.equal(ctx.shazamValidResults([popHit],{...meta,artist:'Another Singer'}).length,0);
  }
});

const tick = () => new Promise(resolve => setImmediate(resolve));
const labelUpload = {title:'月の駅 — Lúa Branca [Official Audio]', channel:'South Records'};
const edition = id => ({id, title:'月の駅', artist:'Lúa Branca', url:`https://www.shazam.com/song/${id}/sample`});
function playback(meta = labelUpload) {
  const env = setup({meta});
  env.ctx.api = async (url, opts) => {
    env.calls.api.push({url,opts});
    if (url.includes('/lyrics?id=')) return {found:true,source:'LRCLIB',plain:'manual selection'};
    if (url.endsWith('/lyrics/import')) return {found:true,plain:'fixture',source:JSON.parse(opts.body).source};
    return miss(url);
  };
  // A failed assertion should not leave a real bridge timeout holding Node open.
  env.ctx.setTimeout = (...args) => setTimeout(...args).unref();
  return env;
}

for (const action of ['paste','provider','new query','typing','remote edit','retry hit','manual Shazam']) {
  test(`late playback lyrics cannot undo a same-song ${action}`, async () => {
    const {ctx,calls,$} = playback();
    await ctx.loadLyrics();
    reply(ctx,calls.postMessage[0].reqId,{ok:true,results:[edition('71')]});
    await tick();
    const auto = calls.postMessage[1];
    assert.equal(auto.cmd,'lyrics');
    if (action === 'paste') ctx.handleCmd('importLyrics',{song:'v1',request:'u',text:'manual fixture'});
    if (action === 'provider') await ctx.loadLyrics(null,'411');
    if (action === 'retry hit') ctx.clearShazamMatch();
    if (action === 'remote edit') {
      await ctx.findLyrics('',true);
      ctx.handleCmd('editLyricsQuery',{song:'v1'});
    }
    if (action === 'typing') {
      await ctx.findLyrics('',true);
      vm.runInContext(html.slice(html.indexOf('$("lyrQ").oninput'),html.indexOf('$("lyrForm").onsubmit')),ctx);
      $('lyrQ').value = 'changed';
      $('lyrQ').oninput({target:$('lyrQ')});
      clearTimeout(ctx.findTimer);
    }
    if (action === 'new query' || action === 'manual Shazam') {
      await ctx.findLyrics(action === 'new query' ? 'different search' : '72');
      if (calls.postMessage[2]) reply(ctx,calls.postMessage[2].reqId,{ok:true,results:[edition('72')]});
      await tick();
      if (action === 'manual Shazam') {
        ctx.shazamSelect(ctx.lyrics.finder,'72');
        assert.equal(calls.postMessage.at(-1).id,'72');
      }
    }
    await tick();
    reply(ctx,auto.reqId,{ok:true,...edition('71'),text:'obsolete'});
    await tick();
    const bodies = () => importPuts(calls).map(c=>JSON.parse(c.opts.body));
    assert.deepEqual(bodies().map(b=>b.source), action === 'paste' ? ['Manual'] : []);
    if (action === 'manual Shazam') {
      reply(ctx,calls.postMessage.at(-1).reqId,{ok:true,...edition('72'),text:'new choice'});
      await tick();
      assert.deepEqual(bodies().map(b=>b.text),['new choice']);
      assert.ok(!bodies()[0].automatic);
    }
  });
}

test('query change during playback discovery prevents even a late automatic lyrics request', async () => {
  const {ctx,calls} = playback();
  await ctx.loadLyrics();
  await ctx.findLyrics('changed');
  for (const m of calls.postMessage) reply(ctx,m.reqId,{ok:true,results:[edition('71')]});
  await tick();
  assert.equal(calls.postMessage.filter(m=>m.cmd==='lyrics').length,0);
  assert.equal(ctx.lyrics.finder.discovery.results[0].id,'71');
});

test('playback picks the best verified edition, then search can replace it with another', async () => {
  const {ctx,calls,$} = playback();
  await ctx.loadLyrics();
  reply(ctx,calls.postMessage[0].reqId,{ok:true,results:[edition('71'),edition('72'),edition('71')]});
  await tick();
  assert.equal(calls.postMessage[1]?.id,'71');
  reply(ctx,calls.postMessage[1].reqId,{ok:true,...edition('71'),text:'automatic fixture'});
  await tick();
  assert.equal(importPuts(calls).length,1);
  await ctx.findLyrics('',true);
  assert.equal(calls.postMessage[2].cmd,'search');
  reply(ctx,calls.postMessage[2].reqId,{ok:true,results:[edition('71'),edition('72')]}); await tick();
  assert.match($('lyrCands').innerHTML,/data-shazam="71"[\s\S]*data-shazam="72"/);
  assert.doesNotMatch($('lyrCands').innerHTML,/aria-current="true"/);
  ctx.handleCmd('shazamSelect',{song:'v1',id:'72'});
  assert.equal(calls.postMessage[3].id,'72');
  reply(ctx,calls.postMessage[3].reqId,{ok:true,...edition('72'),text:'synthetic choice'});
  await tick();
  assert.deepEqual(importPuts(calls).map(c=>JSON.parse(c.opts.body).text),['automatic fixture','synthetic choice']);
});

test('a provider outage cannot hide a better full-title match behind a shorter one', async () => {
  const {ctx,calls} = setup({apiImpl: async()=>({found:false,errors:['LRCLIB']})});
  await ctx.loadLyrics();
  assert.equal(calls.postMessage[0]?.cmd,'search');
  const short = {...HIT,title:META.track,id:'312',url:'https://www.shazam.com/song/312/short'};
  reply(ctx,calls.postMessage[0].reqId,{ok:true,results:[{...HIT,artist:'Wrong'},short,HIT]});await tick();
  assert.equal(calls.postMessage[1]?.id,HIT.id);
  reply(ctx,calls.postMessage[1].reqId,{ok:false});
});

test('script-launched browser uses Shazam metadata and imports only the matching local file', async () => {
  const {ctx,calls} = setup({bridge:false,meta:labelUpload});
  ctx.document.documentElement={hasAttribute:k=>k==='data-shazam-helper'};
  const requests=[];
  ctx.api=async (url,opts)=>{
    if(url.endsWith('/shazam')) {
      const body=JSON.parse(opts.body);requests.push(body);
      if(body.query) return {ok:true,results:[{...edition('1'),local:false},{...edition('2'),local:true}]};
      return {ok:true,id:body.id,text:'local fixture'};
    }
    if(url.endsWith('/import')){calls.api.push({url,opts});return {found:true,plain:'local fixture',source:'Local'};}
    return miss(url);
  };
  await ctx.loadLyrics();await tick();
  assert.deepEqual(requests,[{query:'月の駅 Lúa Branca'},{id:'2'}]);
  assert.equal(calls.postMessage.length,0);
  assert.deepEqual(importPuts(calls).map(c=>JSON.parse(c.opts.body)),[{text:'local fixture',automatic:true,source:'Local'}]);
});

test('local browser import mismatch: wrong reply id leaves the row untouched', async () => {
  const {ctx,calls} = setup({bridge:false,meta:labelUpload});
  ctx.document.documentElement={hasAttribute:k=>k==='data-shazam-helper'};
  const requests=[];
  ctx.api=async (url,opts)=>{
    if(url.endsWith('/shazam')) {
      const body=JSON.parse(opts.body);requests.push(body);
      if(body.query) return {ok:true,results:[{...edition('1'),local:false},{...edition('2'),local:true}]};
      return {ok:true,id:'9',text:'local fixture'};
    }
    if(url.endsWith('/import')){calls.api.push({url,opts});return {found:true,plain:'local fixture',source:'Local'};}
    return miss(url);
  };
  await ctx.loadLyrics();await tick();
  assert.deepEqual(requests,[{query:'月の駅 Lúa Branca'},{id:'2'}]);  // ID-only request reached once
  assert.equal(importPuts(calls).length,0);                          // wrong reply id rejected
});

test('browser search without a local file does not claim lyrics or auto-open a dialog', async () => {
  const {ctx,calls,$} = setup({bridge:false,meta:labelUpload});
  ctx.document.documentElement={hasAttribute:k=>k==='data-shazam-helper'};
  let pastes=0; ctx.openPaste=()=>pastes++;
  ctx.api=async (url,opts)=>{
    calls.api.push({url,opts});
    const body=opts ? JSON.parse(opts.body) : {};
    if(url.endsWith('/shazam')) return body.query ? {ok:true,results:[{...edition('1'),local:false}]} : {ok:false,error:'missing'};
    return miss(url);
  };
  await ctx.loadLyrics();await tick();assert.equal(ctx.lyrics.match?.selected,'1');
  assert.equal(pastes,0); assert.equal(importPuts(calls).length,0);
  await ctx.findLyrics('',true);await tick();assert.match($('lyrCands').innerHTML,/วางเนื้อเพลง/);
  ctx.shazamSelect(ctx.lyrics.finder,'1');
  await new Promise(r=>setTimeout(r,10));
  assert.equal(pastes,1);
});

test('an ID-only library pin filters verified suggestions without substituting another edition', async () => {
  for (const present of [true,false]) {
    const {ctx,calls} = playback({...labelUpload,shazam:{id:'72'}});
    await ctx.loadLyrics();
    assert.equal(calls.postMessage[0]?.cmd,'search');
    reply(ctx,calls.postMessage[0].reqId,{ok:true,results:present?[edition('71'),edition('72')]:[edition('71')]});
    await tick();
    assert.deepEqual(calls.postMessage.slice(1).map(m=>m.id),present?['72']:[]);
    if (present) reply(ctx,calls.postMessage[1].reqId,{ok:false});
  }
});

test('playback miss auto-selects only one distinct exact recording; finder reuses it; Whisper stays until the import lands', async () => {
  const meta={title:'กี่ฤดู (Heart Is Home) - Earth Patravee [Official MV]', track:'', artist:'', channel:'EarthPatravee'};
  const hit={title:'กี่ฤดู (Heart is Home)',artist:'Earth Patravee',id:'6778062919',url:'https://www.shazam.com/song/6778062919/%E0%B8%81%E0%B8%A4%E0%B8%94-heart-is-home?tab=lyrics'};
  const {ctx,calls,$}=setup({meta,apiImpl:miss});
  ctx.displayLyrics=()=>{ctx.lyrics.source='Whisper'};
  await ctx.loadLyrics();
  assert.equal(calls.postMessage[0]?.query,'กี่ฤดู (Heart Is Home) Earth Patravee');
  assert.equal(ctx.lyrics.pending,null);
  await ctx.findLyrics('',true);
  reply(ctx,calls.postMessage[0].reqId,{ok:true,results:[{...hit,artist:'Wrong'},hit,{...hit,url:hit.url+'#duplicate'}]});
  await new Promise(r=>setImmediate(r));
  // one search only — the finder reused the playback match
  assert.equal(calls.postMessage.filter(m=>m.cmd==="search").length,1);
  // the verified match auto-selected itself: a lyrics fetch bound to the first exact recording
  assert.equal(calls.postMessage[1].cmd,"lyrics");
  assert.equal(calls.postMessage[1].id,hit.id);
  assert.equal(ctx.lyrics.finder.discovery.selected,hit.id);
  assert.match($('lyrCands').innerHTML,/data-shazam="6778062919" aria-current="true"/);
  assert.equal(ctx.lyrics.source,'Whisper');
  reply(ctx,calls.postMessage[1].reqId,{ok:false,error:"denied"});   // settle the fetch
  await new Promise(r=>setImmediate(r));
  assert.equal(ctx.lyrics.source,'Whisper');
});

test('a verified library pin auto-imports without suggestions; a different explicit ID does not silently substitute it', async () => {
  const {ctx,calls,$}=setup({meta:{...pop,shazam:popHit},apiImpl:miss});
  await ctx.loadLyrics();
  // the pinned recording needs no search — it auto-selects for import
  assert.equal(calls.postMessage.filter(m=>m.cmd==="search").length,0);
  assert.equal(calls.postMessage[0].cmd,"lyrics");
  assert.equal(calls.postMessage[0].id,popHit.id);
  await ctx.findLyrics('',true);
  assert.equal(ctx.lyrics.finder.discovery.selected,popHit.id);
  assert.equal(ctx.lyrics.finder.discovery.results[0].url,popHit.url);
  reply(ctx,calls.postMessage[0].reqId,{ok:false,error:"denied"});   // settle the auto-fetch
  await new Promise(r=>setImmediate(r));
  assert.match($('lyrCands').innerHTML,/data-shazam="1792990686"/); // manual retry without reopening
  // a different explicit ID pins a search that must not substitute the pinned edition
  await ctx.findLyrics('https://www.shazam.com/song/1792755545/test');
  reply(ctx,calls.postMessage[1].reqId,{ok:true,results:[popHit]});
  await new Promise(r=>setImmediate(r));
  assert.equal(ctx.lyrics.finder.discovery.results.length,0);
});

test('closing the finder does not strand the auto-import of a cached recording', async () => {
  const {ctx,calls}=setup({meta:{...pop,shazam:popHit},apiImpl:miss});
  await ctx.loadLyrics(); await ctx.findLyrics('',true);
  const before = calls.postMessage.length;            // the auto-fetch is the only message so far
  ctx.shazamSelect(ctx.lyrics.finder,popHit.id);      // manual re-click while it loads: no-op
  assert.equal(calls.postMessage.length,before);
  ctx.lyrics.finder=null;
  reply(ctx,calls.postMessage[0].reqId,{ok:true,...popHit,text:'test'});
  await new Promise(r=>setImmediate(r));
  assert.equal(calls.reportImport.length,1);          // the playback auto-import completed on its own
  await ctx.findLyrics('',true);                       // manual search can replace the pin
  assert.equal(calls.postMessage.at(-1).cmd,'search');
  reply(ctx,calls.postMessage.at(-1).reqId,{ok:true,results:[popHit]}); await tick();
  assert.equal(ctx.lyrics.finder.discovery.loadingId,undefined);
  assert.equal(ctx.lyrics.finder.discovery.selected,popHit.id);
});

test('no automatic lookup on saved lyrics or missing bridge; a late result cannot tag another video', async () => {
  for(const r of [{found:true,plain:'saved'},{found:false,lrc:'saved'}]) {
    const {ctx,calls}=setup({apiImpl:async()=>r}); await ctx.loadLyrics(); assert.equal(calls.postMessage.length,0);
  }
  const web=setup({bridge:false,apiImpl:miss}); await web.ctx.loadLyrics(); assert.equal(web.calls.postMessage.length,0);
  const {ctx,calls,$}=setup({apiImpl:miss}); await ctx.loadLyrics();
  ctx.player.song={id:'other'};
  reply(ctx,calls.postMessage[0].reqId,{ok:true,results:[HIT]});
  await new Promise(r=>setImmediate(r));
  assert.ok(!$('lyricsFind')['data-match']);
});

test('empty items with provider errors fall back to Shazam exactly once', async () => {
  const { ctx, calls } = setup({ items: [], errors: ['LRCLIB', 'Siamzone'] });
  await ctx.findLyrics('');
  await new Promise(r => setTimeout(r, 5));
  assert.equal(calls.postMessage.length, 1);
  const msg = calls.postMessage[0];
  assert.equal(msg.cmd, 'search');
  assert.ok(typeof msg.reqId === 'number');
  // query preserves the Thai title + artist marks, bounded
  assert.ok(msg.query.includes('บอกกันได้ไหม'));
  assert.ok(msg.query.includes('Earth Patravee'));
  assert.ok(msg.query.length <= 120);
  ctx.window.__lamaiShazamReply(msg.reqId, { ok: true, results: [] }); // settle so no timer lingers
});

test('validates and selects by match, not rank: wrong-artist row is rejected', async () => {
  const { ctx, calls } = setup({ items: [] });
  await ctx.findLyrics('');
  await new Promise(r => setTimeout(r, 5));
  const reqId = calls.postMessage[0].reqId;
  reply(ctx, reqId, { ok: true, results: [
    { url: 'https://www.shazam.com/song/111/x', id: '111', title: 'บอกกันได้ไหม (Love Language)', artist: 'Raffy-Nancy' }, // wrong artist, ranked first
    HIT,
    { url: 'http://www.shazam.com/song/6778062913/x', id: '6778062913', title: HIT.title, artist: HIT.artist }, // non-https
    { url: 'https://example.com/song/1/x', id: '1', title: HIT.title, artist: HIT.artist }, // wrong host
  ] });
  await new Promise(r => setTimeout(r, 5));
  const d = ctx.lyrics.finder.discovery;
  assert.equal(d.status, 'done');
  assert.equal(d.results.map(r => r.id).join(','), '6778062913');
});

test('keeps every matching edition for user choice (ambiguous releases)', async () => {
  const { ctx, calls } = setup({ items: [], meta: { title: 'ปาฏิหาริย์ที่รอคอย', artist: 'Pop Pongkool', track: 'ปาฏิหาริย์ที่รอคอย' } });
  await ctx.findLyrics('');
  await new Promise(r => setTimeout(r, 5));
  const reqId = calls.postMessage[0].reqId;
  reply(ctx, reqId, { ok: true, results: [
    { url: 'https://www.shazam.com/song/1792755545/x', id: '1792755545', title: 'ปาฏิหาริย์ที่รอคอย', artist: 'Pop Pongkool' },
    { url: 'https://www.shazam.com/song/1792790097/x', id: '1792790097', title: 'ปาฏิหาริย์ที่รอคอย', artist: 'Pop Pongkool' },
    { url: 'https://www.shazam.com/song/1793495807/x', id: '1793495807', title: 'ปาฏิหาริย์ที่รอคอย', artist: 'Pop Pongkool' },
  ] });
  await new Promise(r => setTimeout(r, 5));
  assert.equal(ctx.lyrics.finder.discovery.results.map(r => r.id).join(','), '1792755545,1792790097,1793495807');
});

test('missing bridge (non-Mac client) falls back to nothing and stays usable', async () => {
  const { ctx, calls } = setup({ items: [], bridge: false });
  await ctx.findLyrics('');
  await new Promise(r => setTimeout(r, 5));
  assert.equal(calls.postMessage.length, 0);
  // finder still rendered the not-found state without throwing
  assert.ok(ctx.$('lyrCands').innerHTML.includes('ไม่พบเนื้อเพลง') || ctx.lyrics.finder.result);
});

test('a denied/unavailable bridge reply leaves the finder usable, not crashed', async () => {
  const { ctx, calls } = setup({ items: [] });
  await ctx.findLyrics('');
  await new Promise(r => setTimeout(r, 5));
  reply(ctx, calls.postMessage[0].reqId, { ok: false, error: 'denied' });
  await new Promise(r => setTimeout(r, 5));
  assert.equal(ctx.lyrics.finder.discovery.status, 'error');
  assert.ok(ctx.lyrics.finder.result); // lyric search result still intact
});

test('stale reply after a song change is discarded', async () => {
  const { ctx, calls } = setup({ items: [] });
  await ctx.findLyrics('');
  await new Promise(r => setTimeout(r, 5));
  const reqId = calls.postMessage[0].reqId;
  ctx.player.song = { id: 'other', duration: 1 }; // song changed while waiting
  ctx.lyrics.finder = { q: '' }; // a new finder replaced the old one
  reply(ctx, reqId, { ok: true, results: [HIT] });
  await new Promise(r => setTimeout(r, 5));
  // the replaced finder must not have been mutated by the stale reply
  assert.equal(ctx.lyrics.finder.discovery, undefined);
});

test('no song / remote client never triggers a Shazam search', async () => {
  const a = setup({ items: [] });
  a.ctx.player.song = null;
  await a.ctx.findLyrics('');
  assert.equal(a.calls.postMessage.length, 0);

  const b = setup({ items: [] });
  b.ctx.REMOTE = true;
  await b.ctx.findLyrics('');
  assert.equal(b.calls.postMessage.length, 0);
});

test('cancelling an in-flight search (finder replaced) prevents a late fallback write', async () => {
  const { ctx, calls } = setup({ items: [] });
  const p = ctx.findLyrics('');
  // user types a new query immediately -> new finder + abort of the first
  ctx.lyrics.finder = { q: 'new' };
  await p;
  await new Promise(r => setTimeout(r, 5));
  // the first finder was replaced before its result landed; no discovery on the new one yet
  assert.equal(ctx.lyrics.finder.discovery, undefined);
});

// --- selection-through-import: the selected verified row fetches its public
// lyrics through the same native bridge and flows through the REAL loadLyrics
// into PUT /lyrics/import (captured at the api boundary) ---

async function shazamReady() {
  const { ctx, calls } = setup({ items: [] });
  await ctx.findLyrics('');
  await new Promise(r => setTimeout(r, 5));
  reply(ctx, calls.postMessage[0].reqId, { ok: true, results: [HIT] });
  await new Promise(r => setTimeout(r, 5));
  return { ctx, calls };
}

const importPuts = calls => calls.api.filter(c => c.url.includes('/lyrics/import'));

test('selecting a verified row posts one lyrics fetch bound to that row', async () => {
  const { ctx, calls } = await shazamReady();
  const finder = ctx.lyrics.finder;
  ctx.shazamSelect(finder, HIT.id);
  await new Promise(r => setTimeout(r, 5));
  // the current finder is preserved (mutated in place), not replaced
  assert.equal(ctx.lyrics.finder, finder);
  assert.equal(calls.postMessage.length, 2);
  const msg = calls.postMessage[1];
  assert.equal(msg.cmd, 'lyrics');
  assert.equal(msg.url, HIT.url);
  assert.equal(msg.id, HIT.id);
  assert.ok(typeof msg.reqId === 'number');
  assert.equal(finder.discovery.loadingId, HIT.id);
  reply(ctx, msg.reqId, { ...HIT, ok: true, text: 'test one\ntest two' });
  await new Promise(r => setTimeout(r, 5));
});

test('selection-through-import PUTs the fetched text with source Shazam (never Manual)', async () => {
  const { ctx, calls } = await shazamReady();
  const finder = ctx.lyrics.finder;
  ctx.shazamSelect(ctx.lyrics.finder, HIT.id);
  await new Promise(r => setTimeout(r, 5));
  assert.equal(ctx.lyrics.finder, finder); // same finder reference preserved through selection
  reply(ctx, calls.postMessage[1].reqId, { ...HIT, ok: true, text: 'test one\ntest two' });
  await new Promise(r => setTimeout(r, 15));
  const puts = importPuts(calls);
  assert.equal(puts.length, 1);
  assert.equal(puts[0].url, '/api/songs/v1/lyrics/import');
  assert.equal(puts[0].opts.method, 'PUT');
  const body = JSON.parse(puts[0].opts.body);
  assert.equal(body.source, 'Shazam');
  assert.equal(body.text, 'test one\ntest two');
  // the import completed through the existing path; the finder closed on success
  assert.equal(calls.reportImport.length, 1);
  assert.equal(calls.reportImport[0].ok, true);
  assert.equal(ctx.lyrics.finder, null);
});

test('playback auto-import lands as Shazam through the normal import path', async () => {
  const meta={title:'กี่ฤดู (Heart Is Home) - Earth Patravee [Official MV]', track:'', artist:'', channel:'EarthPatravee'};
  const hit={title:'กี่ฤดู (Heart is Home)',artist:'Earth Patravee',id:'6778062919',url:'https://www.shazam.com/song/6778062919/x?tab=lyrics'};
  const apis=[];
  const {ctx,calls}=setup({meta,apiImpl:async(url,opts)=>{apis.push({url,opts});
    return url.endsWith('/lyrics')?{found:false,errors:[]}:{items:[],query:'default',hasMatch:false};}});
  await ctx.loadLyrics();                                         // clean miss → playback discovery
  reply(ctx,calls.postMessage[0].reqId,{ok:true,results:[hit]});  // verified match → auto-select
  await new Promise(r=>setTimeout(r,5));
  assert.equal(calls.postMessage[1].cmd,"lyrics");                // auto-selected + fetched the row's words
  assert.equal(calls.postMessage[1].id,hit.id);
  reply(ctx,calls.postMessage[1].reqId,{ok:true,...hit,text:"บรรทัดหนึ่ง\nบรรทัดสอง"});
  await new Promise(r=>setTimeout(r,15));
  const puts=apis.filter(c=>c.url.includes('/lyrics/import'));
  assert.equal(puts.length,1);
  const body=JSON.parse(puts[0].opts.body);
  assert.equal(body.source,"Shazam");                             // provider identity, never Manual
  assert.equal(body.automatic,true);                               // server must refuse to overwrite saved words
  assert.equal(body.text,"บรรทัดหนึ่ง\nบรรทัดสอง");
});

test('failed/empty selection leaves the finder and lyrics untouched', async () => {
  const { ctx, calls } = await shazamReady();
  const before = ctx.lyrics.finder.discovery.results.map(r => r.id).join(',');
  ctx.shazamSelect(ctx.lyrics.finder, HIT.id);
  await new Promise(r => setTimeout(r, 5));
  reply(ctx, calls.postMessage[1].reqId, { ok: false, error: 'denied' });
  await new Promise(r => setTimeout(r, 15));
  const d = ctx.lyrics.finder.discovery;
  assert.equal(d.loadingId, undefined);
  assert.equal(d.results.map(r => r.id).join(','), before);
  assert.equal(importPuts(calls).length, 0);
  assert.equal(calls.reportImport.length, 0);
});

test('stale selection (song change / finder replacement) is discarded', async () => {
  const { ctx, calls } = await shazamReady();
  ctx.shazamSelect(ctx.lyrics.finder, HIT.id);
  await new Promise(r => setTimeout(r, 5));
  const reqId = calls.postMessage[1].reqId;
  ctx.player.song = { id: 'other', duration: 1 };
  ctx.lyrics.finder = { q: 'new' };
  reply(ctx, reqId, { ...HIT, ok: true, text: 'test' });
  await new Promise(r => setTimeout(r, 15));
  assert.equal(importPuts(calls).length, 0);
});

test('remote paste import stays Manual: no source key ever travels with a remote paste', async () => {
  const { ctx, calls } = setup({ items: [], remotes: true });
  ctx.loadLyrics(null, null, { text: 'เงาจันทร์', request: 'r1' });
  assert.equal(calls.remoteCmd.length, 1);
  const [cmd, args] = calls.remoteCmd[0];
  assert.equal(cmd, 'importLyrics');
  assert.deepEqual(Object.keys(args).sort(), ['request', 'song', 'text']); // no source claimed
});

test('remote Shazam click sends only the selection id; the Mac resolves the row natively', async () => {
  const { ctx, calls } = setup({ items: [], remotes: true });
  const finder = { q: '', discovery: { status: 'done', results: [HIT] } };
  ctx.lyrics.finder = finder;
  ctx.shazamSelect(finder, HIT.id);
  assert.equal(calls.remoteCmd.length, 1);
  const [cmd, args] = calls.remoteCmd[0];
  assert.equal(cmd, 'shazamSelect');
  assert.deepEqual({ ...args }, { song: 'v1', id: HIT.id }); // only the selection id travels
  assert.equal(calls.postMessage.length, 0);           // no native work on the remote

  // main screen: handleCmd resolves the verified row in its own current finder
  const main = await shazamReady();
  main.ctx.handleCmd('shazamSelect', { song: 'v1', id: HIT.id });
  await new Promise(r => setTimeout(r, 5));
  assert.equal(main.calls.postMessage.length, 2);
  const msg = main.calls.postMessage[1];
  assert.equal(msg.cmd, 'lyrics');
  assert.equal(msg.url, HIT.url);
  assert.equal(msg.id, HIT.id);
  reply(main.ctx, msg.reqId, {ok:false});
});

test('a remote paste cannot claim to come from Shazam', async () => {
  const a = setup({ items: [] });
  a.ctx.handleCmd('importLyrics', { song: 'v1', request: 'r1', text: 'เงา', source: 'Shazam' });
  await new Promise(r => setTimeout(r, 15));
  assert.equal(JSON.parse(importPuts(a.calls)[0].opts.body).source, 'Manual');

  const b = setup({ items: [] });
  b.ctx.handleCmd('importLyrics', { song: 'v1', request: 'r2', text: 'เงา', source: 'Bogus' });
  await new Promise(r => setTimeout(r, 15));
  assert.equal(JSON.parse(importPuts(b.calls)[0].opts.body).source, 'Manual');

  const c = setup({ items: [] });
  c.ctx.handleCmd('importLyrics', { song: 'v1', request: 'r3', text: 'เงา' });
  await new Promise(r => setTimeout(r, 15));
  assert.equal(JSON.parse(importPuts(c.calls)[0].opts.body).source, 'Manual'); // default
});

test('real upload metadata: exact title and artist, Thai marks and localized URLs', () => {
  const {ctx} = setup();
  const meta = {title: `${HIT.title} - Earth Patravee [Official Visualizer]`, track:'', artist:'', channel:'EarthPatravee'};
  const localized = {...HIT, url:'https://www.shazam.com/en-gb/song/6778062913/test?tab=lyrics'};
  const invalid = [{title:'บอก'}, {artist:''}, {artist:'Earth Patravee Tribute'}, {artist:'Wrong Artist'},
    {title:HIT.title+' Remix'}, {id:'6783768916'}, {url:'https://www.shazam.com/song/6778062913/../other'}];
  for (const delta of invalid) assert.equal(ctx.shazamValidResults([{...HIT,...delta}],meta).length,0,JSON.stringify(delta));
  assert.equal(ctx.shazamValidResults([localized], meta)[0].url, localized.url);
  assert.equal(ctx.shazamQueryFor(meta,''), HIT.title+' Earth Patravee');
});

test('explicit Shazam URLs pin the ID, including when absent from search results', async () => {
  const {ctx,calls}=setup();
  await ctx.findLyrics('https://www.shazam.com/en-gb/song/1792990686/test?tab=lyrics');
  reply(ctx,calls.postMessage[0].reqId,{ok:true,results:[HIT]});
  await new Promise(r=>setImmediate(r));
  assert.equal(ctx.lyrics.finder.discovery.results.length,0);
});

test('timeout and late lyric replies leave the existing choice intact', async () => {
  const {ctx,calls}=await shazamReady();
  let expire;
  ctx.setTimeout = cb => { expire = cb; return 1; };
  ctx.shazamSelect(ctx.lyrics.finder,HIT.id);
  expire();
  reply(ctx,calls.postMessage[1].reqId,{ok:true,...HIT,text:'test'});
  await new Promise(r=>setImmediate(r));
  assert.equal(importPuts(calls).length,0);
  assert.equal(ctx.lyrics.finder.discovery.loadingId,undefined);
});

test('mismatched or missing page identity cannot be imported, even with text', async () => {
  for (const change of [{id:'6783768916'}, {artist:'Wrong Artist'}, {title:'Other'}, {title:''}, {text:'  '}]) {
    const {ctx,calls} = await shazamReady();
    ctx.shazamSelect(ctx.lyrics.finder,HIT.id);
    reply(ctx,calls.postMessage[1].reqId,{ok:true,...HIT,text:'test',...change});
    await new Promise(r=>setImmediate(r));
    assert.equal(importPuts(calls).length,0);
  }
});