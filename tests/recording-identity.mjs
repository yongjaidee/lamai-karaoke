// Provider metadata only. No remote requests, lyrics, library access or playback.
import {readFile} from 'node:fs/promises';
import assert from 'node:assert/strict';
import {test} from 'node:test';
import vm from 'node:vm';

const html = await readFile(new URL('../static/index.html', import.meta.url), 'utf8');
const ctx = {URL, window:{}};
vm.runInNewContext(html.slice(html.indexOf('// === shazam-discovery-start ==='),
                             html.indexOf('// === shazam-discovery-end ===')), ctx);
const row = (title, artist) => ({title, artist, url:'https://www.shazam.com/song/584002/example'});
const matches = (meta, ...rows) => ctx.shazamValidResults(rows, meta).length;

for (const [upload, title, artist] of [
  ['ลานฝน - เมฆ แก้ว「Official MV」', 'ลานฝน', 'เมฆ แก้ว'],
  ['Neon Finch : Window Nine [Official Audio]', 'Window Nine', 'Neon Finch'],
  ['透明な窓 – 東雲 【OFFICIAL MV】', '透明な窓', '東雲'],
  ['Faro Azul - Cancio\u0301n (Luz) - Official Visualizer', 'Canción (Luz)', 'Faro Azul'],
  ['มุมฟ้า (Rain)- Paper Kites Lab [Official Video]', 'มุมฟ้า (Rain)', 'Paper Kites Lab'],
  ['바람 — 작은 별 (Official Music Video)', '작은 별', '바람'],
]) {
  test(`exact credits on a label channel: ${upload}`, () => {
    const meta = {title:upload, channel:'Example Records', track:'', artist:''};
    const before = JSON.stringify(meta);
    assert.equal(matches(meta, row(title, artist)), 1);
    assert.equal(matches(meta, row(title, 'Example Records'), row(title, artist+' Tribute'),
      row(title+' Remix', artist), row(title, ''), row(title, title)), 0);
    assert.equal(matches({...meta, artist:'Different Singer'}, row(title, artist)), 0);
    const q = ctx.shazamQueryFor(meta, '');
    assert.ok(!q.includes(meta.channel) && ctx.shazamNorm(q).includes(ctx.shazamNorm(artist)) &&
              ctx.shazamNorm(q).includes(ctx.shazamNorm(title)));
    assert.equal(JSON.stringify(meta), before);
  });
}

test('structured track wins over unrelated upload text; version and incomplete credits fail closed', () => {
  const song = row('Niebla', 'Arco');
  const meta = {track:song.title, artist:song.artist, title:'Otra pista - Arco'};
  assert.equal(matches(meta, row('Otra pista', 'Arco')),0);
  assert.equal(matches(meta,song),1);
  assert.equal(matches({...meta, title:'Niebla (2025 Remix) - Arco'},song),0);
  assert.equal(matches({...meta, title:'Niebla (Live) - Arco',track:'Niebla (Acoustic)'},row('Niebla (Acoustic)','Arco')),0);
  assert.equal(matches({...meta, title:'Niebla (Live) - Arco',track:'Niebla (Live)'},row('Niebla (Live)','Arco')),1);
  assert.equal(matches({title:'Otra pista - Arco',track:'Niebla',channel:'Arco'},song),0);
  assert.equal(matches({title:'Niebla - Arco',artist:'Other'},row('Niebla - Arco','Other')),0);
  for (const missing of [null, {}, {title:'Niebla'}, {artist:'Arco'}, {title:'  ',artist:'Arco'}])
    assert.equal(matches(missing,song),0);
});

test('structured credits, version labels, accents and incomplete data remain distinct', () => {
  const meta = {title:'Neon Finch - Window Nine', artist:'Neon Finch', track:'Window Nine'};
  assert.equal(matches(meta, row(meta.track, meta.artist)), 1);
  assert.equal(matches(meta, row(meta.artist, meta.track)), 0);
  assert.equal(matches({title:'Window Nine (Live) - Neon Finch',channel:'Label'},row(meta.track, meta.artist)),0);
  assert.equal(matches({title:'ฝ้า - ผู้ร้อง',channel:'Label'},row('ฝา','ผู้ร้อง')),0);
  assert.equal(matches({title:'Window Nine'},row(meta.track,meta.artist)),0);
  assert.equal(matches({title:'Window Nine - Neon Finch - Live',channel:'Label'}, row(meta.track,meta.artist)),0);
  assert.equal(matches({title:'Window Nine - Neon Finch',channel:'Neon Finch'},row(meta.artist,meta.track)),0);
  assert.equal(matches({title:'Window Nine (Live) - Neon Finch',channel:'Label', track:'Window Nine', artist:'Neon Finch'},row('Window Nine',meta.artist)),0);
  assert.equal(matches({title:'Blue Moon - Live',channel:'Label'},row('Blue Moon','Live')),0);
  assert.equal(matches({title:'One - Two',artist:'Third'},row('One','Two')),0);
});
