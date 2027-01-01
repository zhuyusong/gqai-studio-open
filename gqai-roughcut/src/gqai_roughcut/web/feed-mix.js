(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const labels = {planned:'待导出',queued:'排队中',rendering:'正在导出',ready:'已完成',failed:'失败',cancelled:'已取消',interrupted:'已中断',partial:'部分完成',completed:'全部完成'};
  let materials = [], groups = {}, histories = [], current = null, timer = null;
  const selected = new Set();
  try { JSON.parse(localStorage.getItem('gqai-feed-mix-selected') || '[]').forEach(id => selected.add(id)); } catch (_) {}
  const node = (tag, text, className) => { const el = document.createElement(tag); if (text !== undefined) el.textContent = text; if (className) el.className = className; return el; };
  const status = (message, error = false) => { $('mixStatus').textContent = message; $('mixStatus').className = error ? 'error' : 'busy'; };
  async function api(url, options = {}) {
    const response = await fetch(url, {cache:'no-store', ...options});
    if (!response.ok) { let value; try { value = await response.json(); } catch (_) {} throw new Error(typeof value?.detail === 'string' ? value.detail : `操作失败（${response.status}）`); }
    return response.json();
  }
  const json = value => ({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(value)});
  function persistSelection() {
    localStorage.setItem('gqai-feed-mix-selected', JSON.stringify([...selected]));
    const videos = materials.filter(m => m.kind === 'video');
    $('mixSelectedCount').textContent = `已选 ${videos.filter(m => selected.has(m.id)).length} 个`;
  }
  function drawMaterials() {
    $('mixMaterials').replaceChildren();
    const bgm = $('mixBgm').value;
    $('mixBgm').replaceChildren(new Option('不添加', ''));
    materials.filter(m => m.kind === 'audio').forEach(m => $('mixBgm').add(new Option(m.name, m.id)));
    if (materials.some(m => m.id === bgm)) $('mixBgm').value = bgm;
    const videos = materials.filter(m => m.kind === 'video' && selected.has(m.id));
    $('mixEmpty').hidden = videos.length > 0;
    for (const material of videos) {
      const row = node('div', undefined, 'mix-material');
      const description = node('div'); description.append(node('strong', material.name),node('small', `${Number(material.media?.duration_seconds || 0).toFixed(1)} 秒 · ${(material.size / 1024 / 1024).toFixed(1)} MB`));
      description.querySelector('strong').setAttribute('data-i18n-ignore','');
      row.append(description,node('span',groups[material.group] || '通用','mix-tag')); $('mixMaterials').append(row);
    }
    persistSelection();
  }
  function drawHistory() {
    $('mixHistory').replaceChildren(new Option(histories.length ? '选择历史任务' : '暂无任务', ''));
    for (const batch of histories) $('mixHistory').add(new Option(`${new Date(batch.created_at * 1000).toLocaleString()} · ${batch.settings.count} 条 · ${labels[batch.status] || batch.status}`,batch.id));
    if (current) $('mixHistory').value = current.id;
  }
  function drawBatch() {
    const rendering = current && ['queued','rendering'].includes(current.status);
    $('mixRender').disabled = !current || rendering || current.items.every(i => i.status === 'ready');
    $('mixCancel').hidden = !rendering;
    $('mixArchive').hidden = !current || rendering || !current.items.some(i => i.status === 'ready');
    if (current) {
      $('mixArchive').href = `/api/feed-mix/batches/${current.id}/archive`;
      $('mixBatchHint').textContent = `${current.message} · ${current.settings.duration} 秒 / 条 · ${current.settings.orientation === 'portrait' ? '竖屏' : '横屏'} · 随机种子 ${current.settings.seed}`;
      $('mixRender').textContent = current.status === 'planned' ? '批量导出' : '重试未完成视频';
    }
    $('mixItems').replaceChildren();
    for (const item of current?.items || []) {
      const card = node('article',undefined,'mix-item');
      const heading = node('header'); heading.append(node('strong',`视频 ${String(item.index).padStart(2,'0')}`),node('span',labels[item.status] || item.status,'mix-tag')); card.append(heading);
      if (item.title) card.append(node('p',item.title));
      const progress = node('progress'); progress.max = 100; progress.value = item.progress; progress.setAttribute('aria-label', '导出进度'); card.append(progress);
      card.append(node('p',`${item.clips.length} 段素材 · 最高素材重合 ${Math.round(item.source_overlap * 100)}%${item.attempt > 1 ? ` · 相似画面重排 ${item.attempt - 1} 次` : ''}`));
      const details = node('details'), list = node('ol'); details.append(node('summary','查看素材顺序与截取位置'));
      item.clips.forEach(clip => list.append(node('li',`${groups[clip.group]} · ${clip.name} ｜ ${clip.start.toFixed(2)}—${(clip.start + clip.duration).toFixed(2)} 秒`)));
      details.append(list); card.append(details);
      if (item.error) card.append(node('p',item.error,'mix-error'));
      if (item.url) {
        const actions = node('div',undefined,'mix-item-actions'), preview = node('button','预览','button button-light'), download = node('a','下载 MP4','button button-dark');
        download.href = item.url + '?download=true'; download.download = '';
        preview.addEventListener('click', () => { $('mixPreviewName').textContent = `视频 ${item.index} · ${item.title || '混剪成片'}`; $('mixVideo').src = item.url + '/playback'; $('mixPreview').showModal(); });
        actions.append(preview,download); card.append(actions);
      }
      $('mixItems').append(card);
    }
    clearTimeout(timer);
    if (rendering && !document.hidden) timer = setTimeout(poll,2000);
  }
  async function poll() {
    if (!current) return;
    try { current = await api('/api/feed-mix/batches/' + current.id); drawBatch(); if (!['queued','rendering'].includes(current.status)) await refresh(false); }
    catch (e) { status(e.message,true); timer = setTimeout(poll,4000); }
  }
  async function refresh(choose = true) {
    const value = await api('/api/feed-mix'); materials = value.materials; groups = value.groups; histories = value.batches;
    if (choose && !current) current = histories.find(b => ['queued','rendering'].includes(b.status)) || histories[0] || null;
    drawMaterials(); drawHistory(); drawBatch();
  }
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) clearTimeout(timer);
    else if (current) poll();
  });
  $('mixForm').addEventListener('submit', async event => {
    event.preventDefault(); $('mixPlan').disabled = true; status('正在检查素材并生成不同组合…');
    const data = new FormData(event.target), body = Object.fromEntries(data);
    for (const key of ['duration','count','clip_duration','max_source_ratio','similarity_limit','bgm_volume']) body[key] = Number(body[key]);
    body.keep_audio = data.has('keep_audio'); body.bgm_id ||= null;
    body.material_ids = materials.filter(m => m.kind === 'video' && selected.has(m.id)).map(m => m.id);
    for (const key of ['titles','captions']) body[key] = body[key].split('\n').map(v => v.trim()).filter(Boolean);
    try { current = await api('/api/feed-mix/plans',json(body)); await refresh(false); status('方案已生成。可检查每条视频的素材顺序，然后批量导出。'); }
    catch (e) { status(e.message,true); } finally { $('mixPlan').disabled = false; }
  });
  $('mixRender').addEventListener('click', async () => { if(!current) return; $('mixRender').disabled = true; try { current = await api(`/api/feed-mix/batches/${current.id}/render`,json({})); drawBatch(); status('开始本机导出，可切换页面，关闭程序会中断任务。'); } catch(e) { status(e.message,true); drawBatch(); } });
  $('mixCancel').addEventListener('click', async () => { try { await api(`/api/feed-mix/batches/${current.id}/cancel`,json({})); status('正在取消，已完成的视频会保留…'); } catch(e) { status(e.message,true); } });
  $('mixHistory').addEventListener('change', async event => { if(!event.target.value) return; try { current = await api('/api/feed-mix/batches/' + event.target.value); drawBatch(); } catch(e) { status(e.message,true); } });
  $('mixClosePreview').addEventListener('click', () => $('mixPreview').close());
  $('mixPreview').addEventListener('close', () => { $('mixVideo').pause(); $('mixVideo').removeAttribute('src'); $('mixVideo').load(); });
  document.querySelector('[name=bgm_volume]').addEventListener('input', e => $('mixVolume').textContent = Math.round(e.target.value*100) + '%');
  refresh().catch(e => status(e.message,true));
})();
