import assert from "node:assert/strict";

// Drive the real pointer sequence. A synthetic click cannot distinguish a drag from a backdrop click.
export async function dialogRelease(page, open, dialog, field) {
  await open.click();
  await field.fill("Keep this name");
  const {x, y, height} = await field.boundingBox();
  const inside = [x + 12, y + height / 2], outside = [6, 6];
  async function drag(start, end) {
    await page.mouse.move(...start);
    await page.mouse.down();
    await page.mouse.move(...end, {steps: 4});
    await page.mouse.up();
  }
  for (const [start, end] of [[inside, inside], [inside, outside], [outside, inside]]) {
    await drag(start, end);
    assert.ok(await dialog.isVisible());
    assert.equal(await field.inputValue(), "Keep this name");
  }
  await drag(outside, outside);
  await dialog.waitFor({state:"hidden"});
  await open.click();
  await page.keyboard.press("Escape");
  await dialog.waitFor({state:"hidden"});
}
