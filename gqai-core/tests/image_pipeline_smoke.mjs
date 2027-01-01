import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const runtime = path.join(root, 'src/gqai_core/backends/hyperframes/runtime');
const require = createRequire(path.join(runtime, 'package.json'));
const { chromium } = require('playwright-core');
const browser = await chromium.launch({ ...(process.env.HYPERFRAMES_BROWSER_PATH
  ? { executablePath: process.env.HYPERFRAMES_BROWSER_PATH } : { channel: 'chrome' }),
  headless: true, args: ['--enable-unsafe-swiftshader'] });
try {
  const page = await browser.newPage();
  page.on('pageerror', error => process.stderr.write(error.stack + '\n'));
  await page.setContent('<html><body></body></html>');
  for (const file of ['node_modules/pixi.js/dist/pixi.min.js', 'node_modules/pixi-filters/dist/pixi-filters.js', 'image-pipeline.js'])
    await page.addScriptTag({ content: fs.readFileSync(path.join(runtime, file), 'utf8') });
  const transitions = JSON.parse(fs.readFileSync(path.join(runtime, 'node_modules/gl-transitions/gl-transitions.json'), 'utf8'));
  const selected = ['fade', 'directional', 'GridFlip'].map(name => {
    const value = transitions.find(item => item.name.toLowerCase() === name.toLowerCase());
    return { name: value.name, glsl: value.glsl, params_types: value.paramsTypes, default_params: value.defaultParams };
  });
  const catalog = transitions.map(value => ({ name: value.name, glsl: value.glsl,
    params_types: value.paramsTypes, default_params: value.defaultParams }));
  const result = await page.evaluate(async ({ transitions, catalog }) => {
    const assert = (value, message) => { if (!value) throw new Error(message); };
    const W = 64, H = 48;
    const make = draw => { const canvas = document.createElement('canvas'); canvas.width = W; canvas.height = H; draw(canvas.getContext('2d')); return canvas; };
    const a = make(ctx => { ctx.fillStyle = '#c03020'; ctx.fillRect(0, 0, W, H); ctx.fillStyle = '#20c040'; ctx.fillRect(0, H/2, W, H/2); });
    const b = make(ctx => { ctx.fillStyle = '#2040c0'; ctx.fillRect(0, 0, W, H); ctx.fillStyle = '#f0c020'; ctx.fillRect(W/2, 0, W/2, H); });
    const mask = make(ctx => { ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, W/2, H); ctx.fillStyle = '#000'; ctx.fillRect(W/2, 0, W/2, H); });
    const rgba = canvas => Array.from(canvas.getContext('2d').getImageData(0, 0, W, H).data);
    const equal = (a, b, tolerance = 0) => a.every((n, i) => Math.abs(n - b[i]) <= tolerance);
    const create = nodes => GQAIImagePipeline.create({ nodes, output: nodes.at(-1).id }, {
      width: W, height: H, fps: 30, duration_frames: 11,
      loadSource: node => ({ a, b, mask })[node.source],
    });
    const source = id => ({ id, op: 'source', source: id });
    const results = [];
    for (const transition of transitions) {
      const pipe = await create([source('a'), source('b'), { id: 'out', op: 'transition', from: 'a', to: 'b', name: transition.name, transition }]);
      try {
        const start = rgba(await pipe.render(0, 0)), mid = rgba(await pipe.render(5, 5)), end = rgba(await pipe.render(10, 10));
        assert(equal(start, rgba(a), 1), transition.name + ' start endpoint/orientation');
        assert(equal(end, rgba(b), 1), transition.name + ' end endpoint/orientation');
        assert(!equal(mid, start) && !equal(mid, end), transition.name + ' real two-image midpoint');
        assert(equal(mid, rgba(await pipe.render(5, 5))), transition.name + ' random seek determinism');
        results.push(transition.name + ': endpoints, real midpoint and seek pass');
      } finally { pipe.destroy(); }
    }
    {
      const pipe = await create([source('a'), { id: 'out', op: 'filter', input: 'a', filter: 'adjustment', options: { saturation: 0 },
        keyframes: { saturation: [{ frame: 0, value: 0 }, { frame: 10, value: 1 }] } }]);
      try {
        const first = rgba(await pipe.render(0, 0));
        assert(first[0] === first[1] && first[1] === first[2], 'adjustment grayscale');
        assert(equal(rgba(await pipe.render(10, 10)), rgba(a), 1), 'adjustment keyframe color');
        assert(equal(first, rgba(await pipe.render(0, 0))), 'filter keyframes reverse seek');
        results.push('adjustment: keyframes and seek pass');
      } finally { pipe.destroy(); }
    }
    {
      const pipe = await create([source('a'), source('b'), source('mask'),
        { id: 'adjust', op: 'filter', input: 'a', filter: 'pixelate', options: { size: [8, 8] } },
        { id: 'masked', op: 'mask', input: 'adjust', mask: 'mask', channel: 'luma' },
        { id: 'out', op: 'blend', base: 'b', overlay: 'masked', mode: 'normal', opacity: 1 }]);
      try {
        const pixels = rgba(await pipe.render(0, 0)), pa = rgba(a), pb = rgba(b);
        const left = (10 * W + 10) * 4, right = (10 * W + 54) * 4;
        assert(equal(pixels.slice(left, left+4), pa.slice(left,left+4), 1), 'masked filter left source');
        assert(equal(pixels.slice(right,right+4), pb.slice(right,right+4), 1), 'masked filter right base');
        results.push('pixelate→luma mask→blend: real chain pass');
      } finally { pipe.destroy(); }
    }
    {
      const pipe = await create([source('a'), { id: 'out', op: 'pixel-reveal', input: 'a', cell_size: 5, glow: 1, seed: 42 }]);
      try {
        const first = rgba(await pipe.render(0, 0));
        assert(first[0] === first[1] && first[1] === first[2], 'reveal grayscale endpoint');
        assert(equal(rgba(await pipe.render(10, 10)), rgba(a), 1), 'reveal original-color endpoint');
        const middle = rgba(await pipe.render(5, 5));
        assert(!equal(middle, first) && !equal(middle, rgba(a)), 'reveal visible scan');
        assert(equal(middle, rgba(await pipe.render(5, 5))), 'reveal reverse seek determinism');
        const [early, late] = await Promise.all([pipe.render(1, 1), pipe.render(9, 9)]);
        assert(!equal(rgba(early), rgba(late)), 'queued render output isolation');
        results.push('pixel-reveal: endpoints, scan, reverse seek and queued output isolation pass');
      } finally { pipe.destroy(); }
    }
    {
      const failures = [];
      for (const name of Object.keys(GQAIImagePipeline.filterClasses()).filter(name => !['color-map','simple-lightmap','tilt-shift-axis'].includes(name))) {
        let pipe;
        try {
          pipe = await create([source('a'), { id: 'out', op: 'filter', input: 'a', filter: name, options: {} }]);
          const first = rgba(await pipe.render(0, 0));
          await pipe.render(7,7);
          assert(equal(first, rgba(await pipe.render(0,0))), 'nondeterministic default filter');
        } catch (error) { failures.push(name + ': ' + error.message); }
        finally { pipe?.destroy(); }
      }
      assert(!failures.length, 'catalog failures: ' + failures.join('; '));
      results.push('all exposed default Pixi filters: draw and random seek pass');
    }
    {
      const failures = [];
      for (const transition of catalog) {
        let pipe;
        try {
          pipe = await create([source('a'), source('b'), { id: 'out', op: 'transition', from: 'a', to: 'b', name: transition.name, transition }]);
          const pixels = rgba(await pipe.render(5,5));
          assert(pixels.some((n,i) => i%4 === 3 && n > 0), 'empty real-image output');
        } catch (error) { failures.push(transition.name + ': ' + error.message); }
        finally { pipe?.destroy(); }
      }
      assert(!failures.length, 'transition catalog failures: ' + failures.join('; '));
      results.push(`all ${catalog.length} installed transitions: compile and real-image draw pass`);
    }
    {
      const pipes = await Promise.all(Array.from({ length: 32 }, (_, index) => GQAIImagePipeline.create({
        nodes: [source('a'), source('b'), { id: 'mix', op: 'transition', from: 'a', to: 'b', name: transitions[0].name, transition: transitions[0] },
          { id: 'out', op: 'filter', input: 'mix', filter: 'adjustment', options: { saturation: 0 } }], output: 'out',
      }, { width: W + index, height: H + index, fps: 30, duration_frames: 11, loadSource: node => ({ a, b })[node.source] })));
      try {
        const frames = await Promise.all(pipes.map(pipe => pipe.render(5,5)));
        frames.forEach((canvas,index) => {
          assert(canvas.width === W + index && canvas.height === H + index, 'cross-pipeline dimensions');
          const pixels = canvas.getContext('2d').getImageData(5,5,1,1).data;
          assert(pixels[0] === pixels[1] && pixels[1] === pixels[2] && pixels[3] === 255, 'cross-pipeline grayscale');
        });
        results.push('32 concurrent mixed-size filter/transition pipelines: shared contexts and isolated output pass');
      } finally { pipes.forEach(pipe => pipe.destroy()); }
    }
    for (const [property, location] of [['nonsenseParameter','options'], ['destroy','keyframes'], ['resources','keyframes']]) {
      let failed = false;
      try {
        const pipe = await create([source('a'), { id: 'out', op: 'filter', input: 'a', filter: 'adjustment',
          [location]: { [property]: location === 'options' ? 1 : [{ frame: 0, value: 1 }] } }]);
        pipe.destroy();
      } catch (_) { failed = true; }
      assert(failed, `invalid ${location}.${property} must reject`);
    }
    results.push('unknown options and method/readonly animation rejection pass');
    return results;
  }, { transitions: selected, catalog });
  process.stdout.write(JSON.stringify({ passed: true, results: result }, null, 2) + '\n');
} finally { await browser.close(); }
