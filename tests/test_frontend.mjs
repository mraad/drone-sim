// Run with: node --test tests/test_frontend.mjs
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const html = readFileSync(new URL('../static/index.html', import.meta.url), 'utf8');
const executorSource = html.slice(html.indexOf('class CommandExecutor'), html.indexOf('const executor ='));

function setup() {
  const context = vm.createContext({});
  vm.runInContext(`
    let time = 0;
    const now = () => time;
    class Vector3 {
      constructor(x, y, z) { Object.assign(this, {x, y, z}); }
      clone() { return new Vector3(this.x, this.y, this.z); }
    }
    const THREE = { Vector3, MathUtils: { clamp: (x, lo, hi) => Math.max(lo, Math.min(x, hi)) } };
    const CONFIG = { MAX_SPEED: 10, GOTO_APPROACH: 1, ARRIVE_H: 2, ARRIVE_V: 1, STALL_S: 10 };
    const state = { pos: new Vector3(0, 0, 0) };
    const flightBound = () => ({x: 1000, z: 1000});
    const acks = [];
    const sendAck = (...args) => acks.push(args);
    const resetDrone = () => {};
    let captureFrame = () => ({image: 'abc', width: 320});
    const placeObject = async (p) => { if (p.model === 'bad') throw new Error('no model'); return {object: {id: p.id, x: p.x}}; };
    const removeObject = () => ({removed: 2});
    const approachControl = (x, z, y) => ({
      dist: Math.hypot(x - state.pos.x, z - state.pos.z), dAlt: y - state.pos.y, speed: 0
    });
    ${executorSource}
    const executor = new CommandExecutor();
  `, context);
  return (code) => vm.runInContext(code, context);
}

test('goto counts vertical progress and still detects a real stall', () => {
  const run = setup();
  run('const maneuver = executor.buildGoto({x: 0, z: 0, alt: 100});');
  for (let t = 0; t <= 20; t++) {
    assert.equal(run(`time = ${t}; state.pos.y = ${t * 2}; maneuver.update().done`), undefined);
  }
  assert.equal(run('time = 31; maneuver.update().done'), 'failed');
});

test('path counts progress away from its destination and resets at each waypoint', () => {
  const run = setup();
  run('const maneuver = executor.buildPath({waypoints: [{x: 100, z: 0}, {x: 0, z: 0}]});');
  for (let t = 0; t <= 40; t++) {
    const x = t <= 20 ? t * 5 : 200 - t * 5;
    assert.equal(run(`time = ${t}; state.pos.x = ${x}; maneuver.update().done`), t === 40 ? 'completed' : undefined);
  }
});

test('stationary path still fails its stall guard', () => {
  const run = setup();
  run('const maneuver = executor.buildPath({waypoints: [{x: 100, z: 0}, {x: 0, z: 0}]}); maneuver.update();');
  assert.equal(run('time = 11; maneuver.update().done'), 'failed');
});

test('capture and object commands leave the active maneuver flying', () => {
  const run = setup();
  run(`executor.start({id: 'fly', action: 'goto', params: {x: 100, z: 0}});
       executor.start({id: 'cap', action: 'capture', params: {}});
       executor.start({id: 'rm', action: 'remove_object', params: {}});`);
  assert.equal(run('executor.active.id'), 'fly');
  assert.deepEqual(JSON.parse(run('JSON.stringify(acks)')), [
    ['fly', 'accepted'],
    ['cap', 'accepted'], ['cap', 'completed', '', {image: 'abc', width: 320}],
    ['rm', 'accepted'], ['rm', 'completed', '', {removed: 2}],
  ]);
});

test('a flight command still supersedes the active maneuver', () => {
  const run = setup();
  run(`executor.start({id: 'a', action: 'goto', params: {x: 100, z: 0}});
       executor.start({id: 'b', action: 'stop', params: {}});`);
  assert.equal(run('executor.active'), null);
  assert.deepEqual(JSON.parse(run('JSON.stringify(acks)')), [
    ['a', 'accepted'], ['a', 'aborted', 'superseded by new command'],
    ['b', 'accepted'], ['b', 'completed', '', null],
  ]);
});

