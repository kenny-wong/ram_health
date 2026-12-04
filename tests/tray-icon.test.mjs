// The tray icon that shows the GPU's watts (electron/tray-icon.js). Run: node --test tests/
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { inflateSync } from 'node:zlib';
import { COLORS, layout, pixels, png, wattsIcon, wattsText } from '../electron/tray-icon.js';

test('watts as the icon writes them', () => {
  assert.deepEqual([29.4, 29.6, 0, 420, 1200].map(wattsText), ['29', '30', '0', '420', '999']);
  assert.deepEqual([null, undefined, NaN, -1].map(wattsText), ['-', '-', '-', '-']);
});

test('the widest figure fits in every icon size, with a gap wider than a stroke between digits', () => {
  for (const size of [16, 24, 32]) {
    const { top, unit } = layout('888', size);
    const width = 12 * top.scale + 2 * top.gap;
    assert.ok(top.x >= 0 && top.x + width <= size, `width at ${size}`);
    assert.ok(top.gap >= top.stroke + 1, `gap at ${size}`);
    assert.ok(top.y + 7 * top.scale < unit.y, `the W is under the digits at ${size}`);
    assert.ok(unit.y + 7 * unit.scale <= size, `the W is inside at ${size}`);
  }
});

test('fewer digits are drawn larger', () => {
  assert.ok(layout('29', 24).top.scale > layout('420', 24).top.scale);
});

test('rounded corners are transparent, the middle is coloured, and the digits are white', () => {
  const size = 24, px = pixels('8', size, COLORS.warning);
  assert.equal(px[3], 0);                                      // top-left corner
  const mid = (Math.floor(size / 2) * size + 2) * 4;            // left edge, middle row: background
  assert.deepEqual([...px.slice(mid, mid + 4)], [...COLORS.warning, 255]);
  const white = [];
  for (let i = 0; i < px.length; i += 4) if (px[i] > 230 && px[i + 1] > 230 && px[i + 2] > 230) white.push(i);
  assert.ok(white.length > 20, `${white.length} near-white pixels`);
});

test('a PNG of the right size whose pixels read back', () => {
  const file = wattsIcon({ power_w: 39, level: 'ok' }, 24);
  assert.deepEqual([...file.subarray(0, 8)], [137, 80, 78, 71, 13, 10, 26, 10]);
  assert.equal(file.subarray(12, 16).toString('ascii'), 'IHDR');
  assert.deepEqual([file.readUInt32BE(16), file.readUInt32BE(20)], [24, 24]);
  const idat = file.indexOf('IDAT');
  const raw = inflateSync(file.subarray(idat + 4, idat + 4 + file.readUInt32BE(idat - 4)));
  assert.equal(raw.length, 24 * (24 * 4 + 1));
  const rgba = pixels('39', 24, COLORS.ok);
  assert.deepEqual([...raw.subarray(1 + 12 * 4, 1 + 13 * 4)], [...rgba.subarray(12 * 4, 13 * 4)]);
});

test('a non-square PNG', () => {
  const file = png(new Uint8ClampedArray(3 * 2 * 4), 3, 2);
  assert.deepEqual([file.readUInt32BE(16), file.readUInt32BE(20)], [3, 2]);
});

test('the colour follows the GPU state, unknown states are purple', () => {
  const icon = (level) => wattsIcon({ power_w: 1, level }, 16);
  assert.notDeepEqual(icon('critical'), icon('ok'));
  assert.deepEqual(icon('nonsense'), icon('ok'));
});
