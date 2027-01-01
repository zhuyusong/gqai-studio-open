/* Declarative layers evaluated at an absolute frame. No timers or media playback. */
(() => {
  "use strict";
  const defaults = { x: 0, y: 0, scale: 1, scale_x: 1, scale_y: 1, rotation: 0, opacity: 1, brightness: 1, saturation: 1, contrast: 1, blur: 0 };
  function sample(points, frame, fallback) {
    if (!points?.length) return fallback;
    if (frame <= points[0].frame) return points[0].value;
    for (let i = 1; i < points.length; i++) {
      const a = points[i - 1], b = points[i];
      if (frame > b.frame) continue;
      let t = (frame - a.frame) / (b.frame - a.frame);
      const ease = b.ease || "linear";
      if (ease === "smooth") t = t * t * (3 - 2 * t);
      if (ease === "ease_out_cubic") t = 1 - (1 - t) ** 3;
      if (ease === "hold") t = frame < b.frame ? 0 : 1;
      return a.value + (b.value - a.value) * t;
    }
    return points[points.length - 1].value;
  }
  function state(layer, frame) {
    return Object.fromEntries(Object.entries(defaults).map(([key, value]) =>
      [key, sample(layer.keyframes?.[key], frame, layer[key] ?? value)]));
  }

  async function initialize(plan, { loadMaskImage, dilateGrayMask, registerPipeline = () => {} }) {
    const { width: w, height: h, fps } = plan.project;
    const cache = new Map();
    async function load(url) {
      const image = await loadMaskImage(url, cache);
      while (cache.size > 8) cache.delete(cache.keys().next().value);
      return image;
    }
    const createSurface = () => {
      const canvas = document.createElement("canvas");
      canvas.width = w; canvas.height = h;
      return { canvas, ctx: canvas.getContext("2d", { willReadFrequently: true }) };
    };
    const effects = plan.effects.filter(e => e.adapter === "composition");
    if (!plan.composition_frames || typeof plan.composition_frames !== "object") {
      throw new Error("composition source frames are unresolved");
    }
    const seekers = [];
    const createdPipelines = [];
    function destroyPipelines() {
      for (const pipeline of createdPipelines) {
        try { pipeline.destroy(); } catch (error) { console.warn("composition pipeline cleanup failed", error); }
      }
    }
    try {
    for (const effect of effects) {
      const params = effect.params;
      const output = createSurface();
      output.canvas.id = effect.id;
      output.canvas.className = "clip";
      Object.assign(output.canvas.dataset, {
        start: String(effect.range[0] / fps),
        duration: String((effect.range[1] - effect.range[0]) / fps), trackIndex: "26",
      });
      Object.assign(output.canvas.style, {
        position: "absolute", inset: "0", width: "100%", height: "100%", zIndex: "26",
      });
      document.getElementById("gqai-dom-layer").appendChild(output.canvas);
      let artifact, manifestUrl;
      if (params.matte_artifact_uri) {
        manifestUrl = new URL(params.matte_artifact_uri, document.baseURI);
        const response = await fetch(manifestUrl);
        if (!response.ok) throw new Error("cannot load composition matte manifest");
        artifact = await response.json();
        if (artifact.frames.length !== plan.project.duration_frames) throw new Error("incomplete composition matte");
      }
      const maskSurface = createSurface(), foreground = createSurface();
      const glows = new Map();
      const videoLayers = [], pipelineLayers = [];
      (function collect(layers) {
        for (const layer of layers) {
          if (layer.type === "video") videoLayers.push(layer);
          if (layer.type === "pipeline") pipelineLayers.push(layer);
          if (layer.type === "group") collect(layer.children || []);
        }
      })(params.layers);
      let preparedFrame = -1, sourceImages = new Map(), gray;
      const pipelineRuntimes = new Map(), pipelineImages = new Map();

      function videoFrame(layer, absoluteFrame, localFrame) {
        const sourceId = layer.source || "base_video";
        const mode = layer.source_mode || (sourceId === "base_video" ? "project" : "effect");
        return (layer.source_start_frame || 0) + (mode === "project" ? absoluteFrame : localFrame);
      }

      function sourceKey(sourceId, frame) {
        return `${sourceId}:${plan.composition_frames[sourceId]?.static ? 0 : frame}`;
      }

      async function sourceImage(sourceId, frame) {
        const descriptor = plan.composition_frames[sourceId];
        if (!descriptor) throw new Error(`composition source ${sourceId} is unresolved`);
        if (descriptor.static) frame = 0;
        if (frame < 0 || frame >= descriptor.frame_count) {
          throw new Error(`composition source ${sourceId} frame ${frame} is outside ${descriptor.frame_count}`);
        }
        const key = sourceKey(sourceId, frame);
        // Capture the map before awaiting. A later seek may prepare another
        // frame while this image is loading; it must not redirect this result
        // into that seek's map.
        const images = sourceImages;
        if (!images.has(key)) {
          const filename = String(frame).padStart(6, "0");
          images.set(key, await load(new URL(
            descriptor.template.replace("{frame}", filename), document.baseURI).href));
        }
        return images.get(key);
      }

      if (pipelineLayers.length && !globalThis.GQAIImagePipeline?.create) {
        throw new Error("image pipeline runtime was not loaded");
      }
      for (const layer of pipelineLayers) {
        const pipeline = await globalThis.GQAIImagePipeline.create(layer.pipeline, {
          width: w, height: h, fps,
          duration_frames: effect.range[1] - effect.range[0],
          loadSource: (node, absoluteFrame, localFrame) => sourceImage(
            node.source || "base_video", videoFrame(node, absoluteFrame, localFrame)),
        });
        pipelineRuntimes.set(layer.id, pipeline);
        createdPipelines.push(pipeline);
        registerPipeline(pipeline);
      }

      async function prepare(frame) {
        if (preparedFrame === frame) return;
        sourceImages = new Map();
        const localFrame = frame - effect.range[0];
        await Promise.all(videoLayers.map(layer => sourceImage(
          layer.source || "base_video", videoFrame(layer, frame, localFrame))));
        pipelineImages.clear();
        for (const layer of pipelineLayers) {
          pipelineImages.set(layer.id,
            await pipelineRuntimes.get(layer.id).render(frame, localFrame));
        }
        glows.clear();
        if (artifact) {
          const entry = artifact.frames[frame];
          if (!entry || entry.frame_index !== frame) throw new Error(`missing composition mask ${frame}`);
          const image = await load(new URL(entry.uri, manifestUrl).href);
          maskSurface.ctx.clearRect(0, 0, w, h);
          maskSurface.ctx.drawImage(image, 0, 0, w, h);
          const pixels = maskSurface.ctx.getImageData(0, 0, w, h);
          gray = new Uint8Array(w * h);
          for (let i = 0; i < gray.length; i++) {
            gray[i] = pixels.data[i * 4];
            pixels.data[i * 4 + 3] = gray[i];
          }
          maskSurface.ctx.putImageData(pixels, 0, 0);
          const ctx = foreground.ctx;
          ctx.clearRect(0, 0, w, h);
          ctx.globalCompositeOperation = "source-over";
          ctx.drawImage(await sourceImage("base_video", frame), 0, 0, w, h);
          ctx.globalCompositeOperation = "destination-in";
          ctx.drawImage(maskSurface.canvas, 0, 0);
          ctx.globalCompositeOperation = "source-over";
        }
        preparedFrame = frame;
      }

      function glowSurface(config) {
        const key = JSON.stringify(config);
        if (glows.has(key)) return glows.get(key);
        const surface = createSurface();
        const dilated = dilateGrayMask(gray, w, h, config.rim_width ?? 5);
        const pixels = surface.ctx.createImageData(w, h);
        const color = config.color || "#FFD447";
        const rgb = [1, 3, 5].map(i => parseInt(color.slice(i, i + 2), 16));
        for (let i = 0; i < gray.length; i++) {
          pixels.data.set(rgb, i * 4);
          pixels.data[i * 4 + 3] = Math.max(0, dilated[i] - gray[i]);
        }
        surface.ctx.putImageData(pixels, 0, 0);
        glows.set(key, surface.canvas);
        return surface.canvas;
      }

      function draw(layer, frame, absoluteFrame, inheritedFilter = "") {
        const ctx = output.ctx, s = state(layer, frame);
        if (s.opacity <= 0) return;
        ctx.save();
        ctx.globalAlpha *= s.opacity;
        if (layer.blend_mode) ctx.globalCompositeOperation = layer.blend_mode;
        const [ox, oy] = layer.origin || [0, 0];
        ctx.translate((s.x + ox) * w, (s.y + oy) * h);
        ctx.rotate(s.rotation * Math.PI / 180);
        ctx.scale(s.scale * s.scale_x, s.scale * s.scale_y);
        ctx.translate(-ox * w, -oy * h);
        if (layer.clip_rect) {
          const [cx, cy, cw, ch] = layer.clip_rect;
          ctx.beginPath();
          ctx.rect(cx * w, cy * h, cw * w, ch * h);
          ctx.clip();
        }
        const filter = `${inheritedFilter} brightness(${s.brightness}) saturate(${s.saturation}) contrast(${s.contrast}) blur(${s.blur}px)`;
        ctx.filter = filter;
        switch (layer.type) {
          case "group":
            for (const child of layer.children) draw(child, frame, absoluteFrame, filter);
            break;
          case "rect":
            ctx.fillStyle = layer.color || "#FFFFFF";
            ctx.beginPath();
            ctx.roundRect(0, 0, (layer.width ?? 1) * w, (layer.height ?? 1) * h, layer.radius ?? 0);
            ctx.fill();
            break;
          case "video":
            ctx.save();
            ctx.beginPath(); ctx.roundRect(0, 0, w, h, layer.radius ?? 0); ctx.clip();
            ctx.drawImage(sourceImages.get(sourceKey(layer.source || "base_video", videoFrame(layer, absoluteFrame, frame))), 0, 0, w, h);
            ctx.restore();
            if (layer.border_width) {
              ctx.strokeStyle = layer.border_color || "#FFFFFF";
              ctx.lineWidth = layer.border_width;
              const half = layer.border_width / 2;
              ctx.beginPath(); ctx.roundRect(half, half, w - layer.border_width, h - layer.border_width, layer.radius ?? 0);
              ctx.stroke();
            }
            break;
          case "pipeline": {
            const image = pipelineImages.get(layer.id);
            if (!image) throw new Error(`pipeline layer ${layer.id} was not prepared`);
            ctx.drawImage(image, 0, 0, w, h);
            break;
          }
          case "person":
            if (!artifact) throw new Error("person layer has no matte");
            if (layer.glow) {
              const rim = glowSurface(layer.glow);
              ctx.save();
              ctx.globalAlpha *= layer.glow.strength ?? 1;
              ctx.filter = `${filter} blur(${layer.glow.blur ?? 20}px)`;
              ctx.drawImage(rim, 0, 0);
              ctx.filter = filter;
              ctx.drawImage(rim, 0, 0);
              ctx.restore();
            }
            ctx.drawImage(foreground.canvas, 0, 0);
            break;
          case "text": {
            const size = layer.font_size ?? 48;
            ctx.font = `900 ${size}px "Microsoft YaHei", sans-serif`;
            ctx.textBaseline = "top"; ctx.textAlign = layer.align || "left";
            ctx.fillStyle = layer.color || "#FFFFFF";
            ctx.strokeStyle = layer.stroke_color || "#101827";
            ctx.lineWidth = layer.stroke_width ?? 0; ctx.lineJoin = "round";
            layer.text.split("\n").forEach((line, i) => {
              if (ctx.lineWidth > 0 && layer.stroke_width) ctx.strokeText(line, 0, i * size * 1.22);
              ctx.fillText(line, 0, i * size * 1.22);
            });
            break;
          }
          default: throw new Error(`unknown composition layer ${layer.type}`);
        }
        ctx.restore();
      }

      // HyperFrames can request adjacent frames before the prior async image
      // preparation has settled. Serialize each effect's prepare+draw unit so
      // shared Canvas surfaces can never be replaced mid-frame.
      let renderQueue = Promise.resolve(), wasActive = false;
      seekers.push(time => {
        const task = renderQueue.then(async () => {
          const frame = Math.floor(time * fps + 1e-6);
          const active = frame >= effect.range[0] && frame < effect.range[1];
          output.canvas.style.display = active ? "block" : "none";
          if (!active) {
            if (wasActive) {
              preparedFrame = -1;
              pipelineImages.clear(); sourceImages.clear(); glows.clear();
              await Promise.all(Array.from(pipelineRuntimes.values(), pipeline => pipeline.release()));
              wasActive = false;
            }
            return;
          }
          wasActive = true;
          await prepare(frame);
          output.ctx.clearRect(0, 0, w, h);
          output.ctx.fillStyle = params.background;
          output.ctx.fillRect(0, 0, w, h);
          for (const layer of params.layers) draw(layer, frame - effect.range[0], frame);
          output.canvas.dataset.sourceFrame = String(frame);
          output.canvas.dataset.localFrame = String(frame - effect.range[0]);
        });
        renderQueue = task.catch(() => {});
        return task;
      });
    }
    await document.fonts.ready;
    if (createdPipelines.length) globalThis.addEventListener?.("pagehide", destroyPipelines, { once: true });
    return seekers;
    } catch (error) {
      destroyPipelines();
      throw error;
    }
  }
  globalThis.GQAIComposition = { sample, state, initialize };
})();
