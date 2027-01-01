/* Shared by the isolated browser preview and the native frame exporter. */
(() => {
  let render, programData, programWords, pipeline, pipelineInput;
  const freeze = value => {
    if(value && typeof value==='object') {Object.values(value).forEach(freeze);Object.freeze(value);}
    return value;
  };
  const randomAt = (seed, frame, index=0) => {
    let x = (seed | 0) ^ Math.imul(frame + 1, 1597334677) ^ Math.imul(index + 1, 3812015801);
    x = Math.imul(x ^ (x >>> 16), 2246822507);
    return ((x ^ (x >>> 13)) >>> 0) / 4294967296;
  };
  window.GQAIExecution = {
    initialize(program, words) {
      pipeline?.destroy?.();
      pipeline = null;
      programData=freeze(JSON.parse(JSON.stringify(program.data??{})));
      if(words!==undefined)programWords=freeze(JSON.parse(JSON.stringify(words)));
      else programWords??=freeze([]);
      if(program.renderer) {
        if (program.renderer === 'image-pipeline-v1' && !Object.hasOwn(program, 'code')) {
          render = null;
          return;
        }
        if(program.renderer!=='host-scenes-v1' || Object.hasOwn(program,'code')) throw new Error('Unknown or conflicting picture renderer');
        if(!window.GQAIHostFontReady)throw new Error('Host scenes require an explicitly loaded GQAIHostSans font');
        render=window.GQAIHostScenes.draw;
        return;
      }
      let wrapped;
      try {wrapped = new Function('"use strict"; return (' + program.code + '\n);')();}
      catch (error) {if (!(error instanceof SyntaxError || error instanceof ReferenceError)) throw error;}
      render = typeof wrapped === 'function' ? wrapped
        : new Function('ctx', 'input', '"use strict";\n' + program.code);
    },
    draw(canvas, input) {
      canvas.width = input.width; canvas.height = input.height;
      const ctx = canvas.getContext('2d', {willReadFrequently:true});
      ctx.drawImage(input.original, 0, 0, input.width, input.height);
      if (render === null && programData.pipeline) {
        // The same graph implementation runs in execution-table compositions
        // and commercial picture programs. Only source delivery differs.
        return (async () => {
          pipelineInput = input;
          if (!pipeline) pipeline = await globalThis.GQAIImagePipeline.create(programData.pipeline, {
            width: input.width, height: input.height, fps: input.fps,
            duration_frames: programData.duration_frames,
            loadSource(node) {
              const image = pipelineInput.pipeline_sources?.[node.id] ??
                pipelineInput.assets?.[node.source] ??
                pipelineInput[node.source === 'base_video' ? 'source' : node.source];
              if (!image) throw new Error(`Missing picture pipeline source ${node.source}`);
              return image;
            },
          });
          const output = await pipeline.render(input.frame, input.frame);
          ctx.clearRect(0, 0, input.width, input.height);
          ctx.drawImage(output, 0, 0, input.width, input.height);
          return canvas;
        })();
      }
      const data = {...input, data:programData, time:input.frame/input.fps,
        random:index=>randomAt(271828, 0, index)};
      Object.defineProperty(data,'words',{value:programWords,enumerable:true,writable:false,configurable:false});
      ctx.save();
      try {
        const result = render(ctx, data);
        if (result?.then) throw new Error('Picture programs must draw synchronously from the project frame');
      } finally {ctx.restore();}
      return canvas;
    }
  };
})();
