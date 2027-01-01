import fs from 'node:fs';
import readline from 'node:readline';
import {chromium} from 'playwright-core';

const browserPath = process.env.GQAI_EXECUTION_BROWSER || process.env.GQAI_REMOTION_BROWSER || process.env.HYPERFRAMES_BROWSER_PATH || [
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  '/usr/bin/chromium', '/usr/bin/google-chrome'
].find(p=>fs.existsSync(p));
if (!browserPath) throw new Error('Execution requires an installed Chromium browser');
const runtime = fs.readFileSync(new URL('./execution-runtime.js', import.meta.url), 'utf8');
const hostScenes = fs.readFileSync(new URL('./host-scenes.js', import.meta.url), 'utf8');
process.stderr.write('Execution: launching browser\n');
const browser = await chromium.launch({executablePath:browserPath,headless:true,timeout:15000});
process.stderr.write('Execution: opening isolated page\n');
const page = await browser.newPage();
process.stderr.write('Execution: preparing canvas runtime\n');
await page.route('**/*',r=>r.request().url().startsWith('data:') ? r.continue() : r.abort());
page.on('dialog',d=>d.dismiss());
await page.setContent(`<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; img-src data:"><canvas id="picture"></canvas><script>${hostScenes}\n${runtime}</script>`,{waitUntil:'domcontentloaded',timeout:10000});
const lines = readline.createInterface({input:process.stdin,crlfDelay:Infinity});
const deadlines = {initialization:30000,prepare:30000,draw:5000,capture:30000};
let pipelineLoaded = false;
const bounded = async (phase,frame,operation)=>{
  let timer;
  try {
    return await Promise.race([operation(),new Promise((_,reject)=>{
      timer=setTimeout(()=>reject(Object.assign(new Error(`Execution ${phase} deadline exceeded`),
        {code:'picture_local_timeout',phase,frame,deadline_ms:deadlines[phase]})),deadlines[phase]);
    })]);
  } finally {clearTimeout(timer);}
};
try {
  for await (const line of lines) {
    const packet = JSON.parse(line);
    if (packet.close) break;
    let prepared;
    let phase=packet.program?'initialization':'prepare';
    let frame=Number.isInteger(packet.frame)&&packet.frame>=0?packet.frame:
      (Array.isArray(packet.check_frames)?packet.check_frames[0]:null);
    try {
      if (packet.check_frames!==undefined && (!Array.isArray(packet.check_frames) || !packet.check_frames.length ||
          packet.check_frames.length>32 || packet.check_frames.some((f,i,a)=>!Number.isInteger(f)||f<0||(i>0&&f!==a[i-1]+1))))
        throw new Error('Invalid consecutive runtime check frames');
      if (packet.program?.renderer === 'image-pipeline-v1' && !pipelineLoaded) {
        for (const path of ['./node_modules/pixi.js/dist/pixi.min.js',
                            './node_modules/pixi-filters/dist/pixi-filters.js', './image-pipeline.js']) {
          await page.addScriptTag({content:fs.readFileSync(new URL(path, import.meta.url), 'utf8')});
        }
        pipelineLoaded = true;
      }
      prepared = await bounded(phase,frame,()=>page.evaluateHandle(async data=>{
        const image = async raw=>{const img=new Image();img.src='data:image/png;base64,'+raw;await img.decode();return img;};
        if (data.program) {
          const families=[];
          for(const font of data.fonts??[]) {
            const binary=atob(font.data),bytes=new Uint8Array(binary.length);
            for(let i=0;i<binary.length;i++)bytes[i]=binary.charCodeAt(i);
            const face=new FontFace(font.family,bytes.buffer,{weight:font.weight??'700'});
            await face.load();document.fonts.add(face);families.push(font.family);
          }
          await document.fonts.ready;
          if((data.fonts??[]).some(font=>!document.fonts.check(`${font.weight??'700'} 32px "${font.family}"`)))
            throw new Error('Execution font was not loaded');
          if(families.includes('GQAIHostSans'))window.GQAIHostFontReady=true;
          if(data.images!==undefined) {
            window.GQAIExecutionImages={};
            for(const [id,raw] of Object.entries(data.images))window.GQAIExecutionImages[id]=await image(raw);
          }
          await window.GQAIExecution.initialize(data.program,data.words);
          return {ready:true,font_families:families};
        }
        const input = {...data,assets:{...window.GQAIExecutionImages}};
        for (const field of ['original','source','captions','subject']) if (data[field]) input[field]=await image(data[field]);
        for (const [id,raw] of Object.entries(data.assets || {})) input.assets[id]=await image(raw);
        input.pipeline_sources = {};
        for (const [id,raw] of Object.entries(data.pipeline_sources || {})) input.pipeline_sources[id]=await image(raw);
        return input;
      },packet));
      let result;
      if (packet.program) {
        result=await bounded('initialization',null,()=>prepared.jsonValue());
      } else {
        phase='draw';
        // Keep one prepared set of real images and the same initialized program.
        // Each draw gets its own five-second limit, including 32-frame checks.
        const selected=packet.check_frames??[packet.frame];
        for (frame of selected) {
          const drawn=await bounded('draw',frame,()=>prepared.evaluate(async (input,current)=>{
            try {
              await window.GQAIExecution.draw(document.getElementById('picture'),{...input,frame:current});
              return {drawn:true};
            } catch(error) {
              return {error:`Runtime check frame ${current}: ${error.message}`,code:'picture_program_error',
                phase:'draw',frame:current,deadline_ms:5000};
            }
          },frame));
          if (drawn.error) throw Object.assign(new Error(drawn.error),drawn);
        }
        if (packet.check_frames!==undefined) result={checked_frames:packet.check_frames};
        else {
          phase='capture';
          result=await bounded('capture',frame,()=>page.evaluate(()=>({
            png:document.getElementById('picture').toDataURL('image/png').split(',')[1]})));
        }
      }
      process.stdout.write(JSON.stringify(result)+'\n');
    } catch (error) {
      process.stdout.write(JSON.stringify({error:error.message,code:error.code??'picture_execution_error',
        phase:error.phase??phase,frame:error.frame??frame,deadline_ms:error.deadline_ms??deadlines[phase]})+'\n');
      break;
    } finally {
      // Even a timed-out browser may never answer a release call. Disposal is
      // attempted here; closing the browser below releases any remaining handle.
      if(prepared) {
        let releaseTimer;
        try {await Promise.race([prepared.dispose(),new Promise(resolve=>{releaseTimer=setTimeout(resolve,1000);})]);}
        catch {} finally {clearTimeout(releaseTimer);}
      }
    }
  }
} finally {await browser.close();}
