// node --test tests/captions.mjs
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {test} from 'node:test';
import vm from 'node:vm';

const html = await readFile(new URL('../static/index.html', import.meta.url), 'utf8');
const script = html.slice(html.indexOf('const video = {'), html.indexOf('$("screen").onclick'));

function setup() {
  const elements = {};
  const $ = id => elements[id] ??= {style: {}, setAttribute(k,v) { this[k] = String(v); }};
  const yt = {
    tracks: [], track: {}, mute() {}, cueVideoById() {}, stopVideo() {},
    getOption(_, key) { return key === 'tracklist' ? this.tracks : this.track; },
    setOption(_, key, value) { if (key === 'track') this.track = value; },
    unloadModule() { this.track = {}; },
  };
  const YT = {PlayerState: {PLAYING: 1, CUED: 5}, Player: function(_, opt) { yt.events = opt.events; return yt; }};
  const video = vm.runInNewContext(script + '\nvideo', {
    $, YT, window: {YT}, player: {}, REMOTE: false, clearTimeout, setArt() {}, pushStateSoon() {},
    api: async () => ({state: 'missing'}),
  });
  video.load('first');
  yt.events.onReady();
  return {video, yt, $};
}

test('late captions start off, respect the button across resume and reset for the next song', () => {
  const {video, yt, $} = setup();
  yt.track = {languageCode: 'th'};
  yt.tracks = [yt.track];
  yt.events.onApiChange?.();
  assert.equal(yt.track.languageCode, undefined);
  $('ccBtn').onclick();
  assert.equal(yt.track.languageCode, 'th');
  yt.events.onStateChange({data: 1});
  assert.equal(yt.track.languageCode, 'th');
  $('bigCcBtn').onclick();
  assert.equal(yt.track.languageCode, undefined);
  $('ccBtn').onclick();
  video.load('second');
  yt.events.onStateChange({data: 5});
  assert.equal(yt.track.languageCode, undefined);
  assert.equal($('ccBtn')['aria-pressed'], 'false');
});

test('no tracks disables CC; a local subtitle track starts off without changing metadata', () => {
  const {video, yt, $} = setup();
  yt.events.onStateChange({data: 1});
  assert.equal($('ccBtn').disabled, true);
  const el = $('lv');
  const meta = {kind: 'metadata', mode: 'hidden'};
  el.textTracks = [meta];
  video.useLocal('first');
  el.onloadedmetadata();
  assert.equal($('bigCcBtn').disabled, true);
  const sub = {kind: 'subtitles', mode: 'showing'};
  el.textTracks.push(sub);
  el.textTracks.onaddtrack();
  assert.equal(sub.mode, 'disabled');
  assert.equal($('ccBtn').disabled, false);
  $('ccBtn').onclick();
  assert.equal(sub.mode, 'showing');
  $('ccBtn').onclick();
  assert.equal(sub.mode, 'disabled');
  assert.equal(meta.mode, 'hidden');
});
