// The tray icon that shows the GPU's power draw: the watts on top and a small W under them, white on a rounded
// square coloured by the GPU's state. Windows can't show text beside a tray icon, so the figure is drawn into it.
//
// Electron has no way to draw text without a page, so the digits are a stroke font: each glyph is a few polylines
// in a 4 x 7 box (W: 5 x 7), drawn as anti-aliased lines at whatever size the icon needs (16 px at 100% scaling,
// 24 at 150%, 32 at 200%). The result is a PNG, encoded here (zlib comes with Node), for nativeImage.
// No Electron in this file, so it can be tested with plain Node.

import { deflateSync } from 'node:zlib';

const GLYPHS = {
  0: [[[1, 0], [3, 0], [4, 1], [4, 6], [3, 7], [1, 7], [0, 6], [0, 1], [1, 0]]],
  1: [[[0.8, 1.6], [2.5, 0], [2.5, 7]]],
  2: [[[0, 1.2], [1, 0], [3, 0], [4, 1], [4, 2.6], [0, 7], [4, 7]]],
  3: [[[0, 0], [4, 0], [1.8, 3], [3, 3], [4, 4], [4, 6], [3, 7], [1, 7], [0, 6]]],
  4: [[[3, 7], [3, 0], [0, 5], [4, 5]]],
  5: [[[4, 0], [0.3, 0], [0, 3.2], [3, 3], [4, 4], [4, 6], [3, 7], [0, 7]]],
  6: [[[3.6, 0], [2, 0], [0, 2.6], [0, 6], [1, 7], [3, 7], [4, 6], [4, 4.2], [3, 3.2], [1, 3.2], [0, 4.2]]],
  7: [[[0, 0], [4, 0], [1.4, 7]]],
  8: [[[1, 0], [3, 0], [4, 1], [4, 2.4], [3, 3.4], [1, 3.4], [0, 2.4], [0, 1], [1, 0]],
      [[1, 3.4], [3, 3.4], [4, 4.4], [4, 6], [3, 7], [1, 7], [0, 6], [0, 4.4], [1, 3.4]]],
  9: [[[0.4, 7], [2, 7], [4, 4.4], [4, 1], [3, 0], [1, 0], [0, 1], [0, 2.8], [1, 3.8], [3, 3.8], [4, 2.8]]],
  W: [[[0, 0], [1.25, 7], [2.5, 2.2], [3.75, 7], [5, 0]]],
  '-': [[[0.5, 3.5], [3.5, 3.5]]],
};
const WIDTH = { W: 5 };
const GAP = 1.1;          // between glyphs, in glyph units, and at least a pixel more than a stroke

export const COLORS = { ok: [106, 79, 208], warning: [184, 111, 0], critical: [211, 58, 58] };

/** The text the icon shows for a power draw in watts: '39', '420', '1.2k' is never needed (cards stay under 1000). */
export function wattsText(watts) {
  if (watts == null || !Number.isFinite(watts) || watts < 0) return '-';
  return String(Math.min(999, Math.round(watts)));
}

const units = (text) => [...text].reduce((w, ch) => w + (WIDTH[ch] ?? 4), 0);

/** Line segments of `text` scaled by `scale` px per unit and `gap` px apart, top-left corner at (x, y). */
function segments(text, x, y, scale, gap) {
  const out = [];
  for (const ch of text) {
    for (const line of GLYPHS[ch] ?? []) {
      for (let i = 1; i < line.length; i++) {
        out.push([x + line[i - 1][0] * scale, y + line[i - 1][1] * scale, x + line[i][0] * scale, y + line[i][1] * scale]);
      }
    }
    x += (WIDTH[ch] ?? 4) * scale + gap;
  }
  return out;
}

function distance(px, py, [x1, y1, x2, y2]) {
  const dx = x2 - x1, dy = y2 - y1;
  const len = dx * dx + dy * dy;
  const t = len ? Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / len)) : 0;
  return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
}

/** Where the watts and the W go in a `size` px icon: {top: {text, x, y, scale, gap, stroke}, unit: {…}}. The
 * watts take the width left after the padding (larger when they have fewer digits, up to the room above the W). */
