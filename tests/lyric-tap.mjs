// Exercise the same draft → click → preview → final path as the player, without audio.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {test} from 'node:test';
import vm from 'node:vm';

const html = await readFile(new URL('../static/index.html', import.meta.url), 'utf8');
function section(start, end) {
  const a = html.indexOf(start), b = html.indexOf(end, a);
  assert.ok(a >= 0 && b > a);
  return html.slice(a, b);
}
const script = [section('function esc(t)', 'let pollTimer'),
  section('const lyrics = {', 'function googleLyricsQuery'),
  section('function renderLyrics()', '$("lyricsFind").onclick'),
  section('function applyView(', 'function playerState('),
  section('function handleCmd(', 'function applyRemoteState('), 'this.lyrics = lyrics;'].join('\n');
const plain = '[Verse]\r\nOne\n\n Two \nThree\nFour';
function player(remote = false) {
  const elements = {}, writes = [], commands = [];
  const $ = id => elements[id] ??= {classList:{toggle(){}}, querySelector:()=>({}),
    addEventListener(event, fn){this[event] = fn}, append(){}};
  const ctx = {$, player:{song:{id:'song',duration:24}, heard:()=>11.15}, REMOTE:remote,
    renderStatus(){}, pushStateSoon(){}, store:{get:(_, d)=>d}, performance, lastNudge:0,
    remoteCmd:(...args)=>commands.push(args), ResizeObserver:class {observe(){}},
    document:{createElement:()=>({})}, clearTimeout(){}, setTimeout(){},
    api:async (url, opts)=>{
      if (opts) writes.push([url,JSON.parse(opts.body)]);
      return ctx.response || {state:'waiting'};
    }};
  vm.runInNewContext(script, ctx);
  ctx.loadActivity = () => {};
  const loadSync = ctx.loadSync;
  ctx.loadSync = () => {};
  const body = $('lyricsBody');
  function click(i) {
    assert.match(body.innerHTML, new RegExp(`data-i="${i}"`));
    body.click({target:{closest:()=>({dataset:{i:String(i)}})}});
  }
  return {ctx, body, click, writes, commands, loadSync};
}

test('every untimed provider allows immediate line sync before the first Whisper response', () => {
  for (const source of ['Manual','LRCLIB','Siamzone','Shazam','Local']) {
    const {ctx,body,click,writes} = player();
    ctx.displayLyrics(ctx.player.song, {source,plain});
    assert.equal(body.innerHTML.match(/data-i=/g)?.length, 4, source);
    click(1);
    assert.equal(ctx.lyrics.lines[1].text, 'Two');
    assert.equal(ctx.lineTime(1), 11);
    assert.ok(ctx.lineTime(2) > 11);
    assert.equal(ctx.lyrics.source, source);
    assert.equal(ctx.lyrics.lrc, ''); // estimates must never be mistaken for provider LRC
    ctx.player.heard = () => 93.15;
    ctx.player.song.duration = 120;
    click(2);
    assert.equal(ctx.lineTime(2), 93);
    assert.equal(writes.length, 0);
  }
});

const preview = {state:'running',progress:0.3,preview:{source:'Manual',lrc:'[00:03]One\n[00:07]Two',
  aligned:{starts:[3,7]},tail:['Three','Four']}};
const final = {source:'Manual',plain,lrc:'[00:03]One\n[00:07]Two\n[00:10]Three\n[00:18]Four',aligned:{starts:[3,7,10,18]}};

test('a tap during a preview expires at the next matching Whisper revision', async () => {
  const {ctx,click,writes} = player();
  const first = {starts:[3,7], ends:[4,9], wordTiming:[[],[[7,9,0,3]]]};
  ctx.response = {...preview, preview:{...preview.preview, aligned:first}};
  ctx.displayLyrics(ctx.player.song, {source:'Manual',plain});
  await new Promise(r=>setImmediate(r));
  click(1);
  assert.equal(ctx.lineTime(1),11);
  assert.equal(ctx.wordWipe(),true);
  assert.equal(ctx.whisperPosition(ctx.lyrics.sync.wordTiming[1],12-ctx.lyrics.offset,3),1.5);
  assert.match(ctx.$('offsetLabel').textContent,/Whisper/);
  ctx.nudgeOffset(0.5);
  ctx.response = {...preview, preview:{source:'Manual',lrc:'[00:03]One\n[00:08]Two\n[00:10]Three',
    aligned:{starts:[3,8,10],ends:[4,9,17],wordTiming:[[],[],[[10,17,0,5]]]},tail:['Four']}};
  await ctx.pollDraft(ctx.player.song,ctx.lyrics.draft);
  assert.equal(ctx.lyrics.offset,0);
  assert.equal(ctx.lineTime(1),8);
  assert.equal(ctx.lineTime(2),10);
  assert.equal(ctx.whisperPosition(ctx.lyrics.sync.wordTiming[2],13.5-ctx.lyrics.offset,5),2.5);
  assert.equal(writes.length,0);
  ctx.response = {state:'done',lyrics:final};
  await ctx.pollDraft(ctx.player.song,ctx.lyrics.draft);
  assert.equal(ctx.lineTime(1),7);
  assert.equal(ctx.lineTime(2),10);
  assert.equal(ctx.lyrics.offset,0);
  assert.equal(writes.length,0);
});

