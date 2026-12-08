"use strict";

function drawChart(canvas, items, mode, labels) {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  const styles = getComputedStyle(canvas);
  const color = (name) => styles.getPropertyValue(name).trim();
  const left = 8, right = width - (width < 450 ? 66 : 86);
  const top = 13, bottom = height - 26;
  const values = items.flatMap((item) => mode === "candles" ? [item[2], item[3]] : [item[item.length - 1]]);
  const max = items.length ? Math.max(...values) : 0;
  const min = items.length ? Math.min(...values) : 0;
  const margin = Math.max((max - min) * .065, Math.max(Math.abs(max), 1) / 10000);
  const y = (value) => top + (max + margin - value) * (bottom - top) / (max - min + 2 * margin);
  const step = (right - left) / Math.max(1, items.length);
  const x = (idx) => left + step * (idx + .5);

  ctx.font = "11px system-ui, sans-serif";
  ctx.textBaseline = "middle";
  ctx.fillStyle = color("--muted");
  if (!items.length) {
    ctx.textAlign = "center";
    ctx.fillText(labels.empty, width / 2, height / 2);
    return;
  }
  ctx.strokeStyle = color("--line");
  for (let i = 0; i <= 4; i++) {
    const row = top + i * (bottom - top) / 4;
    ctx.beginPath(); ctx.moveTo(left, row); ctx.lineTo(right, row); ctx.stroke();
    ctx.fillText(labels.price(max + margin - i * (max - min + 2 * margin) / 4), right + 7, row);
  }
  const numberOfDates = Math.min(items.length, width < 480 ? 2 : 4);
  ctx.textAlign = "center";
  for (let i = 0; i < numberOfDates; i++) {
    const index = Math.round(i * (items.length - 1) / Math.max(1, numberOfDates - 1));
    const label = labels.date(items[index][0]);
    const offset = ctx.measureText(label).width / 2 + 4;
    ctx.fillText(label, Math.max(offset, Math.min(right - offset, x(index))), height - 12);
  }

  if (mode === "candles") {
    const barWidth = Math.min(12, Math.max(1, step * .7));
    items.forEach(([, open, high, low, close], index) => {
      const shade = color(close >= open ? "--good" : "--bad");
      ctx.strokeStyle = shade;
      ctx.fillStyle = shade;
      ctx.beginPath(); ctx.moveTo(x(index), y(high)); ctx.lineTo(x(index), y(low)); ctx.stroke();
      ctx.fillRect(x(index) - barWidth / 2, Math.min(y(open), y(close)), barWidth, Math.max(1, Math.abs(y(open) - y(close))));
    });
    return;
  }
  ctx.strokeStyle = color("--accent");
  ctx.lineWidth = 2;
  ctx.beginPath();
  items.forEach((item, index) => {
    const value = y(item[item.length - 1]);
    if (index === 0) ctx.moveTo(items.length === 1 ? left : x(index), value);
    else ctx.lineTo(x(index), value);
    if (items.length === 1) ctx.lineTo(right, value);
  });
  ctx.stroke();
}
