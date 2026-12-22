// Run with node --test tests/pitch.mjs. No audio hardware or dependencies needed.
import assert from "node:assert/strict";
import { test } from "node:test";
import { readFile } from "node:fs/promises";

const source = await readFile(new URL("../static/pitch-worklet.js", import.meta.url));
const { PitchDSP } = await import("data:text/javascript;base64," + source.toString("base64"));
const sampleRate = 44100;

for (const size of [128, 2048]) {
  test(`live key changes at block size ${size}`, () => {
    const dsp = new PitchDSP(1);
    let phase = 0;
    for (const [key, rate] of [[0, 1], [1, 1], [4, 1], [-3, 1], [0, 1.2], [0, 1]]) {
      dsp.setRatio(2 ** (key / 12) / rate);
      const crossings = [];
      let last = 0;
      for (let base = 0; base < sampleRate; base += size) {
        const input = Float32Array.from({length: size}, () => Math.sin(phase += 2 * Math.PI * 440 * rate / sampleRate));
        const output = [new Float32Array(size), new Float32Array(size)];
        dsp.process([input, input], output);
        assert.deepEqual(output[0], output[1]);
        for (let i = 0; i < size; i++) {
          if (base + i > sampleRate / 4 && last < 0 && output[0][i] >= 0) crossings.push(base + i);
          last = output[0][i];
        }
      }
      const hz = sampleRate * (crossings.length - 1) / (crossings.at(-1) - crossings[0]);
      assert.ok(Math.abs(hz - 440 * 2 ** (key / 12)) < 1, `key ${key}, rate ${rate}, got ${hz} Hz`);
    }
  });
}
