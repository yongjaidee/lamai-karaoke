import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {test} from 'node:test';
import vm from 'node:vm';

const page = await readFile(new URL('../static/index.html', import.meta.url), 'utf8');
function section(start, end) {
  const a = page.indexOf(start), b = page.indexOf(end, a);
  assert.ok(a >= 0 && b > a);
  return page.slice(a, b);
}
const script = [section('function renderStatus()', '/* -'), section('function esc(t)', 'let pollTimer'),
  section('function draftRows(', 'function setLrc('),
  section('function renderLyrics()', 'function updateOffsetLabel()')].join('\n');
function setup(remote = false) {
  const elements = {};
  const $ = id => elements[id] ??= {classList:{toggle() {}}, querySelector: () => ({})};
  const ctx = {$, player:{song:{id:'song'}, playing:true}, lastStatus:{stage:'done', ready:[]},
    lyrics:{lines:[]}, notice:{}, model:{}, document:{querySelector: () => null}, REMOTE:remote,
    hub:{state:{}}, updateOffsetLabel(){}, renderDraftStatus(){}};
  vm.runInNewContext(script, ctx);
  return ctx;
}

test('status follows the displayed words, not the timing engine or search candidates', () => {
  const c = setup();
  c.lyrics.finder = {discovery:{status:'done',results:[{id:'123'}]}};
  c.renderStatus();
  assert.equal(c.$('status').innerHTML, '');
  for (const source of ['LRCLIB', 'Siamzone', 'Manual', 'Shazam', 'Whisper']) {
    Object.assign(c.lyrics, {source, lines:[{text:'test'}], sync:{starts:[1]}});
    c.renderLyrics();
    assert.ok(c.$('status').innerHTML.includes(source), source);
    if (source !== 'Whisper') assert.doesNotMatch(c.$('status').innerHTML, /Whisper/);
  }
  c.lyrics.lines = [];
  c.renderLyrics();
  assert.equal(c.$('status').innerHTML, '');
});

test('remote shows plain lyrics source; warnings take priority and untrusted markup is escaped', () => {
  const c = setup(true);
  Object.assign(c.lyrics, {source:'Siamzone', draft:{text:'test'}});
  c.player.waiting = true;
  c.renderLyrics();
  assert.match(c.$('status').innerHTML, /warn/);
  assert.match(c.$('status').innerHTML, /Siamzone/);
  c.notice.text = 'connection lost';
  c.renderStatus();
  assert.match(c.$('status').innerHTML, /connection lost/);
  c.notice.text = '';
  c.lyrics.source = '<b>bad</b>';
  c.renderStatus();
  assert.doesNotMatch(c.$('status').innerHTML, /<b>/);
  c.lastStatus = null;
  c.renderStatus();
  assert.equal(c.$('status').innerHTML, '');
});