export function layout(text, size) {
  const pad = size * 0.08;
  const stroke = size / 16;                                  // 1 px at 16, 1.5 at 24, 2 at 32
  const unitStroke = Math.max(1, size / 24);
  const unitScale = (size * 0.27) / 7;                       // the W: about a quarter of the icon high
  const unitH = 7 * unitScale;
  const roomH = size - 2 * pad - unitH - size * 0.08 - stroke - unitStroke;
  const roomW = size - 2 * pad - stroke;
  const n = Math.max(0, text.length - 1);
  let gap = stroke + 1;
  let scale = Math.min((roomW - n * gap) / units(text), roomH / 7);
  if (GAP * scale > gap) {
    gap = GAP * scale;
    scale = Math.min(roomW / (units(text) + n * GAP), roomH / 7);
    gap = Math.max(stroke + 1, GAP * scale);
  }
  const w = units(text) * scale + n * gap, h = 7 * scale;
  const top = { text, scale, gap, stroke, x: (size - w) / 2, y: pad + stroke / 2 + (roomH - h) / 2 };
  const unit = { text: 'W', scale: unitScale, gap: 0, stroke: unitStroke, x: (size - 5 * unitScale) / 2,
    y: size - pad - unitH - unitStroke / 2 };
  return { top, unit };
}

/** Lines of a whole number of pixels wide snapped to the pixel grid (an odd width to pixel centres, an even one
 * to pixel edges), so small icons stay sharp instead of smearing over two pixels. */
function snap(segs, stroke) {
  if (Math.abs(stroke - Math.round(stroke)) > 0.01) return segs;
  const off = Math.round(stroke) % 2 ? 0.5 : 0;
  return segs.map((s) => s.map((v) => Math.round(v - off) + off));
}

/** RGBA pixels of the icon: `size` x `size`, watts text drawn white on a rounded square of `color`. */
export function pixels(text, size, color = COLORS.ok) {
  const { top, unit } = layout(text, size);
  // the digits snap to the pixel grid; the small W keeps its shape smoothed instead (snapped, it turns into a V)
  const parts = [
    { segs: snap(segments(top.text, top.x, top.y, top.scale, top.gap), top.stroke), half: top.stroke / 2 },
    { segs: segments(unit.text, unit.x, unit.y, unit.scale, 0), half: unit.stroke / 2 },
  ];
  const radius = size * 0.22;
  const out = new Uint8ClampedArray(size * size * 4);
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const cx = x + 0.5, cy = y + 0.5;
      // the rounded square, anti-aliased at its corners
      const qx = Math.max(radius - cx, cx - (size - radius), 0);
      const qy = Math.max(radius - cy, cy - (size - radius), 0);
      const bg = Math.max(0, Math.min(1, radius - Math.hypot(qx, qy) + 0.5));
      let ink = 0;
      for (const { segs, half } of parts) {
        for (const s of segs) ink = Math.max(ink, Math.max(0, Math.min(1, half - distance(cx, cy, s) + 0.5)));
      }
      const i = (y * size + x) * 4;
      out[i] = color[0] + (255 - color[0]) * ink;
      out[i + 1] = color[1] + (255 - color[1]) * ink;
      out[i + 2] = color[2] + (255 - color[2]) * ink;
      out[i + 3] = 255 * bg;
    }
  }
  return out;
}

// ---------------------------------------------------------------- PNG

const CRC = new Uint32Array(256).map((_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

function crc32(buf) {
  let c = 0xffffffff;
  for (const b of buf) c = CRC[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function chunk(type, data) {
  const head = Buffer.alloc(8);
  head.writeUInt32BE(data.length, 0);
  head.write(type, 4, 'ascii');
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(Buffer.concat([head.subarray(4), data])), 0);
  return Buffer.concat([head, data, crc]);
}

/** A PNG file of RGBA pixels, `width` x `height`. */
export function png(rgba, width, height = width) {
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8;   // bits per channel
  ihdr[9] = 6;   // RGBA
  const row = width * 4;
  const raw = Buffer.alloc(height * (row + 1));
  for (let y = 0; y < height; y++) {
    raw[y * (row + 1)] = 0;   // no filter
    Buffer.from(rgba.buffer, rgba.byteOffset + y * row, row).copy(raw, y * (row + 1) + 1);
  }
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', ihdr),
    chunk('IDAT', deflateSync(raw)), chunk('IEND', Buffer.alloc(0))]);
}

/** The tray icon as a PNG: the watts of `gpu` ({power_w, level}) at `size` px. */
export function wattsIcon(gpu, size) {
  return png(pixels(wattsText(gpu?.power_w), size, COLORS[gpu?.level] ?? COLORS.ok), size);
}
