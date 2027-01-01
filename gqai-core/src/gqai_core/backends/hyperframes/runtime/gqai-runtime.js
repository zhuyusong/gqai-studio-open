(() => {
  "use strict";

  const planNode = document.getElementById("gqai-plan");
  const plan = JSON.parse(planNode.textContent);
  const fps = Number(plan.project.fps);
  const width = Number(plan.project.width);
  const height = Number(plan.project.height);
  const effects = plan.effects || [];
  const animeInstances = (window.__hfAnime = window.__hfAnime || []);
  const seekers = [];
  const imagePipelineRunners = new Set();

  function registerImagePipeline(pipeline) {
    imagePipelineRunners.add(pipeline);
    return pipeline;
  }

  function destroyImagePipelines() {
    for (const pipeline of imagePipelineRunners) {
      try { pipeline.destroy(); } catch (error) { console.warn("image pipeline cleanup failed", error); }
    }
    imagePipelineRunners.clear();
  }
  window.addEventListener("pagehide", destroyImagePipelines, { once: true });

  const clamp = (value, low, high) => Math.max(low, Math.min(high, value));
  const frameTime = (frame) => Number(frame) / fps;
  const localProgress = (effect, time) => {
    const start = frameTime(effect.range[0]);
    const end = frameTime(effect.range[1]);
    return clamp((time - start) / Math.max(1 / fps, end - start), 0, 1);
  };
  const isActive = (effect, time) => {
    const frame = Math.floor(time * fps + 1e-6);
    return frame >= effect.range[0] && frame < effect.range[1];
  };
  const colorCss = (value, fallback = "rgba(255,255,255,1)") => {
    if (!Array.isArray(value) || value.length < 3) return fallback;
    const channels = value.slice(0, 3).map((part) =>
      Math.round(clamp(Number(part), 0, 1) * 255),
    );
    const alpha = value.length > 3 ? clamp(Number(value[3]), 0, 1) : 1;
    return `rgba(${channels[0]},${channels[1]},${channels[2]},${alpha})`;
  };
  const effectText = (effect) => {
    const params = effect.params || {};
    if (params.text) return String(params.text);
    if (params.title) return String(params.title);
    if (Array.isArray(params.items)) return params.items.map(String).join("\n");
    if (Array.isArray(params.layers)) {
      const values = params.layers
        .filter((layer) => layer && layer.type === "text" && layer.content)
        .map((layer) => String(layer.content));
      if (values.length) return values.join("\n");
    }
    return effect.effect_id;
  };
  const setClipMetadata = (element, effect, track) => {
    const start = frameTime(effect.range[0]);
    const duration = frameTime(effect.range[1] - effect.range[0]);
    element.classList.add("clip");
    element.dataset.start = String(start);
    element.dataset.duration = String(duration);
    element.dataset.trackIndex = String(track);
  };

  function initAnime() {
    const animeApi = window.anime;
    if (!animeApi || typeof animeApi.animate !== "function") {
      throw new Error("Anime.js 4 runtime was not loaded");
    }
    const host = document.getElementById("gqai-dom-layer");
    for (const effect of effects.filter((item) => item.adapter === "animation")) {
      const params = effect.params || {};
      const element = document.createElement("div");
      element.id = effect.id;
      element.textContent = effectText(effect);
      setClipMetadata(element, effect, 20);
      const position = params.position_norm || params.position || [0.5, 0.5];
      const normalized = Number(position[0]) <= 1 && Number(position[1]) <= 1;
      const x = normalized ? Number(position[0]) * width : Number(position[0]);
      const y = normalized ? Number(position[1]) * height : Number(position[1]);
      Object.assign(element.style, {
        position: "absolute",
        left: `${x}px`,
        top: `${y}px`,
        transform: "translate(-50%, -50%)",
        whiteSpace: "pre-line",
        textAlign: "center",
        color: colorCss(params.fill),
        background: colorCss(params.background, "transparent"),
        padding: "0.08em 0.18em",
        borderRadius: "0.18em",
        fontFamily: "Microsoft YaHei, sans-serif",
        fontWeight: "800",
        fontSize: `${Number(params.font_size || Math.round(width * 0.07))}px`,
        lineHeight: "1.12",
        textShadow: "0 3px 12px rgba(0,0,0,.85)",
        zIndex: "20",
      });
      host.appendChild(element);
      const startMs = frameTime(effect.range[0]) * 1000;
      const durationMs = Math.max(80, frameTime(effect.range[1] - effect.range[0]) * 280);
      const instance = animeApi.animate(element, {
        opacity: [0, 1],
        scale: [0.72, 1],
        translateY: [28, 0],
        delay: startMs,
        duration: durationMs,
        ease: "outBack(1.45)",
        autoplay: false,
      });
      animeInstances.push(instance);
    }
  }

  function initMimotype() {
    const host = document.getElementById("gqai-dom-layer");
    for (const effect of effects.filter((item) => item.adapter === "mimotype")) {
      const params = effect.params || {};
      const element = document.createElement("div");
      element.id = effect.id;
      element.className = "gqai-mimotype-text";
      setClipMetadata(element, effect, 21);
      const position = params.position_norm || [0.5, 0.45];
      Object.assign(element.style, {
        left: `${Number(position[0]) * width}px`,
        top: `${Number(position[1]) * height}px`,
        color: String(params.color || "#c8ff00"),
        fontSize: `${Number(params.font_size || 64)}px`,
        maxWidth: `${Number(params.max_width_px || width * 0.9)}px`,
        WebkitTextStroke: `${Number(params.stroke_width_px || 0)}px ${String(params.stroke_color || "#000000")}`,
        zIndex: "21",
      });
      // Keep the node in layout so its CSS Animation objects remain stable across
      // random-access frame seeks. Visibility does not tear down animations.
      element.style.display = "block";
      element.style.visibility = "hidden";
      host.appendChild(element);

      const animations = [];
      const effectDurationMs = frameTime(effect.range[1] - effect.range[0]) * 1000;
      const animationDurationMs = Math.min(
        Number(params.duration_ms),
        Math.max(1000 / fps, effectDurationMs * 0.5),
      );
      const visibleFloorMs = Math.min(
        animationDurationMs,
        Math.max(1000 / fps, animationDurationMs * 0.35),
      );
      let characterIndex = 0;
      for (const character of [...String(params.text)]) {
        if (character === "\n") {
          element.appendChild(document.createElement("br"));
          continue;
        }
        const span = document.createElement("span");
        span.className = "gqai-mimotype-char";
        span.textContent = character === " " ? "\u00a0" : character;
        span.style.animationName = `gqai-mimo-${params.animation}`;
        span.style.animationDuration = `${animationDurationMs}ms`;
        span.style.animationDelay = `${characterIndex * Number(params.stagger_ms)}ms`;
        span.style.animationIterationCount = params.loop ? "infinite" : "1";
        span.style.animationPlayState = "paused";
        element.appendChild(span);
        const animation = span.getAnimations()[0];
        if (!animation) throw new Error(`MiMoType animation did not initialize for ${effect.id}`);
        animation.pause();
        animations.push(animation);
        characterIndex += 1;
      }
      if (!animations.length) throw new Error(`MiMoType effect ${effect.id} contains no characters`);
      seekers.push((time) => {
        const active = isActive(effect, time);
        element.style.visibility = active ? "visible" : "hidden";
        const elapsedMs = Math.max(0, (Number(time) - frameTime(effect.range[0])) * 1000);
        const localMs = active ? Math.max(visibleFloorMs, elapsedMs) : 0;
        for (const animation of animations) {
          animation.currentTime = localMs;
          animation.pause();
        }
      });
    }
  }

  function initReferenceText() {
    const host = document.getElementById("gqai-dom-layer");
    for (const effect of effects.filter((item) => ["reference_text", "reference_decoration"].includes(item.adapter))) {
      const params = effect.params;
      const box = params.bbox_norm;
      const decorationNodes = (params.decorations || []).map((item) => {
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        svg.setAttribute("viewBox", "0 0 100 100");
        svg.setAttribute("preserveAspectRatio", "none");
        const b = item.bbox_norm;
        Object.assign(svg.style, {position: "absolute", left: `${b[0]*width}px`, top: `${b[1]*height}px`,
          width: `${(b[2]-b[0])*width}px`, height: `${(b[3]-b[1])*height}px`,
          opacity: "0", zIndex: "20", pointerEvents: "none", transformOrigin: "50% 50%"});
        svg.dataset.decorationKind = item.kind;
        const shape = (tag, attributes) => {
          const node = document.createElementNS(svg.namespaceURI, tag);
          for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, String(value));
          svg.appendChild(node);
          return node;
        };
        const line = (x1,y1,x2,y2) => shape("line", {x1,y1,x2,y2,stroke:item.color,"stroke-width":2});
        if (item.kind === "ellipse") shape("ellipse", {cx:50,cy:50,rx:48,ry:44,fill:"none",stroke:item.color,"stroke-width":2});
        if (item.kind === "rays") for (let i=0;i<16;i++) {
          const angle=i*Math.PI/8;
          line(50+Math.cos(angle)*28,50+Math.sin(angle)*28,50+Math.cos(angle)*48,50+Math.sin(angle)*48);
        }
        if (item.kind === "speed-lines") for (let i=0;i<4;i++) {
          shape("path", {d:`M ${i*23} 10 L ${i*23+15} 50 L ${i*23} 90`,fill:"none",stroke:item.color,"stroke-width":4});
        }
        if (item.kind === "sparkles") for (const [x,y] of [[10,20],[80,12],[90,80],[20,85]]) {
          shape("path", {d:`M ${x} ${y-8} L ${x+2} ${y-2} L ${x+8} ${y} L ${x+2} ${y+2} L ${x} ${y+8} L ${x-2} ${y+2} L ${x-8} ${y} L ${x-2} ${y-2} Z`,fill:item.color});
        }
        if (item.kind === "flame") {
          shape("path", {d:"M50 2 C62 23 86 38 86 65 C86 91 70 99 50 99 C26 99 12 86 14 64 C16 45 35 38 31 15 C43 25 48 35 50 2 Z",fill:item.color,stroke:"#ff3b18","stroke-width":3});
          shape("path", {d:"M51 34 C58 48 70 56 68 72 C67 86 58 92 48 91 C35 90 29 82 31 70 C33 60 43 55 41 45 C47 51 49 57 51 34 Z",fill:"#ffd84a"});
        }
        if (item.kind === "waveform") shape("polyline", {points:"0,50 8,50 13,40 18,70 24,15 30,85 36,42 42,55 48,50 55,50 61,34 67,66 73,24 79,76 86,43 92,50 100,50",fill:"none",stroke:item.color,"stroke-width":3});
        if (item.kind === "box") shape("rect", {x:2,y:2,width:96,height:96,rx:8,fill:"none",stroke:item.color,"stroke-width":4});
        if (item.kind === "dim") shape("rect", {x:0,y:0,width:100,height:100,fill:item.color});
        if (item.kind === "badge") {
          shape("rect", {x:2,y:2,width:96,height:96,rx:15,fill:item.color});
          const label = shape("text", {x:50,y:66,"text-anchor":"middle",fill:"#111111","font-size":48});
          label.textContent = item.label || "";
        }
        host.appendChild(svg);
        return {node: svg, kind: item.kind, opacity: Number(item.opacity ?? 1)};
      });
      const element = document.createElement("div");
      element.id = effect.id;
      element.className = "gqai-reference-text";
      setClipMetadata(element, effect, 22);
      Object.assign(element.style, {
        left: `${Number(box[0]) * width}px`,
        top: `${Number(box[1]) * height}px`,
        width: `${Number(box[2] - box[0]) * width}px`,
        height: `${Number(box[3] - box[1]) * height}px`,
        fontSize: `${Number(params.font_size)}px`,
        zIndex: "22",
      });
      const glyphPreset = params.text_animation_preset || "none";
      const glyphNodes = [];
      const styledRuns = glyphPreset === "none" ? params.runs : params.runs.flatMap(
        run => Array.from(run.text, text => ({...run, text})));
      element.style.perspective = "800px";
      for (const run of styledRuns) {
        const span = document.createElement("span");
        span.textContent = run.text;
        span.style.color = run.fill;
        span.style.WebkitTextStroke = `${Number(run.stroke_width_px)}px ${run.stroke_color}`;
        span.style.paintOrder = "stroke fill";
        if (params.gradient) {
          // A transparent text fill lets the stroke and inherited black shadow
          // paint over a background-clipped gradient. Keep the outline behind
          // a separate, shadow-free fill layer so bright glyph interiors survive.
          span.style.position = "relative";
          span.style.display = "inline-block";
          const fill = document.createElement("span");
          fill.className = "gqai-reference-gradient-fill";
          fill.textContent = run.text;
          fill.setAttribute("aria-hidden", "true");
          Object.assign(fill.style, {
            position: "absolute", inset: "0", pointerEvents: "none",
            backgroundImage: `linear-gradient(${params.gradient.angle_deg}deg, ${params.gradient.colors.join(",")})`,
            backgroundClip: "text", WebkitBackgroundClip: "text",
            WebkitTextFillColor: "transparent", WebkitTextStroke: "0px transparent",
            textShadow: "none",
          });
          span.appendChild(fill);
        }
        if (params.glow) {
          span.style.filter = `drop-shadow(0 0 ${params.glow.blur_px}px ${params.glow.color})`;
        }
        element.appendChild(span);
        if (glyphPreset !== "none") {
          span.style.display = "inline-block";
          span.style.transformOrigin = "50% 80%";
          glyphNodes.push({node: span, baseFilter: span.style.filter || ""});
        }
      }
      host.appendChild(element);
      seekers.push((time) => {
        const active = isActive(effect, time);
        element.style.visibility = active ? "visible" : "hidden";
        const elapsed = Math.max(0, (Number(time) - frameTime(effect.range[0])) * 1000)
          + Number(params.elapsed_offset_ms || 0);
        const progress = params.duration_ms ? Math.min(1, elapsed / params.duration_ms) : 1;
        // Entire preset finishes within duration_ms, including the stagger.
        // No wall-clock timers: out-of-order render seeks are deterministic.
        const step = glyphNodes.length > 1 ? params.duration_ms * .35 / (glyphNodes.length - 1) : 0;
        const glyphDuration = params.duration_ms - step * Math.max(0, glyphNodes.length - 1);
        glyphNodes.forEach(({node, baseFilter}, index) => {
          const p = Math.max(0, Math.min(1, (elapsed - step * index) / glyphDuration));
          const eased = 1 - (1 - p) ** 3;
          let movement = "";
          node.style.opacity = String(Math.min(1, p * 4));
          node.style.filter = baseFilter;
          if (glyphPreset === "bounce-in") {
            const scale = p < .75 ? .65 + .45 * p / .75 : 1.1 - .1 * (p - .75) / .25;
            movement = `translateY(${(1-eased)*params.font_size*.45}px) scale(${scale})`;
          } else if (glyphPreset === "flip-in") {
            movement = `rotateX(${(1-eased)*90}deg)`;
          } else if (glyphPreset === "blur-reveal") {
            node.style.filter = `${baseFilter} blur(${(1-eased)*6}px)`;
          } else if (glyphPreset === "wave-in") {
            movement = `translateY(${Math.sin(p*Math.PI)*params.font_size*.28}px)`;
          }
          node.style.transform = movement;
        });
        for (const decoration of decorationNodes) {
          const node = decoration.node;
          node.style.visibility = active ? "visible" : "hidden";
          if (!active) continue;
          const entrance = Math.min(1, elapsed / 260);
          const pulse = Math.sin(elapsed / 95) * 0.045;
          let scale = 1;
          let transform = "";
          if (decoration.kind === "rays") {
            scale = entrance < .72 ? .25 + 1.18 * entrance : 1.10 - .10 * ((entrance - .72) / .28);
            transform = `scale(${scale}) rotate(${elapsed * .018}deg)`;
          } else if (decoration.kind === "speed-lines") {
            transform = `translateX(${(1 - entrance) * -.12 * width}px) scaleX(${.35 + .65 * entrance})`;
          } else if (decoration.kind === "sparkles") {
            transform = `scale(${.35 + .65 * entrance + pulse}) rotate(${elapsed * .025}deg)`;
          } else if (decoration.kind === "flame") {
            const flicker = Math.sin(elapsed / 62) * .035;
            transform = `translateY(${(1 - entrance) * .035 * height}px) scale(${.72 + .28 * entrance + flicker}, ${.58 + .42 * entrance - flicker})`;
          } else if (decoration.kind === "waveform") {
            transform = `scale(${.45 + .55 * entrance}, ${.75 + entrance * .25 + pulse * 2})`;
          } else if (["badge", "box", "ellipse"].includes(decoration.kind)) {
            scale = entrance < .72 ? .7 + .43 * entrance : 1.01 - .01 * ((entrance - .72) / .28);
            transform = `scale(${scale})`;
          }
          node.style.transform = transform;
          node.style.opacity = String(decoration.opacity * Math.min(1, elapsed / 120));
        }
        if (!active) return;
        let movement = "";
        element.style.opacity = "1";
        element.style.clipPath = "none";
        if (params.animation === "slide-left") {
          movement = `translateX(${(1 - progress) * 0.35 * width}px)`;
        } else if (params.animation === "slide-up") {
          movement = `translateY(${(1 - progress) * 0.07 * height}px)`;
        } else if (params.animation === "fade-in") {
          element.style.opacity = String(progress);
        } else if (params.animation === "fade-scale") {
          movement = `scale(${.85 + .15 * progress})`;
          element.style.opacity = String(progress);
        } else if (params.animation === "pop") {
          movement = `scale(${progress < .7 ? .7 + .4 * progress / .7 : 1.1 - .1 * (progress - .7) / .3})`;
        } else if (params.animation === "wipe-right") {
          element.style.clipPath = `inset(0 ${(1-progress)*100}% 0 0)`;
        }
        element.style.transform = `${movement} rotate(${params.rotation_deg || 0}deg) skewX(${params.skew_deg || 0}deg)`;
      });
    }
  }

  function initReferenceScenes() {
    const sceneEffects = effects.filter((item) => item.adapter === "reference_scene");
    if (!sceneEffects.length) return;
    const host = document.getElementById("gqai-dom-layer");
    const baseVideo = document.getElementById("gqai-base-video");
    const subjectVideo = document.getElementById("gqai-subject-video");
    const entries = [];

    for (const effect of sceneEffects) {
      const params = effect.params || {};
      const overlay = document.createElement("div");
      overlay.id = effect.id;
      overlay.className = "gqai-scene-overlay";
      overlay.dataset.preset = params.preset;
      setClipMetadata(overlay, effect, 26);
      overlay.style.setProperty("--scene-accent", String(params.accent || "#ef6f91"));
      overlay.style.setProperty("--scene-outline", String(params.outline || "#fff8f4"));
      if (params.font_family) {
        overlay.style.fontFamily = `"${String(params.font_family)}", "GQAI New Youth", system-ui, sans-serif`;
      }

      const caption = document.createElement("div");
      caption.className = "gqai-scene-caption";
      if (params.preset === "diet-cutout") caption.classList.add("gqai-scene-caption--top");
      const featherLayers = [];
      String(params.text || "").split("\n").forEach((line, index) => {
        const span = document.createElement("span");
        span.className = "gqai-scene-line";
        if (params.animation === "snow-drift") {
          Array.from(line).forEach((glyph, glyphIndex) => {
            const glyphSpan = document.createElement("span");
            glyphSpan.className = "gqai-scene-snow-glyph";
            glyphSpan.dataset.glyph = glyph;
            glyphSpan.style.setProperty("--snow-x", `${((glyphIndex % 5) - 2) * 0.11}em`);
            glyphSpan.style.setProperty("--snow-r", `${((glyphIndex % 3) - 1) * 5}deg`);
            glyphSpan.style.animationDelay = `${90 + index * 160 + glyphIndex * 62}ms`;
            glyphSpan.style.animationPlayState = "paused";
            glyphSpan.textContent = glyph;
            span.appendChild(glyphSpan);
          });
        } else {
          span.classList.add("gqai-scene-feather-wipe");
          const delayMs = 150 + index * 120;
          const delay = `${delayMs}ms`;
          const solid = document.createElement("span");
          solid.className = "gqai-scene-feather-solid";
          solid.style.animationDelay = delay;
          solid.style.animationPlayState = "paused";
          solid.textContent = line;
          const softEdge = document.createElement("span");
          softEdge.className = "gqai-scene-feather-soft-edge";
          softEdge.style.animationDelay = delay;
          softEdge.style.animationPlayState = "paused";
          softEdge.textContent = line;
          span.append(solid, softEdge);
          featherLayers.push({ solid, softEdge, delayMs });
        }
        caption.appendChild(span);
      });
      overlay.appendChild(caption);

      if (params.particles) {
        const random = seededRandom(31027 + effect.range[0]);
        const count = params.particles === "autumn-leaves" ? 18 : 24;
        for (let index = 0; index < count; index += 1) {
          const particle = document.createElement("span");
          const isLeaf = params.particles === "autumn-leaves";
          particle.className = `gqai-scene-particle ${isLeaf ? "gqai-scene-particle--leaf" : "gqai-scene-particle--heart"}`;
          particle.textContent = isLeaf ? (index % 2 ? "🍂" : "◆") : (index % 3 ? "♡" : "✦");
          particle.style.setProperty("--x", `${Math.round(random() * 100)}%`);
          particle.style.setProperty("--size", `${Math.round(15 + random() * 25)}px`);
          particle.style.setProperty("--drift", `${Math.round((random() - 0.5) * 38)}vw`);
          particle.style.setProperty("--duration", `${(2.8 + random() * 2).toFixed(3)}s`);
          particle.style.setProperty("--delay", `${(-random() * 4.5).toFixed(3)}s`);
          if (!isLeaf) {
            particle.style.setProperty(
              "--particle-color",
              index % 2 ? "#ff9fbd" : "#fff4bd",
            );
          }
          overlay.appendChild(particle);
        }
      }

      if (params.preset === "diet-cutout") {
        const vignette = document.createElement("div");
        vignette.className = "gqai-scene-cold-vignette";
        overlay.appendChild(vignette);
      }

      host.appendChild(overlay);
      void overlay.offsetWidth;
      const animations = overlay.getAnimations({ subtree: true });
      if (!animations.length && !featherLayers.length) {
        throw new Error(`reference scene ${effect.id} initialized without animations`);
      }
      for (const animation of animations) animation.pause();
      entries.push({ effect, overlay, animations, featherLayers });
    }

    seekers.push((time) => {
      let active = null;
      for (const entry of entries) {
        const visible = isActive(entry.effect, time);
        entry.overlay.style.display = visible ? "block" : "none";
        if (!visible) continue;
        active = entry;
        const localMs = Math.max(
          0,
          (Number(time) - frameTime(entry.effect.range[0])) * 1000,
        );
        for (const animation of entry.animations) {
          animation.currentTime = localMs;
          animation.pause();
        }
        for (const layer of entry.featherLayers) {
          const raw = clamp((localMs - layer.delayMs) / 1150, 0, 1);
          const progress = raw * raw * (3 - 2 * raw);
          const solidInset = (1 - progress) * 100;
          const softInset = Math.max(0, solidInset - 11);
          layer.solid.style.opacity = raw > 0 ? "1" : "0";
          layer.solid.style.clipPath = `inset(0 ${solidInset.toFixed(3)}% 0 0)`;
          layer.softEdge.style.clipPath = `inset(0 ${softInset.toFixed(3)}% 0 0)`;
          layer.softEdge.style.opacity = raw > 0 && raw < 1
            ? String(Math.sin(raw * Math.PI) * 0.72)
            : "0";
        }
      }

      const isCutout = active && active.effect.params.preset === "diet-cutout";
      if (isCutout) {
        const progress = localProgress(active.effect, time);
        baseVideo.style.transform = `scale(${(1.12 - progress * 0.16).toFixed(5)})`;
        baseVideo.style.filter = "saturate(.58) brightness(.82) contrast(1.12) hue-rotate(8deg)";
        subjectVideo.style.display = "block";
        subjectVideo.style.transform = `scale(${(1.035 - progress * 0.02).toFixed(5)})`;
      } else {
        baseVideo.style.transform = "";
        baseVideo.style.filter = "";
        subjectVideo.style.display = "none";
        subjectVideo.style.transform = "";
      }
    });
  }

  async function initFaceTrackedHearts() {
    const trackedEffects = effects.filter((item) => item.adapter === "vision_track");
    if (!trackedEffects.length) return;
    const host = document.getElementById("gqai-dom-layer");
    const assets = new Map();
    for (const effect of trackedEffects) {
      const params = effect.params || {};
      let tracks = assets.get(params.tracks_asset_uri);
      if (!tracks) {
        const response = await fetch(params.tracks_asset_uri);
        if (!response.ok) throw new Error(`could not load vision tracks: ${response.status}`);
        tracks = await response.json();
        if (tracks.schema !== "aperture-vision-tracks-1.0") {
          throw new Error(`unsupported vision track schema for ${effect.id}`);
        }
        assets.set(params.tracks_asset_uri, tracks);
      }
      const track = (tracks.tracks || []).find((item) => item.track_id === params.track_id);
      if (!track) throw new Error(`vision track ${params.track_id} is absent for ${effect.id}`);
      const element = document.createElement("div");
      element.id = effect.id;
      element.className = "gqai-face-heart";
      element.textContent = "♥";
      setClipMetadata(element, effect, 25);
      Object.assign(element.style, {
        position: "absolute",
        right: "auto",
        bottom: "auto",
        width: "1em",
        height: "1em",
        color: String(params.color || "#ff477e"),
        lineHeight: "1",
        textAlign: "center",
        transformOrigin: "50% 50%",
        filter: "drop-shadow(0 0.08em 0.08em rgba(80,0,25,.38))",
        zIndex: "25",
        willChange: "left, top, transform, font-size, opacity",
      });
      host.appendChild(element);
      const samples = new Map((track.samples || []).map((sample) => [sample.frame_index, sample]));
      seekers.push((time) => {
        const frame = Math.floor(Number(time) * fps + 1e-6);
        const sample = samples.get(frame);
        const trajectory = sample && sample.trajectory;
        if (!isActive(effect, time) || !trajectory || trajectory.status === "missing" || !trajectory.geometry) {
          element.style.display = "none";
          return;
        }
        const geometry = trajectory.geometry;
        const bbox = geometry.bbox_norm;
        const landmarks = geometry.landmarks_norm || {};
        const anchor = params.anchor_landmark === "bbox_center"
          ? [bbox[0] + bbox[2] / 2, bbox[1] + bbox[3] / 2]
          : (landmarks[params.anchor_landmark] || [bbox[0] + bbox[2] / 2, bbox[1] + bbox[3] / 2]);
        const offset = params.offset_bbox || [0, -0.18];
        const x = (Number(anchor[0]) + Number(offset[0]) * Number(bbox[2])) * width;
        const y = (Number(anchor[1]) + Number(offset[1]) * Number(bbox[3])) * height;
        const size = Math.max(8, Number(bbox[2]) * width * Number(params.size_bbox_ratio || 0.42));
        const rotation = geometry.head_rotation_deg || {};
        const angle = Number(rotation.roll || 0) * Number(params.roll_gain || 0)
          + Number(rotation.yaw || 0) * Number(params.yaw_gain || 0);
        const lowConfidence = sample.measurement && sample.measurement.status === "low_confidence";
        const baseOpacity = clamp(Number(trajectory.confidence || 0), 0.15, 1);
        element.style.display = "block";
        element.style.left = `${x}px`;
        element.style.top = `${y}px`;
        element.style.fontSize = `${size}px`;
        element.style.transform = `translate(-50%, -50%) rotate(${angle}deg)`;
        element.style.opacity = String(lowConfidence
          ? Math.min(baseOpacity, Number(params.low_confidence_opacity || 0.3))
          : baseOpacity);
        element.dataset.measurementStatus = sample.measurement ? sample.measurement.status : "missing";
        element.dataset.trajectoryStatus = trajectory.status;
      });
    }
  }

  function dilateGrayMask(source, maskWidth, maskHeight, radius) {
    const size = Math.max(1, Math.round(radius));
    const horizontal = new Uint8Array(source.length);
    const output = new Uint8Array(source.length);
    const rowQueue = new Int32Array(maskWidth);
    for (let y = 0; y < maskHeight; y += 1) {
      let head = 0;
      let tail = 0;
      for (let x = 0; x < maskWidth + size; x += 1) {
        const addX = x;
        if (addX < maskWidth) {
          const value = source[y * maskWidth + addX];
          while (tail > head && source[y * maskWidth + rowQueue[tail - 1]] <= value) tail -= 1;
          rowQueue[tail] = addX;
          tail += 1;
        }
        const removeBefore = x - size * 2;
        while (tail > head && rowQueue[head] < removeBefore) head += 1;
        const writeX = x - size;
        if (writeX >= 0 && writeX < maskWidth) {
          horizontal[y * maskWidth + writeX] = source[y * maskWidth + rowQueue[head]];
        }
      }
    }
    const columnQueue = new Int32Array(maskHeight);
    for (let x = 0; x < maskWidth; x += 1) {
      let head = 0;
      let tail = 0;
      for (let y = 0; y < maskHeight + size; y += 1) {
        const addY = y;
        if (addY < maskHeight) {
          const value = horizontal[addY * maskWidth + x];
          while (tail > head && horizontal[columnQueue[tail - 1] * maskWidth + x] <= value) tail -= 1;
          columnQueue[tail] = addY;
          tail += 1;
        }
        const removeBefore = y - size * 2;
        while (tail > head && columnQueue[head] < removeBefore) head += 1;
        const writeY = y - size;
        if (writeY >= 0 && writeY < maskHeight) {
          output[writeY * maskWidth + x] = horizontal[columnQueue[head] * maskWidth + x];
        }
      }
    }
    return output;
  }

  function loadMaskImage(url, cache) {
    let pending = cache.get(url);
    if (!pending) {
      pending = new Promise((resolve, reject) => {
        const image = new Image();
        image.onload = () => resolve(image);
        image.onerror = () => reject(new Error(`could not load matte PNG ${url}`));
        image.src = url;
      });
      cache.set(url, pending);
    }
    return pending;
  }

  async function initObjectSelectionGlow() {
    const glowEffects = effects.filter((item) => item.adapter === "matte_glow");
    if (!glowEffects.length) return;
    const host = document.getElementById("gqai-dom-layer");
    const baseVideo = document.getElementById("gqai-base-video");
    const imageCache = new Map();
    for (const effect of glowEffects) {
      const params = effect.params || {};
      if (params.matte_resource_status !== "ready") {
        throw new Error(`matte resource is unresolved for ${effect.id}`);
      }
      const manifestUrl = new URL(params.matte_artifact_uri, document.baseURI);
      const response = await fetch(manifestUrl);
      if (!response.ok) throw new Error(`could not load matte artifact: ${response.status}`);
      const artifact = await response.json();
      if (artifact.schema !== "aperture-matte-artifact-0.1") {
        throw new Error(`unsupported matte artifact schema for ${effect.id}`);
      }
      if (!Array.isArray(artifact.frames) || artifact.frames.length !== Number(plan.project.duration_frames)) {
        throw new Error(`matte artifact is not frame-complete for ${effect.id}`);
      }
      const canvas = document.createElement("canvas");
      canvas.id = effect.id;
      canvas.width = width;
      canvas.height = height;
      setClipMetadata(canvas, effect, 23);
      Object.assign(canvas.style, {
        position: "absolute", inset: "0", width: "100%", height: "100%", zIndex: "23",
      });
      host.appendChild(canvas);
      const context = canvas.getContext("2d", { alpha: true });
      const maskCanvas = document.createElement("canvas");
      maskCanvas.width = width;
      maskCanvas.height = height;
      const maskContext = maskCanvas.getContext("2d", { willReadFrequently: true });
      const outlineCanvas = document.createElement("canvas");
      outlineCanvas.width = width;
      outlineCanvas.height = height;
      const outlineContext = outlineCanvas.getContext("2d");
      const foregroundCanvas = document.createElement("canvas");
      foregroundCanvas.width = width;
      foregroundCanvas.height = height;
      const foregroundContext = foregroundCanvas.getContext("2d", { alpha: true });
      const alphaCanvas = document.createElement("canvas");
      alphaCanvas.width = width;
      alphaCanvas.height = height;
      const alphaContext = alphaCanvas.getContext("2d");
      const color = String(params.color || "#66e7ff");
      const colorMatch = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(color);
      if (!colorMatch) throw new Error(`invalid glow color for ${effect.id}`);
      const colorChannels = colorMatch.slice(1).map((value) => parseInt(value, 16));

      seekers.push(async (time) => {
        const frameIndex = Math.floor(Number(time) * fps + 1e-6);
        if (!isActive(effect, time)) {
          canvas.style.display = "none";
          return;
        }
        const frame = artifact.frames[frameIndex];
        if (!frame || frame.frame_index !== frameIndex) {
          throw new Error(`missing matte frame ${frameIndex} for ${effect.id}`);
        }
        const imageUrl = new URL(frame.uri, manifestUrl).href;
        const image = await loadMaskImage(imageUrl, imageCache);
        maskContext.clearRect(0, 0, width, height);
        maskContext.drawImage(image, 0, 0, width, height);
        const pixels = maskContext.getImageData(0, 0, width, height).data;
        const mask = new Uint8Array(width * height);
        for (let index = 0; index < mask.length; index += 1) mask[index] = pixels[index * 4];

        // Required pipeline: Mask dilation -> outer contour -> Gaussian blur -> tint -> composite.
        const dilated = dilateGrayMask(mask, width, height, Number(params.rim_width_px || 5));
        const outlinePixels = outlineContext.createImageData(width, height);
        const alphaPixels = alphaContext.createImageData(width, height);
        for (let index = 0; index < mask.length; index += 1) {
          const alpha = Math.max(0, dilated[index] - mask[index]);
          outlinePixels.data[index * 4] = colorChannels[0];
          outlinePixels.data[index * 4 + 1] = colorChannels[1];
          outlinePixels.data[index * 4 + 2] = colorChannels[2];
          outlinePixels.data[index * 4 + 3] = alpha;
          alphaPixels.data[index * 4] = 255;
          alphaPixels.data[index * 4 + 1] = 255;
          alphaPixels.data[index * 4 + 2] = 255;
          alphaPixels.data[index * 4 + 3] = mask[index];
        }
        outlineContext.putImageData(outlinePixels, 0, 0);
        alphaContext.putImageData(alphaPixels, 0, 0);
        context.clearRect(0, 0, width, height);
        const opacity = Number(params.opacity ?? 1);
        const drawStrength = (filter, strength) => {
          const passes = Math.max(1, Math.ceil(Number(strength)));
          context.save();
          context.filter = filter;
          context.globalAlpha = opacity * Math.min(1, Number(strength) / passes);
          for (let pass = 0; pass < passes; pass += 1) context.drawImage(outlineCanvas, 0, 0);
          context.restore();
        };
        drawStrength(`blur(${Number(params.glow_radius_px ?? 24)}px)`, params.glow_strength ?? 1.4);
        drawStrength("none", params.rim_strength ?? 1);
        if (params.background_mode === "transparent") {
          const videoWidth = Number(baseVideo.videoWidth || width);
          const videoHeight = Number(baseVideo.videoHeight || height);
          const scale = Math.max(width / videoWidth, height / videoHeight);
          const drawWidth = videoWidth * scale;
          const drawHeight = videoHeight * scale;
          foregroundContext.clearRect(0, 0, width, height);
          foregroundContext.globalCompositeOperation = "source-over";
          foregroundContext.drawImage(
            baseVideo,
            (width - drawWidth) / 2,
            (height - drawHeight) / 2,
            drawWidth,
            drawHeight,
          );
          foregroundContext.globalCompositeOperation = "destination-in";
          foregroundContext.drawImage(alphaCanvas, 0, 0);
          foregroundContext.globalCompositeOperation = "source-over";
          context.drawImage(foregroundCanvas, 0, 0);
        }
        canvas.style.display = "block";
        canvas.dataset.pipeline = params.background_mode === "transparent"
          ? "matte-foreground>dilate>outer-contour>gaussian-blur>tint>alpha-composite"
          : "dilate>outer-contour>gaussian-blur>tint>composite";
        canvas.dataset.matteStatus = String(frame.status || "measured");
      });
    }
  }

  function fallbackLottieData() {
    return {
      v: "5.13.0", fr: fps, ip: 0, op: fps * 2, w: 256, h: 256, nm: "gqai-sticker", ddd: 0, assets: [],
      layers: [{
        ddd: 0, ind: 1, ty: 4, nm: "spark", sr: 1, ao: 0,
        ks: {
          o: { a: 0, k: 100 }, r: { a: 1, k: [
            { t: 0, s: [0], e: [360], i: { x: [0.67], y: [1] }, o: { x: [0.33], y: [0] } },
            { t: fps * 2 - 1, s: [360] },
          ] },
          p: { a: 0, k: [128, 128, 0] }, a: { a: 0, k: [0, 0, 0] }, s: { a: 0, k: [100, 100, 100] },
        },
        shapes: [{ ty: "gr", nm: "star-group", it: [
          { ty: "sr", sy: 1, d: 1, pt: { a: 0, k: 5 }, p: { a: 0, k: [0, 0] }, r: { a: 0, k: 0 }, or: { a: 0, k: 92 }, os: { a: 0, k: 0 }, ir: { a: 0, k: 36 }, is: { a: 0, k: 0 }, nm: "star" },
          { ty: "fl", c: { a: 0, k: [1, 0.78, 0.08, 1] }, o: { a: 0, k: 100 }, r: 1, nm: "fill" },
          { ty: "tr", p: { a: 0, k: [0, 0] }, a: { a: 0, k: [0, 0] }, s: { a: 0, k: [100, 100] }, r: { a: 0, k: 0 }, o: { a: 0, k: 100 }, sk: { a: 0, k: 0 }, sa: { a: 0, k: 0 }, nm: "transform" },
        ] }], ip: 0, op: fps * 2, st: 0, bm: 0,
      }],
    };
  }

  async function initLottie() {
    if (!window.lottie || typeof window.lottie.loadAnimation !== "function") {
      throw new Error("lottie-web runtime was not loaded");
    }
    const host = document.getElementById("gqai-lottie-layer");
    for (const effect of effects.filter((item) => item.adapter === "lottie")) {
      const params = effect.params || {};
      const element = document.createElement("div");
      element.id = effect.id;
      setClipMetadata(element, effect, 24);
      const position = params.position_norm || [0.78, 0.22];
      const size = params.size_norm || [0.22, 0.22];
      Object.assign(element.style, {
        position: "absolute",
        left: `${Number(position[0]) * width}px`,
        top: `${Number(position[1]) * height}px`,
        width: `${Number(size[0]) * width}px`,
        height: `${Number(size[1]) * height}px`,
        transform: "translate(-50%, -50%)",
        zIndex: "24",
        visibility: "hidden",
      });
      host.appendChild(element);
      const animation = window.lottie.loadAnimation({
        container: element,
        renderer: "svg",
        loop: false,
        autoplay: false,
        animationData: params.animation_data || fallbackLottieData(),
      });
      if (!animation.isLoaded) {
        await new Promise((resolve, reject) => {
          animation.addEventListener("DOMLoaded", resolve);
          animation.addEventListener("data_failed", () => reject(new Error("Lottie animation failed to load")));
        });
      }
      // HyperFrames also discovers the raw Lottie instance and seeks it using
      // the project clock. Correct it after those synchronous adapters finish.
      seekers.push((time) => {
        const active = isActive(effect, time);
        element.style.visibility = active ? "visible" : "hidden";
        const localFrame = clamp((time - frameTime(effect.range[0])) * animation.frameRate, 0, animation.totalFrames - 1);
        animation.goToAndStop(localFrame, true);
        animation.pause();
      });
    }
  }

  function seededRandom(seed) {
    let value = Number(seed) >>> 0;
    return () => {
      value += 0x6d2b79f5;
      let result = value;
      result = Math.imul(result ^ (result >>> 15), result | 1);
      result ^= result + Math.imul(result ^ (result >>> 7), result | 61);
      return ((result ^ (result >>> 14)) >>> 0) / 4294967296;
    };
  }

  function particleOptions(preset, count) {
    const values = {
      snow: { color: ["#ffffff", "#bde7ff"], shape: "circle", size: { min: 2, max: 7 } },
      hearts: { color: ["#ff477e", "#ff85a1"], shape: "heart", size: { min: 8, max: 18 } },
      sparkle: { color: ["#ffffff", "#ffd43b", "#8cecff"], shape: "star", size: { min: 3, max: 10 } },
      confetti: { color: ["#ff4d6d", "#ffd43b", "#4cc9f0", "#80ed99"], shape: "square", size: { min: 4, max: 12 } },
    };
    const selected = values[preset] || values.sparkle;
    return {
      fullScreen: { enable: false },
      fpsLimit: fps,
      detectRetina: false,
      particles: {
        number: { value: Number(count || 48), density: { enable: false } },
        paint: { fill: { color: { value: selected.color }, opacity: { min: 0.45, max: 0.95 } } },
        shape: { type: selected.shape },
        size: { value: selected.size },
        move: { enable: false },
      },
      interactivity: { events: { onClick: { enable: false }, onHover: { enable: false } } },
      pauseOnBlur: false,
      pauseOnOutsideViewport: false,
    };
  }

  async function initParticles() {
    if (!window.tsParticles || typeof window.tsParticles.load !== "function") {
      throw new Error("tsParticles runtime was not loaded");
    }
    if (effects.some((item) => item.adapter === "particles")) {
      if (typeof window.loadFull !== "function") throw new Error("tsParticles full plugin loader was not loaded");
      await window.loadFull(window.tsParticles);
    }
    const host = document.getElementById("gqai-particles-layer");
    for (const effect of effects.filter((item) => item.adapter === "particles")) {
      const element = document.createElement("div");
      element.id = effect.id;
      setClipMetadata(element, effect, 22);
      Object.assign(element.style, { position: "absolute", inset: "0", display: "block", visibility: "hidden", zIndex: "22" });
      host.appendChild(element);
      const randomApi = window.__tsParticlesInternals?.engine;
      if (typeof randomApi?.setRandom !== "function" || typeof randomApi?.getRandomFn !== "function") {
        throw new Error("tsParticles seeded random API was not loaded");
      }
      const originalRandom = randomApi.getRandomFn();
      let container;
      try {
        randomApi.setRandom(seededRandom(effect.params.seed));
        container = await window.tsParticles.load({
          id: effect.id,
          options: particleOptions(effect.params.preset, effect.params.count),
        });
      } finally {
        randomApi.setRandom(originalRandom);
      }
      container.pause();
      const originals = container.particles.filter(() => true).map((particle, index) => ({
        particle, x: particle.position.x, y: particle.position.y, index,
      }));
      seekers.push((time) => {
        const active = isActive(effect, time);
        // Hiding layout resizes the OffscreenCanvas to zero in tsParticles 4.
        element.style.visibility = active ? "visible" : "hidden";
        if (!active) return;
        const seconds = Math.max(0, time - effect.range[0] / fps);
        for (const item of originals) {
          item.particle.position.x = item.x + Math.sin(seconds * 1.4 + item.index) * 22;
          item.particle.position.y = ((item.y + seconds * (22 + item.index % 7 * 9)) % (height + 40)) - 20;
        }
        // drawParticles runs boundary updaters even with a zero delta, which can
        // randomly warp particles. The frame clock owns position and drawing.
        container.canvas.render.clear();
        for (const item of originals) container.canvas.render.drawParticle(item.particle, {value: 0, factor: 0});
      });
    }
  }

  async function pipelineSourceImage(node, absoluteFrame, localFrame, cache) {
    const source = node.source || "base_video";
    const descriptor = plan.composition_frames?.[source];
    if (!descriptor) throw new Error(`image pipeline source ${source} is unresolved`);
    const mode = node.source_mode || (source === "base_video" ? "project" : "effect");
    const frame = descriptor.static ? 0 : (node.source_start_frame || 0)
      + (mode === "project" ? absoluteFrame : localFrame);
    if (!Number.isInteger(frame) || frame < 0 || frame >= descriptor.frame_count) {
      throw new Error(`image pipeline source ${source} frame ${frame} is outside ${descriptor.frame_count}`);
    }
    const url = new URL(descriptor.template.replace("{frame}", String(frame).padStart(6, "0")), document.baseURI).href;
    const image = await loadMaskImage(url, cache);
    while (cache.size > 8) cache.delete(cache.keys().next().value);
    return image;
  }

  function pipelineOutput(effect, track) {
    const canvas = document.createElement("canvas");
    canvas.width = width; canvas.height = height;
    canvas.id = effect.id;
    setClipMetadata(canvas, effect, track);
    Object.assign(canvas.style, {
      position: "absolute", inset: "0", width: "100%", height: "100%", zIndex: String(track),
    });
    return canvas;
  }

  function requireImagePipeline() {
    if (typeof window.GQAIImagePipeline?.create !== "function") {
      throw new Error("image pipeline runtime was not loaded");
    }
  }

  async function initImagePipelines() {
    const pipelineEffects = effects.filter(item => ["image_pipeline", "transitions"].includes(item.adapter));
    if (!pipelineEffects.length) return;
    requireImagePipeline();
    const host = document.getElementById("gqai-dom-layer");
    for (const effect of pipelineEffects) {
      const cache = new Map();
      const pipeline = registerImagePipeline(await window.GQAIImagePipeline.create(
        effect.adapter === "image_pipeline" ? effect.params : effect.params.pipeline, {
          width, height, fps, duration_frames: effect.range[1] - effect.range[0],
          loadSource: (node, absoluteFrame, localFrame) => pipelineSourceImage(node, absoluteFrame, localFrame, cache),
        }));
      const canvas = pipelineOutput(effect, 25);
      const context = canvas.getContext("2d");
      host.appendChild(canvas);
      let renderQueue = Promise.resolve(), wasActive = false;
      seekers.push(time => {
        const task = renderQueue.then(async () => {
          const active = isActive(effect, time);
          canvas.style.display = active ? "block" : "none";
          if (!active) {
            if (wasActive) {
              await pipeline.release();
              cache.clear(); wasActive = false;
            }
            return;
          }
          wasActive = true;
          const frame = Math.floor(time * fps + 1e-6);
          const image = await pipeline.render(frame, frame - effect.range[0]);
          context.clearRect(0, 0, width, height);
          context.drawImage(image, 0, 0, width, height);
          canvas.dataset.sourceFrame = String(frame);
        });
        renderQueue = task.catch(() => {});
        return task;
      });
    }
  }

  async function initPixi() {
    const pixiEffects = effects.filter(item => item.adapter === "pixi");
    if (!pixiEffects.length) return;
    requireImagePipeline();
    const cache = new Map(), entries = [];
    let chainInput;
    for (const effect of pixiEffects) {
      const params = effect.params;
      const implicitSource = !["source", "source_mode", "source_start_frame"].some(key => Object.hasOwn(params, key));
      const pipeline = registerImagePipeline(await window.GQAIImagePipeline.create(params.pipeline, {
        width, height, fps, duration_frames: effect.range[1] - effect.range[0],
        loadSource: (node, absoluteFrame, localFrame) => {
          // Legacy overlapping filters form one ordered chain. Explicit media
          // and mask inputs keep their own source identity and frame clock.
          if (implicitSource && node.id === "source" && node.source === "base_video" && chainInput) {
            return chainInput;
          }
          return pipelineSourceImage(node, absoluteFrame, localFrame, cache);
        },
      }));
      entries.push({ effect, pipeline, active: false });
    }
    const canvas = pipelineOutput({ id: "gqai-pixi-output", range: [0, plan.project.duration_frames] }, 24);
    const context = canvas.getContext("2d");
    document.getElementById("gqai-pixi-layer").appendChild(canvas);
    let renderQueue = Promise.resolve();
    seekers.push(time => {
      const task = renderQueue.then(async () => {
        const active = [];
        for (const entry of entries) {
          const nowActive = isActive(entry.effect, time);
          if (entry.active && !nowActive) await entry.pipeline.release();
          entry.active = nowActive;
          if (nowActive) active.push(entry);
        }
        canvas.style.display = active.length ? "block" : "none";
        if (!active.length) { cache.clear(); chainInput = null; return; }
        const frame = Math.floor(time * fps + 1e-6);
        chainInput = null;
        for (const entry of active) {
          chainInput = await entry.pipeline.render(frame, frame - entry.effect.range[0]);
        }
        context.clearRect(0, 0, width, height);
        context.drawImage(chainInput, 0, 0, width, height);
        canvas.dataset.sourceFrame = String(frame);
        chainInput = null;
      });
      renderQueue = task.catch(() => { chainInput = null; });
      return task;
    });
  }

  function initCatalogFallbacks() {
    const host = document.getElementById("gqai-dom-layer");
    for (const effect of effects.filter((item) => item.adapter === "catalog" && !item.params.name)) {
      const card = document.createElement("div");
      card.id = effect.id;
      card.textContent = effectText(effect);
      setClipMetadata(card, effect, 18);
      Object.assign(card.style, {
        position: "absolute", left: "7%", right: "7%", top: "9%", padding: "3%",
        color: "#111827", background: "rgba(255,245,214,.94)", borderRadius: "28px",
        font: `800 ${Math.round(width * .055)}px/1.15 sans-serif`, textAlign: "center",
        boxShadow: "0 18px 60px rgba(0,0,0,.35)",
      });
      host.appendChild(card);
    }
  }

  async function seek(time) {
    await Promise.all(seekers.map((update) => update(Number(time) || 0)));
  }

  async function initRemotion() {
    const host = document.getElementById("gqai-dom-layer");
    for (const effect of effects.filter(item => item.adapter === "remotion")) {
      const img = document.createElement("img");
      img.id = effect.id;
      setClipMetadata(img, effect, 27);
      Object.assign(img.style, {position: "absolute", inset: "0", width: "100%", height: "100%", zIndex: "27"});
      host.appendChild(img);
      const cache = new Map();
      seekers.push(async time => {
        const active = isActive(effect, time);
        img.style.display = active ? "block" : "none";
        if (!active) return;
        const frame = Math.floor(time * fps + 1e-6) - effect.range[0];
        const template = effect.params.frames_template;
        if (!template || frame < 0 || frame >= effect.params.rendered_frames) throw new Error("Remotion frames are unresolved");
        const url = new URL(template.replace("{frame}", String(frame).padStart(6, "0")), document.baseURI).href;
        await loadMaskImage(url, cache);
        img.src = url;
        await img.decode();
        while (cache.size > 8) cache.delete(cache.keys().next().value);
      });
    }
  }

  async function initialize() {
    try {
    initCatalogFallbacks();
    initAnime();
    initMimotype();
    initReferenceText();
    initReferenceScenes();
    await initFaceTrackedHearts();
    await initObjectSelectionGlow();
    if (effects.some((effect) => effect.adapter === "composition")) {
      seekers.push(...await window.GQAIComposition.initialize(plan, {
        loadMaskImage, dilateGrayMask, registerPipeline: registerImagePipeline,
      }));
    }
    await initLottie();
    await initImagePipelines();
    await initPixi();
    await initParticles();
    await initRemotion();
    await seek(0);
    window.__gqaiAdapters = {
      ready: true,
      integrations: Object.fromEntries(Object.entries(plan.integrations).map(([key, value]) => [key, value.version || value.revision])),
      effects: effects.length,
    };
    } catch (error) {
      destroyImagePipelines();
      throw error;
    }
  }

  window.addEventListener("hf-seek", (event) => {
    const promise = Promise.resolve().then(() => seek(event.detail.time));
    event.detail.waitUntil(promise);
  });
  window.__hf = window.__hf || {};
  window.__hf.buildReady = window.__hf.buildReady || {};
  window.__hf.buildReady.gqai = initialize();
})();
