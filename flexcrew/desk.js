// Shrinkarr's press. A block (the file) sits under a press that stamps on it; the block gets flatter as the
// conversion gets on, a gear turns, and a little screen on the front shows the percentage. A brick drops in the tray
// for every conversion done today.
const BEFORE = ['measure', 'analyze', 'cc'];  // steps before the encode: the block is still whole

export function desk({ color, group, mat, rbox, box, cyl, ball, plane, canvasTexture }) {
  const font = '-apple-system, Helvetica, sans-serif';
  const X = 0.86, Z = -0.06, TOP = 0.965, BLOCK = 0.2, PRESS_Z = Z - 0.04;
  const g = group(0, 0, 0);
  // the base, with a band in the worker's colour, on little rubber feet
  for (const [dx, dz] of [[-0.17, -0.13], [0.17, -0.13], [-0.17, 0.13], [0.17, 0.13]]) cyl(0.025, 0.025, 0.015, '#22242c', X + dx, 0.812, Z + dz, g, 10);
  rbox(0.44, 0.15, 0.34, 0.03, '#3a3f52', X, 0.895, Z, g);
  box(0.445, 0.025, 0.345, color, X, 0.848, Z, g);
  // two columns and the beam on top
  for (const sx of [-1, 1]) rbox(0.05, 0.32, 0.05, 0.015, '#9aa0ad', X + sx * 0.17, TOP + 0.16, PRESS_Z, g);
  rbox(0.44, 0.07, 0.12, 0.02, '#3a3f52', X, TOP + 0.355, PRESS_Z, g);
  box(0.445, 0.015, 0.125, color, X, TOP + 0.355, PRESS_Z, g);
  const lampMat = mat('#2f3a33', { emissive: '#4cd07d', emissiveIntensity: 0, roughness: 0.3 });
  ball(0.025, lampMat, X + 0.15, TOP + 0.405, PRESS_Z, g);
  // the file being shrunk: a block with a film strip on its front
  const strip = canvasTexture(128, 96, (c, w, h) => {
    c.fillStyle = '#8f7cf0'; c.fillRect(0, 0, w, h);
    c.fillStyle = '#2a2a30'; c.fillRect(0, 18, w, 60);
    c.fillStyle = '#ffffff'; for (let i = 0; i < 8; i++) { c.fillRect(6 + i * 16, 22, 8, 8); c.fillRect(6 + i * 16, 66, 8, 8); }
    c.fillStyle = '#b8a8ff'; for (let i = 0; i < 3; i++) c.fillRect(10 + i * 40, 34, 30, 28);
  });
  const block = group(X, TOP, PRESS_Z, g);
  rbox(0.22, BLOCK, 0.16, 0.02, mat('#ffffff', { map: strip, roughness: 0.6 }), 0, BLOCK / 2, 0, block);
  // the press: a piston from the beam and a plate on the block
  const piston = cyl(0.022, 0.022, 1, '#cfd3da', X, 0, PRESS_Z, g, 12);
  const plate = rbox(0.28, 0.04, 0.2, 0.012, '#cfd3da', X, 0, PRESS_Z, g);
  // a gear on the side
  const gear = group(X + 0.225, 0.905, Z + 0.06, g);
  const gearMat = mat('#f2c94c', { metalness: 0.4, roughness: 0.4 });
  cyl(0.055, 0.055, 0.02, gearMat, 0, 0, 0, gear, 20).rotation.z = Math.PI / 2;
  for (let i = 0; i < 8; i++) {
    const tooth = box(0.02, 0.03, 0.022, gearMat, 0, 0, 0, gear);
    const a = i / 8 * Math.PI * 2;
    tooth.position.set(0, Math.cos(a) * 0.065, Math.sin(a) * 0.065);
    tooth.rotation.x = -a;
  }
  // what came out: a tray in front with a brick for every conversion done today, six at most. One layer only,
  // so they stay below the screen and never hide the percentage.
  rbox(0.3, 0.02, 0.15, 0.01, '#2a2a30', X - 0.03, 0.815, Z + 0.255, g);
  const BRICK_Y = 0.843;
  const bricks = [[-0.09, 0.22, 0.2], [0, 0.225, -0.25], [0.09, 0.215, 0.1], [-0.085, 0.29, -0.15], [0.005, 0.285, 0.35], [0.09, 0.29, -0.05]]
    .map(([dx, dz, ry]) => { const b = rbox(0.07, 0.035, 0.05, 0.01, '#8f7cf0', X - 0.03 + dx, BRICK_Y, Z + dz, g); b.rotation.y = ry; b.visible = false; return b; });
  let bricksShown = null, dropping = null;  // the brick that just came out falls into the tray
  // a little screen on the front: the percentage and a bar
  const screen = canvasTexture(192, 64, (c, w, h, pct = null) => {
    c.fillStyle = '#10131c'; c.fillRect(0, 0, w, h);
    if (pct == null) { c.fillStyle = '#4cd07d'; c.font = `700 26px ${font}`; c.textAlign = 'center'; c.textBaseline = 'middle'; c.fillText('READY', w / 2, h / 2); return; }
    c.fillStyle = '#ffffff'; c.font = `800 36px ${font}`; c.textAlign = 'center'; c.textBaseline = 'middle'; c.fillText(`${pct}%`, w / 2, 24);
    c.fillStyle = '#2c3140'; c.fillRect(10, 47, w - 20, 11);
    c.fillStyle = color; c.fillRect(10, 47, (w - 20) * pct / 100, 11);
  });
  const screenMat = mat('#ffffff', { map: screen, emissive: '#ffffff', emissiveMap: screen, emissiveIntensity: 0.7, roughness: 0.4 });
  plane(0.27, 0.09, screenMat, X - 0.03, 0.918, Z + 0.172, 0, 0, g);
  let shown, squash = 1;
  return {
    group: g,
    update(m, t, dt) {
      m = m || {};
      const working = !!m.stage;
      // how flat the block is: whole before the encode, as far as the encode got during it, flattest after it
      const done = !working ? 0 : BEFORE.includes(m.stage) ? 0 : m.stage.startsWith('encode') ? (m.pct || 0) / 100 : 1;
      const want = 1 - 0.6 * done;
      squash += (want - squash) * Math.min(1, dt * 3);
      const h = BLOCK * squash;
      block.scale.y = squash;
      // the stamp: down on the block and up again, about once a second while it works
      const lift = working ? (1 - Math.abs(Math.sin(t * 3.2))) * 0.05 : 0.08;
      const plateY = TOP + h + 0.02 + lift;
      plate.position.y = plateY;
      const pTop = TOP + 0.32, pLen = Math.max(0.01, pTop - plateY);
      piston.scale.y = pLen;
      piston.position.y = plateY + pLen / 2;
      if (working) gear.rotation.x -= dt * 2.4;
      lampMat.emissiveIntensity = working ? 0.9 + 0.6 * Math.sin(t * 6) : 0;
      const pct = working ? (m.stage.startsWith('encode') ? m.pct || 0 : BEFORE.includes(m.stage) ? 0 : 100) : null;
      if (pct !== shown) { shown = pct; screen.redraw(pct); }
      const n = Math.min(bricks.length, m.today || 0);
      if (n !== bricksShown) {
        if (bricksShown != null && n > bricksShown) dropping = { b: bricks[n - 1], v: 0, y: BRICK_Y + 0.18 };
        bricks.forEach((b, i) => { b.visible = i < n; b.position.y = BRICK_Y; });
        bricksShown = n;
      }
      if (dropping) {
        dropping.v += dt * 2.2;
        dropping.y = Math.max(BRICK_Y, dropping.y - dropping.v * dt * 4);
        dropping.b.position.y = dropping.y;
        if (dropping.y === BRICK_Y) dropping = null;
      }
    },
  };
}
