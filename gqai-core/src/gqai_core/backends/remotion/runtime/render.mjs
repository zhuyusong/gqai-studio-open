import fs from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {bundle} from '@remotion/bundler';
import {renderFrames, selectComposition} from '@remotion/renderer';

const [requestPath, outputPath] = process.argv.slice(2);
if (!requestPath || !outputPath) throw new Error('Usage: render.mjs <request.json> <output-dir>');
const request = JSON.parse(await fs.readFile(requestPath, 'utf8'));
const root = path.dirname(fileURLToPath(import.meta.url));
const serveUrl = await bundle({entryPoint: path.join(root, 'index.jsx'),
  outDir: path.join(path.dirname(path.resolve(requestPath)), 'remotion-bundle')});
const browserExecutable = process.env.GQAI_REMOTION_BROWSER || undefined;
for (const effect of request.effects) {
  if (!/^effect-\d{4}$/.test(effect.id)) throw new Error('Unsafe effect resource identity');
  const directory = path.join(path.resolve(outputPath), effect.id);
  await fs.mkdir(directory, {recursive: true});
  if ((await fs.readdir(directory)).length) throw new Error('Remotion frame directory must be empty');
  const durationInFrames = effect.range[1]-effect.range[0];
  const inputProps = {...effect.params, ...request.project, durationInFrames};
  const composition = await selectComposition({serveUrl, id: 'GQAIAnimation', inputProps, browserExecutable});
  await renderFrames({composition, serveUrl, inputProps, outputDir: directory, imageFormat: 'png',
    imageSequencePattern: 'frame-[frame].[ext]', concurrency: 2, browserExecutable, logLevel: 'warn'});
  const files = (await fs.readdir(directory)).filter(file => /^frame-\d+\.png$/.test(file));
  files.sort((a,b) => Number(a.match(/\d+/)[0])-Number(b.match(/\d+/)[0]));
  if (files.length !== durationInFrames) throw new Error('Incomplete Remotion render');
  for (let i=0; i<files.length; i++) {
    const target = `frame-${String(i).padStart(6,'0')}.png`;
    if (files[i] !== target) await fs.rename(path.join(directory, files[i]), path.join(directory, target));
  }
  console.log(JSON.stringify({renderer: 'remotion', effect: effect.id, preset: effect.params.preset,
    frames: files.length, format: 'rgba-png', version: '4.0.502'}));
}