test('a tap beyond Whisper coverage stays temporary and expires on final word timing', async () => {
  const {ctx,click,writes} = player();
  ctx.response = preview;
  ctx.displayLyrics(ctx.player.song, {source:'Manual',plain});
  await new Promise(r=>setImmediate(r));
  assert.equal(ctx.lyrics.lines.length, 2);
  click(2);
  ctx.nudgeOffset(0.5);
  await ctx.pollDraft(ctx.player.song,ctx.lyrics.draft);
  assert.equal(ctx.lineTime(2),11.5);
  assert.equal(ctx.lyrics.sync,null);
  assert.equal(writes.length,0);
  ctx.response = {state:'done',lyrics:final};
  await ctx.pollDraft(ctx.player.song,ctx.lyrics.draft);
  assert.equal(ctx.lineTime(2),10);
  assert.equal(ctx.lineTime(3),18);
  assert.equal(ctx.lyrics.sync,final.aligned);
  assert.equal(ctx.lyrics.offset,0);
  assert.equal(writes.length,0);
});

test('a tap before the first result picks up matching words and drops a rejected preview', async () => {
  const {ctx,click,writes} = player();
  ctx.displayLyrics(ctx.player.song, {source:'Manual',plain});
  click(1);
  const draft = ctx.lyrics.draft;
  ctx.response = {...preview,preview:{...preview.preview,lrc:'[00:03]Other\n[00:07]Words'}};
  await ctx.pollDraft(ctx.player.song,draft);
  assert.equal(ctx.lyrics.sync,null);
  ctx.response = preview;
  await ctx.pollDraft(ctx.player.song,draft);
  assert.equal(ctx.lineTime(0),3);
  assert.equal(ctx.lineTime(1),7);
  assert.equal(ctx.lyrics.offset,0);
  ctx.lyrics.idx = 2;
  assert.equal(ctx.wordWipe(),false); // still estimated
  ctx.response = {state:'unaligned'};
  await ctx.pollDraft(ctx.player.song,draft);
  assert.equal(ctx.lyrics.sync,null);
  assert.equal(ctx.lyrics.offset,0);
  assert.equal(ctx.lyrics.source,'Manual');
  assert.equal(writes.length,0);
});

test('even a tap far from the vocal cannot block a valid final result', async () => {
  const {ctx,click,writes} = player();
  ctx.displayLyrics(ctx.player.song,{source:'Manual',plain});
  ctx.player.heard = () => 93.15;
  click(1);
  assert.equal(ctx.lineTime(1),93);
  ctx.response = {state:'done',lyrics:final};
  await ctx.pollDraft(ctx.player.song,ctx.lyrics.draft);
  assert.equal(ctx.lineTime(1),7);
  assert.equal(ctx.lyrics.draft,null);
  assert.equal(writes.length,0);
});

test('failed or unrelated transcription cannot replace tapped words; a new choice can', async () => {
  const {ctx,click,writes} = player();
  ctx.displayLyrics(ctx.player.song, {source:'Siamzone',plain});
  click(1);
  const draft = ctx.lyrics.draft;
  for (const response of [{state:'unaligned'}, {state:'done',lyrics:{source:'Whisper',lrc:'[00:04]Different'}}]) {
    ctx.response = response;
    await ctx.pollDraft(ctx.player.song,draft);
    assert.equal(ctx.lyrics.source,'Siamzone');
    assert.equal(ctx.lineTime(1),11);
  }
  ctx.displayLyrics(ctx.player.song,final);
  await ctx.pollDraft(ctx.player.song,draft);
  assert.equal(ctx.lineTime(1),7);
  click(1);
  assert.equal(ctx.lineTime(1),11);
  assert.equal(writes.length,0);
});

test('a tap on provider LRC while Whisper runs is never saved and expires on coverage', async () => {
  const {ctx,click,writes,loadSync} = player();
  ctx.displayLyrics(ctx.player.song,{source:'LRCLIB',lrc:final.lrc});
  ctx.response = {state:'running',progress:0.1};
  await loadSync('song');
  click(2);
  assert.equal(ctx.lineTime(2),11);
  ctx.saveOffset(); // simulate the delayed save before Whisper catches up
  assert.equal(writes.length,0);
  ctx.response = {state:'running',preview:{aligned:{starts:[3,7,10,18],lines:2}}};
  await loadSync('song');
  assert.equal(ctx.lineTime(2),11);
  ctx.response.preview.aligned.lines=3;
  await loadSync('song');
  assert.equal(ctx.lyrics.offset,0);
  assert.equal(ctx.lineTime(2),10);
  click(2);
  ctx.response = {state:'done',starts:[3,7,10,18]};
  await loadSync('song');
  assert.equal(ctx.lineTime(2),10);
  assert.equal(writes.length,0);
  ctx.nudgeOffset(0.5);
  ctx.saveOffset();
  assert.equal(writes[0][1].offset,0.5); // deliberate controls after sync still work
});

test('a remote tap reaches only the current song and the new timing is shared back', () => {
  const main = player(), remote = player(true);
  main.ctx.displayLyrics(main.ctx.player.song, {source:'Manual',plain});
  Object.assign(remote.ctx,{search:null,activeTab:null,libView:null,libraryVersion:0,findTimer:null,finishPaste(){}});
  const share = () => remote.ctx.applyView({search:null,activeTab:null,libView:null,libraryVersion:0,
    ...JSON.parse(JSON.stringify(main.ctx.lyrics))});
  share();
  remote.click(2);
  const [cmd, args] = remote.commands[0];
  main.ctx.handleCmd(cmd,{...args,song:'old'});
  main.ctx.handleCmd(cmd,{...args,line:100});
  assert.equal(main.ctx.lyrics.lines.length,0);
  main.ctx.handleCmd(cmd,args);
  assert.equal(main.ctx.lineTime(2),11);
  share();
  assert.equal(remote.ctx.lineTime(2),11);
  main.ctx.player.heard = () => 16.15;
  remote.click(2);
  main.ctx.handleCmd(...remote.commands[1]);
  share();
  assert.equal(remote.ctx.lineTime(2),16);
});
