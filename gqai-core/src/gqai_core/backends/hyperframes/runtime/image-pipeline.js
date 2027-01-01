/* A frame-addressable image DAG shared by execution tables and picture programs. */
(() => {
  "use strict";
  const clamp = (n, a = 0, b = 1) => Math.max(a, Math.min(b, n));
  const clone = value => Array.isArray(value) ? value.map(clone) : value;
  function interpolate(a, b, t) {
    return Array.isArray(a) ? a.map((v, i) => interpolate(v, b[i], t)) : a + (b - a) * t;
  }
  function sample(points, frame, fallback) {
    if (!points?.length) return clone(fallback);
    if (frame <= points[0].frame) return clone(points[0].value);
    for (let i = 1; i < points.length; i++) {
      const a = points[i - 1], b = points[i];
      if (frame > b.frame) continue;
      let t = (frame - a.frame) / (b.frame - a.frame);
      if (b.ease === "smooth") t = t * t * (3 - 2 * t);
      else if (b.ease === "ease_out_cubic") t = 1 - (1 - t) ** 3;
      else if (b.ease === "hold") t = frame < b.frame ? 0 : 1;
      return interpolate(a.value, b.value, t);
    }
    return clone(points[points.length - 1].value);
  }
  function hash(text) {
    let n = 2166136261;
    for (const c of String(text)) n = Math.imul(n ^ c.charCodeAt(0), 16777619);
    return n >>> 0;
  }
  function seeded(seed, fn) {
    const original = Math.random;
    let n = seed >>> 0;
    Math.random = () => {
      n += 0x6D2B79F5;
      let t = Math.imul(n ^ (n >>> 15), n | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
    try { return fn(); } finally { Math.random = original; }
  }
  function filterName(name) {
    return name.replace(/Filter$/, "").replace(/([A-Z]+)([A-Z][a-z])/g, "$1-$2")
      .replace(/([a-z0-9])([A-Z])/g, "$1-$2").toLowerCase();
  }
  function filterClasses() {
    return Object.fromEntries(Object.entries(globalThis.PIXI?.filters || {})
      .filter(([key, value]) => key.endsWith("Filter") && typeof value === "function")
      .map(([key, value]) => [filterName(key), value]));
  }
  function writableProperty(object, key) {
    if (key.startsWith("_") || ["constructor", "prototype", "__proto__"].includes(key)) return false;
    for (let current = object; current; current = Object.getPrototypeOf(current)) {
      const property = Object.getOwnPropertyDescriptor(current, key);
      if (property) return typeof property.set === "function"
        || (property.writable === true && typeof property.value !== "function");
    }
    return false;
  }
  function parameterValue(value) {
    if (typeof value === "number" || typeof value === "boolean") return true;
    if (Array.isArray(value) || ArrayBuffer.isView(value)) return Array.from(value).every(parameterValue);
    return value && typeof value === "object" && typeof value.x === "number" && typeof value.y === "number";
  }
  function parameterProperty(object, key) {
    return writableProperty(object, key) && parameterValue(object[key]);
  }
  function surface(width, height) {
    const canvas = document.createElement("canvas");
    canvas.width = width; canvas.height = height;
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    if (!ctx) throw new Error("Canvas2D is unavailable for image pipeline");
    return { canvas, ctx };
  }
  // A long timeline may contain hundreds of independent pipeline instances.
  // Share the GPU contexts and serialize GPU work instead of exhausting the
  // browser's small WebGL-context limit during project initialization.
  let sharedPixi, sharedGl, renderQueue = Promise.resolve();
  async function borrowPixi(width, height) {
    if (!sharedPixi) {
      const entry = { refs: 0 };
      entry.ready = (async () => {
        entry.app = new PIXI.Application();
        await entry.app.init({ width, height, preference: "webgl", backgroundAlpha: 0,
          antialias: false, autoStart: false, preserveDrawingBuffer: true });
        entry.app.ticker.stop();
        entry.sprite = new PIXI.Sprite();
        entry.app.stage.addChild(entry.sprite);
        return entry;
      })();
      sharedPixi = entry;
    }
    const entry = sharedPixi; entry.refs++;
    try { return await entry.ready; }
    catch (error) {
      if (--entry.refs === 0) {
        try { entry.app?.destroy(true); } catch (_) { /* Initialization can fail before a renderer exists. */ }
        if (sharedPixi === entry) sharedPixi = undefined;
      }
      throw error;
    }
  }
  function borrowGl(width, height) {
    if (!sharedGl) {
      const canvas = document.createElement("canvas"); canvas.width = width; canvas.height = height;
      const gl = canvas.getContext("webgl", { alpha: true, premultipliedAlpha: false, preserveDrawingBuffer: true });
      if (!gl) throw new Error("Image pipeline needs WebGL for transitions and pixel reveal");
      const buffer = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1, 1,-1, -1,1, -1,1, 1,-1, 1,1]), gl.STATIC_DRAW);
      sharedGl = { canvas, gl, buffer, refs: 0 };
    }
    sharedGl.refs++; return sharedGl;
  }
  const vertexSource = `attribute vec2 position; varying vec2 vUv;
    void main(){vUv=(position+1.0)*0.5;gl_Position=vec4(position,0.0,1.0);}`;
  const revealSource = `precision highp float;
    varying vec2 vUv; uniform sampler2D sourceTex; uniform vec2 resolution;
    uniform float progress; uniform float cellSize; uniform float glow; uniform float seed;
    float noise(vec2 p){return fract(sin(dot(p,vec2(127.1,311.7))+seed*1.731)*43758.5453);}
    void main(){
      vec4 original=texture2D(sourceTex,vUv);
      float gray=dot(original.rgb,vec3(.2126,.7152,.0722));
      if(progress<=0.0){gl_FragColor=vec4(vec3(gray),original.a);return;}
      if(progress>=1.0){gl_FragColor=original;return;}
      vec2 grid=floor(vUv*resolution/max(cellSize,1.0));
      vec2 center=(grid+.5)*max(cellSize,1.0)/resolution;
      vec3 cellColor=texture2D(sourceTex,center).rgb;
      float lum=dot(cellColor,vec3(.2126,.7152,.0722));
      float threshold=.06+.88*(.50*(1.0-center.y)+.32*noise(grid)+.18*(1.0-lum));
      float colorAmount=smoothstep(threshold-.045,threshold+.045,progress);
      vec3 color=mix(vec3(gray),original.rgb,colorAmount);
      float edge=1.0-smoothstep(.015,.13,abs(progress-threshold));
      vec2 inside=fract(vUv*resolution/max(cellSize,1.0));
      float square=smoothstep(.04,.14,min(min(inside.x,1.0-inside.x),min(inside.y,1.0-inside.y)));
      float blink=.42+.58*noise(grid+floor(progress*37.0));
      vec3 light=mix(cellColor,vec3(1.0),.58)*edge*blink*glow;
      color+=light*(.20+.95*square);
      gl_FragColor=vec4(color,original.a);
    }`;

  async function create(params, { width, height, fps, duration_frames, loadSource }) {
    if (!Number.isInteger(width) || !Number.isInteger(height) || width < 1 || height < 1)
      throw new Error("Image pipeline needs positive integer dimensions");
    if (!params?.nodes?.length || params.nodes.length > 64 || typeof loadSource !== "function")
      throw new Error("Image pipeline needs 1..64 nodes and a source loader");
    const nodes = params.nodes;
    const surfaces = new Map(), surfacePool = [];
    const filterEntries = new Map();
    const programs = new Map();
    let app, sprite, glCanvas, gl, buffer, fromTexture, toTexture, pixiLease, glLease;
    let destroyed = false;
    const classes = filterClasses();
    const progressAt = frame => clamp(frame / Math.max(1, (duration_frames || 1) - 1));
    const inputs = node => node.op === "transition" ? [node.from, node.to]
      : node.op === "blend" ? [node.base, node.overlay]
        : node.op === "mask" ? [node.input, node.mask]
          : node.input ? [node.input] : [];
    const useCounts = new Map(nodes.map(node => [node.id, node.id === params.output ? 1 : 0]));
    for (const node of nodes) for (const id of inputs(node)) useCounts.set(id, (useCounts.get(id) || 0) + 1);
    function recycleSurfaces() {
      for (const value of surfaces.values()) surfacePool.push(value);
      surfaces.clear();
    }
    function takeSurface(id) {
      const result = surfacePool.pop() || surface(width, height);
      surfaces.set(id, result); return result;
    }

    function createProgram(fragment) {
      const compile = (type, text) => {
        const shader = gl.createShader(type);
        gl.shaderSource(shader, text); gl.compileShader(shader);
        if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
          const error = gl.getShaderInfoLog(shader);
          gl.deleteShader(shader);
          throw new Error(`Image pipeline shader compile failed: ${error}`);
        }
        return shader;
      };
      const program = gl.createProgram();
      let vertex, fragmentShader;
      try {
        vertex = compile(gl.VERTEX_SHADER, vertexSource);
        fragmentShader = compile(gl.FRAGMENT_SHADER, fragment);
        gl.attachShader(program, vertex); gl.attachShader(program, fragmentShader); gl.linkProgram(program);
        if (!gl.getProgramParameter(program, gl.LINK_STATUS))
          throw new Error(`Image pipeline shader link failed: ${gl.getProgramInfoLog(program)}`);
        return program;
      } catch (error) { gl.deleteProgram(program); throw error; }
      finally { if (vertex) gl.deleteShader(vertex); if (fragmentShader) gl.deleteShader(fragmentShader); }
    }
    function texture() {
      const result = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, result);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      return result;
    }
    function setUniform(program, key, value, type) {
      const location = gl.getUniformLocation(program, key);
      if (location === null) return;
      if (type === "bool" || type === "int") gl.uniform1i(location, Number(value));
      else if (type === "ivec2") gl.uniform2iv(location, value);
      else if (type === "ivec3") gl.uniform3iv(location, value);
      else if (type === "ivec4") gl.uniform4iv(location, value);
      else if (Array.isArray(value) || ArrayBuffer.isView(value)) {
        if (value.length === 2) gl.uniform2fv(location, value);
        else if (value.length === 3) gl.uniform3fv(location, value);
        else if (value.length === 4) gl.uniform4fv(location, value);
        else throw new Error(`Unsupported image pipeline uniform ${key}`);
      } else gl.uniform1f(location, Number(value));
    }
    function upload(program, uniform, image, unit, target) {
      gl.activeTexture(gl.TEXTURE0 + unit); gl.bindTexture(gl.TEXTURE_2D, target);
      gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
      gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, image);
      gl.uniform1i(gl.getUniformLocation(program, uniform), unit);
    }
    function beginGl(program) {
      if (gl.isContextLost()) throw new Error("Image pipeline WebGL context was lost");
      if (glCanvas.width !== width) glCanvas.width = width;
      if (glCanvas.height !== height) glCanvas.height = height;
      gl.viewport(0, 0, width, height); gl.disable(gl.BLEND);
      gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT);
      gl.useProgram(program); gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      const location = gl.getAttribLocation(program, "position");
      gl.enableVertexAttribArray(location); gl.vertexAttribPointer(location, 2, gl.FLOAT, false, 0, 0);
    }
    function checkedInput(id, owner) {
      const result = surfaces.get(id);
      if (!result) throw new Error(`Image pipeline ${owner} has unresolved input ${id}`);
      return result.canvas;
    }
    function clear(output) {
      output.ctx.setTransform(1, 0, 0, 1, 0, 0);
      output.ctx.globalAlpha = 1; output.ctx.globalCompositeOperation = "source-over";
      output.ctx.filter = "none"; output.ctx.clearRect(0, 0, width, height);
    }

    try {
      if (nodes.some(node => node.op === "filter")) {
        if (!globalThis.PIXI?.Application) throw new Error("Image pipeline needs PixiJS");
        pixiLease = await borrowPixi(width, height);
        app = pixiLease.app; sprite = pixiLease.sprite;
        for (const node of nodes.filter(node => node.op === "filter")) {
          const Class = classes[node.filter];
          if (!Class) throw new Error(`Pixi filter ${node.filter} is not installed`);
          if (["color-map", "simple-lightmap", "tilt-shift-axis"].includes(node.filter))
            throw new Error(`Pixi filter ${node.filter} requires an unsupported texture or axis binding`);
          const options = { ...(node.options || {}) };
          const filter = seeded(hash(node.id), () => node.filter === "pixelate"
            ? new Class(options.size ?? 10) : node.filter === "emboss"
              ? new Class(options.strength ?? 5) : new Class(options));
          filterEntries.set(node.id, { filter, baseline: {}, texture: null, source: null });
          for (const [key, value] of Object.entries(options)) {
            if (parameterProperty(filter, key)) seeded(hash(node.id), () => { filter[key] = clone(value); });
            else if (!Object.hasOwn(Class.DEFAULT_OPTIONS || {}, key))
              throw new Error(`Pixi filter ${node.filter} has no supported option ${key}`);
          }
          for (const key of Object.keys(node.keyframes || {}))
            if (!parameterProperty(filter, key) || typeof filter[key] === "boolean")
              throw new Error(`Pixi filter ${node.filter} has no writable numeric animated property ${key}`);
          const baseline = Object.fromEntries(Object.keys(node.keyframes || {}).map(key => [key, clone(filter[key])]));
          filterEntries.set(node.id, { filter, baseline, texture: null, source: null });
        }
      }
      if (nodes.some(node => ["transition", "pixel-reveal"].includes(node.op))) {
        glLease = borrowGl(width, height);
        ({ canvas: glCanvas, gl, buffer } = glLease);
        fromTexture = texture(); toTexture = texture();
        for (const node of nodes) {
          if (node.op === "pixel-reveal") programs.set(node.id, createProgram(revealSource));
          if (node.op === "transition") {
            if (!node.transition?.glsl) throw new Error(`Image pipeline transition ${node.name} is unresolved`);
            programs.set(node.id, createProgram(`precision highp float; varying vec2 vUv;
              uniform sampler2D fromTex; uniform sampler2D toTex; uniform float progress; uniform float ratio;
              vec4 getFromColor(vec2 uv){return texture2D(fromTex,uv);}
              vec4 getToColor(vec2 uv){return texture2D(toTex,uv);}
              ${node.transition.glsl}\nvoid main(){gl_FragColor=transition(vUv);}`));
          }
        }
      }
    } catch (error) { destroy(); throw error; }

    async function draw(absoluteFrame, localFrame) {
      if (destroyed) throw new Error("Image pipeline has been destroyed");
      if (!Number.isInteger(absoluteFrame) || absoluteFrame < 0 || !Number.isInteger(localFrame) || localFrame < 0)
        throw new Error("Image pipeline needs non-negative integer project/local frames");
      recycleSurfaces();
      const remaining = new Map(useCounts);
      for (const node of nodes) {
        const output = takeSurface(node.id), ctx = output.ctx;
        clear(output);
        switch (node.op) {
          case "source": {
            const image = await loadSource(node, absoluteFrame, localFrame);
            if (!image) throw new Error(`Image pipeline source ${node.source} is unavailable`);
            ctx.drawImage(image, 0, 0, width, height); break;
          }
          case "solid": {
            const c = node.color || [0, 0, 0, 0];
            ctx.fillStyle = `rgba(${c.slice(0, 3).map(v => Math.round(clamp(v) * 255)).join(",")},${clamp(c[3] ?? 1)})`;
            ctx.fillRect(0, 0, width, height); break;
          }
          case "filter": {
            const input = checkedInput(node.input, node.id);
            const entry = filterEntries.get(node.id), filter = entry.filter;
            if (entry.source !== input) {
              if (entry.texture) entry.texture.destroy(true);
              entry.texture = PIXI.Texture.from(input, true); entry.source = input;
            }
            entry.texture.source.update();
            if (app.renderer.width !== width || app.renderer.height !== height) app.renderer.resize(width, height);
            sprite.texture = entry.texture; sprite.width = width; sprite.height = height;
            seeded(hash(node.id) ^ localFrame, () => {
              if ("time" in filter && !("time" in (node.options || {})) && !node.keyframes?.time)
                filter.time = localFrame / fps;
              if ("seed" in filter && !("seed" in (node.options || {})) && !node.keyframes?.seed)
                filter.seed = ((hash(node.id) ^ localFrame) >>> 0) / 4294967296;
              for (const [key, points] of Object.entries(node.keyframes || {}))
                filter[key] = sample(points, localFrame, entry.baseline[key]);
            });
            sprite.filters = [filter]; app.renderer.render(app.stage);
            ctx.drawImage(app.canvas, 0, 0); break;
          }
          case "transition": {
            const program = programs.get(node.id); beginGl(program);
            upload(program, "fromTex", checkedInput(node.from, node.id), 0, fromTexture);
            upload(program, "toTex", checkedInput(node.to, node.id), 1, toTexture);
            setUniform(program, "ratio", width / height);
            const values = { ...(node.transition.default_params || {}), ...(node.params || {}) };
            values.progress = sample(node.keyframes?.progress, localFrame, values.progress ?? progressAt(localFrame));
            for (const [key, points] of Object.entries(node.keyframes || {}))
              if (key !== "progress") values[key] = sample(points, localFrame, values[key]);
            for (const [key, value] of Object.entries(values))
              setUniform(program, key, value, node.transition.params_types?.[key]);
            gl.drawArrays(gl.TRIANGLES, 0, 6); ctx.drawImage(glCanvas, 0, 0); break;
          }
          case "blend": {
            ctx.drawImage(checkedInput(node.base, node.id), 0, 0);
            ctx.globalCompositeOperation = ({ normal: "source-over", add: "lighter" })[node.mode] || node.mode || "source-over";
            ctx.globalAlpha = clamp(sample(node.keyframes?.opacity, localFrame, node.opacity ?? 1));
            ctx.drawImage(checkedInput(node.overlay, node.id), 0, 0); break;
          }
          case "mask": {
            const mask = checkedInput(node.mask, node.id);
            ctx.drawImage(mask, 0, 0);
            const pixels = ctx.getImageData(0, 0, width, height), data = pixels.data;
            for (let i = 0; i < data.length; i += 4) {
              let a = node.channel === "alpha" ? data[i + 3] : (.2126 * data[i] + .7152 * data[i + 1] + .0722 * data[i + 2]) * data[i + 3] / 255;
              if (node.invert) a = 255 - a;
              data[i] = 255; data[i + 1] = 255; data[i + 2] = 255; data[i + 3] = Math.round(a);
            }
            ctx.putImageData(pixels, 0, 0); ctx.globalCompositeOperation = "source-in";
            ctx.drawImage(checkedInput(node.input, node.id), 0, 0); break;
          }
          case "pixel-reveal": {
            const program = programs.get(node.id); beginGl(program);
            upload(program, "sourceTex", checkedInput(node.input, node.id), 0, fromTexture);
            setUniform(program, "resolution", [width, height]);
            setUniform(program, "progress", clamp(sample(node.keyframes?.progress, localFrame, node.progress ?? progressAt(localFrame))));
            setUniform(program, "cellSize", Math.max(1, sample(node.keyframes?.cell_size, localFrame, node.cell_size ?? 8)));
            setUniform(program, "glow", Math.max(0, sample(node.keyframes?.glow, localFrame, node.glow ?? 1)));
            setUniform(program, "seed", node.seed ?? 1);
            gl.drawArrays(gl.TRIANGLES, 0, 6); ctx.drawImage(glCanvas, 0, 0); break;
          }
          default: throw new Error(`Unsupported image pipeline operation ${node.op}`);
        }
        // Reuse a consumed node's backing surface only after its final consumer
        // has completed; a linear chain now needs two surfaces rather than one
        // full-resolution canvas for every node in the project.
        for (const id of inputs(node)) {
          remaining.set(id, remaining.get(id) - 1);
          if (remaining.get(id) === 0) { surfacePool.push(surfaces.get(id)); surfaces.delete(id); }
        }
        if (remaining.get(node.id) === 0) { surfacePool.push(output); surfaces.delete(node.id); }
      }
      // A queued seek must not mutate the canvas already delivered to its caller.
      const output = checkedInput(params.output, "output"), result = surface(width, height);
      result.ctx.drawImage(output, 0, 0); recycleSurfaces(); return result.canvas;
    }
    function releaseSurfaces() {
      for (const entry of filterEntries.values()) {
        if (entry.texture) { entry.texture.destroy(true); entry.texture = null; entry.source = null; }
      }
      recycleSurfaces();
      for (const entry of surfacePool) { entry.canvas.width = 0; entry.canvas.height = 0; }
      surfacePool.length = 0;
    }
    function cleanup() {
      const cleanupErrors = [];
      const safely = operation => { try { operation(); } catch (error) { cleanupErrors.push(error.message); } };
      for (const { filter, texture } of filterEntries.values()) {
        safely(() => filter.destroy()); if (texture) safely(() => texture.destroy(true));
      }
      filterEntries.clear();
      if (sprite) safely(() => { sprite.filters = []; sprite.texture = PIXI.Texture.EMPTY; });
      if (pixiLease && --pixiLease.refs === 0) {
        safely(() => app.destroy(true, { children: true, texture: false, textureSource: false }));
        if (sharedPixi === pixiLease) sharedPixi = undefined;
      }
      if (gl) {
        for (const program of programs.values()) safely(() => gl.deleteProgram(program));
        safely(() => gl.deleteTexture(fromTexture)); safely(() => gl.deleteTexture(toTexture));
        if (--glLease.refs === 0) {
          safely(() => gl.deleteBuffer(buffer)); safely(() => gl.getExtension("WEBGL_lose_context")?.loseContext());
          if (sharedGl === glLease) sharedGl = undefined;
        }
      }
      programs.clear(); safely(releaseSurfaces);
      if (cleanupErrors.length) console.warn(`Image pipeline cleanup: ${cleanupErrors.join("; ")}`);
    }
    function destroy() {
      if (destroyed) return;
      destroyed = true;
      const release = renderQueue.then(cleanup);
      renderQueue = release.catch(() => {});
    }
    return {
      render(absoluteFrame, localFrame) {
        const result = renderQueue.then(() => draw(absoluteFrame, localFrame));
        renderQueue = result.catch(() => {}); return result;
      },
      release() {
        const result = renderQueue.then(releaseSurfaces);
        renderQueue = result.catch(() => {}); return result;
      }, destroy,
    };
  }
  globalThis.GQAIImagePipeline = { create, sample, filterClasses };
})();