test('place_object acks after its model loads, or fails with the load error', async () => {
  const run = setup();
  run(`executor.start({id: 'ok', action: 'place_object', params: {id: 'car', x: 5, z: 6}});
       executor.start({id: 'no', action: 'place_object', params: {id: 'car', model: 'bad', x: 5, z: 6}});
       executor.start({id: 'out', action: 'place_object', params: {id: 'car', x: 5000, z: 0}});`);
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(JSON.parse(run('JSON.stringify(acks)')), [
    ['ok', 'accepted'], ['no', 'accepted'],
    ['out', 'accepted'], ['out', 'failed', 'object outside world bounds'],
    ['ok', 'completed', '', {object: {id: 'car', x: 5}}],
    ['no', 'failed', 'no model'],
  ]);
});

// Slices section 15's object code (placeToken … captureCam) with three.js stubbed,
// to check that a slow glTF load cannot commit after a newer command for its id.
function objectsSetup() {
  const objects = html.slice(html.indexOf('const placed = new Map()'), html.indexOf('const captureCam'));
  const context = vm.createContext({ setTimeout });
  vm.runInContext(`
    const disposed = [];
    class Group { constructor() { this.children = []; this.userData = {}; this.scale = { setScalar() {} };
      this.rotation = {}; this.position = { set(x, y, z) { Object.assign(this, {x, y, z}); }, x: 0, y: 0, z: 0 }; }
      add(c) { this.children.push(c); }
      traverse(f) { f(this); this.children.forEach((c) => c.traverse ? c.traverse(f) : f(c)); }
      clone() { const g = new Group(); g.tag = this.tag; return g; } }
    class Mesh extends Group { constructor() { super(); this.isMesh = true;
      this.geometry = { dispose: () => disposed.push('geometry') };
      this.material = { dispose: () => disposed.push('material') }; } }
    class Vector3 { constructor() { this.x = 0; this.y = 0; this.z = 0; } }
    class Box3 { constructor() { this.min = { y: 0 }; } setFromObject() { return this; }
      getSize(v) { v.x = 2; v.y = 1; v.z = 4.5; return v; } getCenter(v) { return v; } }
    const THREE = { Group, Mesh, Vector3, Box3, BoxGeometry: class {}, MeshStandardMaterial: class {},
      MathUtils: { degToRad: (d) => d * Math.PI / 180 } };
    const scene = { kids: new Set(), add(o) { this.kids.add(o); }, remove(o) { this.kids.delete(o); } };
    const groundHeight = () => 0;
    const r2 = (v) => v;
    let release;
    class GLTFLoader { loadAsync() { return new Promise((r) => { release = () => { const g = new Group(); g.tag = 'gltf'; r({scene: g}); }; }); } }
    ${objects}
  `, context);
  return (code) => vm.runInContext(code, context);
}

test('a slow glTF load does not overwrite a newer placement or a removal', async () => {
  const run = objectsSetup();
  run(`var slow = placeObject({id: 'car', model: '/assets/a.glb', x: 0, z: 0});
       placeObject({id: 'car', model: 'box', x: 1, z: 1});`);
  run('release()');
  await assert.rejects(run('slow'), /superseded/);
  assert.equal(run('placed.get("car").userData.ownsResources'), true);   // the box stayed
  run(`var slow2 = placeObject({id: 'van', model: '/assets/a.glb', x: 0, z: 0});
       removeObject({});`);
  await assert.rejects(run('slow2'), /superseded/);
  assert.equal(run('placed.has("van")'), false);
});

test('removing a box frees its geometry and material; a glTF clone is left alone', async () => {
  const run = objectsSetup();
  await run(`placeObject({id: 'b', model: 'box', x: 0, z: 0})`);
  run('removeObject({id: "b"})');
  assert.deepEqual(JSON.parse(run('JSON.stringify(disposed)')), ['geometry', 'material']);
  const p = run(`placeObject({id: 'g', model: '/assets/a.glb', x: 0, z: 0})`);
  run('release()');
  await p;
  run('removeObject({id: "g"})');
  assert.equal(run('disposed.length'), 2);
});
