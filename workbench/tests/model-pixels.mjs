// Orbit and material changes render on demand. Compare only the model after the
// frame has reached the compositor, excluding the dithered gradient and hover UI.
export async function modelPixels(canvas) {
  await canvas.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
  return canvas.screenshot({
    animations: "disabled",
    style: ".hw-viewer-card { border-radius: 0; } .hwv-stage { background: rgb(20, 24, 30); } .hwv-tools, .hwv-axis { visibility: hidden; }",
  });
}
