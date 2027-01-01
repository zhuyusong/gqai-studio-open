(() => {
  const $ = id => document.getElementById(id), tr = text => text;
  let items = [], kind = 'all', busy = false, generation = 0, folder = '';
  const mixPicking = new URLSearchParams(location.search).get('pick') === 'feed-mix';
  const mixSelected = new Set(), mixGroups = {};
  const groupLabels = {hook:'开头',selling:'卖点',proof:'效果',cta:'结尾',general:'通用'};
  const videoFiles = '.mp4,.mov,.mkv,.webm,.m4v,.avi';
  const types = {video:'视频', image:'图片', audio:'音频', document:'文档'};
  const icons = {video:'▷', image:'▧', audio:'♫', document:'▤'};
  function node(tag, text, className) { const value = document.createElement(tag); if (text !== undefined) value.textContent = text; if (className) value.className = className; return value; }
  function status(text = '', error = false) { $('materialStatus').textContent = text; $('materialStatus').classList.toggle('error', error); }
  function updateMode() {
    if (!mixPicking) return;
    kind = 'video';
    document.body.classList.add('material-picking');
    $('materialFiles').accept = videoFiles;
    $('materialHeading').textContent = '选择混剪素材';
    $('materialHeadingHint').textContent = '勾选视频并设置分组，确认后返回混剪。';
    $('materialReturnLink').textContent = '返回混剪';
    $('materialReturnLink').href = '/feed-mix';
    $('materialSelectionBar').hidden = false;
    $('materialFilters').querySelectorAll('button[data-kind]').forEach(button => {
      button.hidden = button.dataset.kind !== 'video';
      button.classList.toggle('active', !button.hidden);
      button.setAttribute('aria-pressed', String(!button.hidden));
    });
  }
  async function api(url, options) { const response = await fetch(url, options); const value = await response.json(); if (!response.ok) throw new Error(typeof value.detail === 'string' ? value.detail : tr('请求失败，请重试')); return value; }
  const size = bytes => bytes >= 1024**3 ? (bytes / 1024**3).toFixed(1) + ' GB' : bytes >= 1024**2 ? (bytes / 1024**2).toFixed(1) + ' MB' : Math.max(1, Math.round(bytes / 1024)) + ' KB';
  function closePreview() { $('materialPreviewBody').querySelectorAll('video,audio').forEach(v => { v.pause(); v.removeAttribute('src'); v.load(); }); $('materialPreviewBody').replaceChildren(); $('materialPreview').close(); }
  function preview(item) {
    closePreview(); $('materialPreviewName').textContent = item.name;
    if (['video','image','audio'].includes(item.kind)) {
      const media = node(item.kind === 'image' ? 'img' : item.kind); media.src = item.preview_url || item.url;
      if (item.kind === 'image') media.alt = item.name; else { media.controls = true; media.preload = 'metadata'; }
      $('materialPreviewBody').append(media);
    } else {
      const link = node('a', tr('下载'), 'button button-dark'); link.href = item.url + '?download=true'; link.setAttribute('download', item.name);
      $('materialPreviewBody').append(node('p', tr('下载文档后查看内容。')), link);
    }
    $('materialPreview').showModal();
  }
  function render() {
    const search = $('materialSearch').value.trim().toLocaleLowerCase();
    const candidates = mixPicking ? items.filter(item => item.kind === 'video') : items;
    const visible = candidates.filter(item => (kind === 'all' || item.kind === kind) && item.name.toLocaleLowerCase().includes(search));
    $('materialCount').textContent = tr('共 {count} 个素材').replace('{count}', candidates.length);
    $('materialFolderPath').textContent = folder;
    const videos = candidates.filter(item => item.kind === 'video'), chosen = videos.filter(item => mixSelected.has(item.id));
    $('materialSelectedCount').textContent = tr('已选 {count} 个').replace('{count}', chosen.length);
    $('materialSelectAll').checked = videos.length > 0 && chosen.length === videos.length;
    $('materialSelectAll').indeterminate = chosen.length > 0 && !$('materialSelectAll').checked;
    $('materialSelectAll').disabled = busy;
    $('materialConfirmSelection').disabled = busy;
    $('materialGrid').replaceChildren(...visible.map(item => {
      const card = node('article', undefined, 'material-card'), thumbnail = node('button', icons[item.kind] || '▤', 'material-thumbnail');
      thumbnail.type = 'button'; thumbnail.setAttribute('aria-label', tr('预览') + ' ' + item.name);
      if (item.kind === 'image') { const image = node('img'); image.src = item.url; image.alt = ''; image.loading = 'lazy'; thumbnail.replaceChildren(image); }
      thumbnail.addEventListener('click', () => preview(item));
      const content = node('div', undefined, 'material-card-content'), title = node('h3', item.name); title.title = item.name; title.setAttribute('data-i18n-ignore','');
      content.append(title, node('small', `${tr(types[item.kind] || '文档')} · ${size(item.size)}`));
      const actions = node('div', undefined, 'material-card-actions'), download = node('a', tr('下载')); download.href = item.url + '?download=true'; download.setAttribute('download', item.name); actions.append(download);
      if (mixPicking && item.kind === 'video') {
        card.classList.toggle('material-selected',mixSelected.has(item.id));
        const label = node('label',undefined,'material-choice'), check = node('input');
        check.type = 'checkbox'; check.checked = mixSelected.has(item.id); check.disabled = busy; check.setAttribute('aria-label',tr('选择') + ' ' + item.name);
        check.addEventListener('change', () => { if (check.checked) mixSelected.add(item.id); else mixSelected.delete(item.id); render(); });
        label.append(check,node('span',tr('选择')));
        actions.prepend(label);
        const group = node('select'); group.setAttribute('aria-label',item.name + ' ' + tr('分组')); group.disabled = busy;
        Object.entries(groupLabels).forEach(([key,text]) => group.add(new Option(tr(text),key))); group.value = mixGroups[item.id] || 'general';
        group.addEventListener('change',async () => {
          const value = group.value; setBusy(true);
          try { await api('/api/feed-mix/materials/' + item.id,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({group:value})}); mixGroups[item.id] = value; status(); }
          catch(e) { status(e.message,true); } finally { setBusy(false); }
        });
        actions.append(group);
      } else if (item.kind === 'video') {
        const use = node('button', '用于制作'); use.type = 'button'; use.disabled = busy;
        use.addEventListener('click', async () => {
          if (busy) return;
          setBusy(true); status('正在创建制作项目…');
          try {
            const value = await api('/api/material-library/' + item.id + '/project', {method:'POST'});
            location.href = '/?job=' + encodeURIComponent(value.job_id) + '#source';
          } catch (e) { status(e.message, true); } finally { setBusy(false); }
        }); actions.append(use);
      }
      content.append(actions); card.append(thumbnail, content); return card;
    }));
    $('materialEmpty').hidden = visible.length > 0;
    $('materialEmptyTitle').textContent = tr(candidates.length ? '没有找到匹配的素材' : mixPicking ? '没有可选的视频' : '还没有素材');
    $('materialEmptyHint').textContent = tr(candidates.length ? '试试其他名称或素材类型。' : mixPicking ? '导入视频素材，或把视频文件拖到这里。' : '点击导入素材，或把文件拖到这里。');
  }
  function setBusy(value) { busy = value; $('materialFiles').disabled = value; $('materialSettingsButton').disabled = value; render(); }
  async function load() {
    const token = ++generation;
    const value = await api('/api/material-library');
    const mix = mixPicking ? await api('/api/feed-mix') : null;
    if (token !== generation) return;
    items = value.materials; folder = value.settings?.folder || folder;
    mix?.materials?.forEach(item => { mixGroups[item.id] = item.group; });
    render();
  }
  function readMixSelection() {
    mixSelected.clear();
    try { JSON.parse(localStorage.getItem('gqai-feed-mix-selected') || '[]').forEach(id => mixSelected.add(id)); } catch (_) {}
  }
  async function importFiles(files) {
    if (busy || !files.length) return; const videoOnly = mixPicking; setBusy(true); let done = 0, failures = [];
    for (const file of files) {
      status(`${tr('正在导入素材…')} ${done + failures.length + 1}/${files.length}`);
      if (videoOnly && !/\.(mp4|mov|mkv|webm|m4v|avi)$/i.test(file.name)) { failures.push(file.name + '：' + tr('只支持选用视频素材。')); continue; }
      try { await api('/api/material-library/raw?filename=' + encodeURIComponent(file.name), {method:'POST', headers:{'Content-Type':'application/octet-stream'}, body:file}); done++; }
      catch (e) { failures.push(file.name + '：' + e.message); }
    }
    try { await load(); status(failures.length ? failures.join('；') : tr('素材已保存到素材库。'), failures.length > 0); }
    catch (e) { status(e.message, true); } finally { setBusy(false); $('materialFiles').value = ''; }
  }
  $('materialFiles').addEventListener('change', e => importFiles([...e.target.files]));
  $('materialSettingsButton').addEventListener('click', () => {
    $('materialFolderInput').value = folder;
    $('materialSettingsStatus').textContent = '';
    $('materialSettings').showModal();
  });
  $('closeMaterialSettings').addEventListener('click', () => $('materialSettings').close());
  $('materialSettingsForm').addEventListener('submit',async e => {
    e.preventDefault(); if (busy) return; setBusy(true); $('saveMaterialSettings').disabled = true;
    try {
      const value = await api('/api/material-library/settings',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({folder:$('materialFolderInput').value.trim()})});
      folder = value.folder; await load(); $('materialSettings').close(); status(tr('素材文件夹已更新。'));
    } catch(e) { $('materialSettingsStatus').textContent = e.message; }
    finally { setBusy(false); $('saveMaterialSettings').disabled = false; }
  });
  $('materialSelectAll').addEventListener('change', e => {
    mixSelected.clear();
    if (e.target.checked) items.filter(item => item.kind === 'video').forEach(item => mixSelected.add(item.id));
    render();
  });
  $('materialConfirmSelection').addEventListener('click', () => {
    if (busy) return;
    try { localStorage.setItem('gqai-feed-mix-selected',JSON.stringify(items.filter(item => item.kind === 'video' && mixSelected.has(item.id)).map(item => item.id))); $('materialMixReturn').click(); }
    catch(e) { status(e.message,true); }
  });
  $('materialSearch').addEventListener('input', render);
  $('materialFilters').addEventListener('click', e => { const button = e.target.closest('button[data-kind]'); if (!button) return; kind = button.dataset.kind; $('materialFilters').querySelectorAll('button').forEach(b => { b.classList.toggle('active', b === button); b.setAttribute('aria-pressed', String(b === button)); }); render(); });
  $('closeMaterialPreview').addEventListener('click', closePreview);
  $('materialPreview').addEventListener('cancel', e => { e.preventDefault(); closePreview(); });
  $('materialDrop').addEventListener('dragover', e => { e.preventDefault(); if (!busy) $('materialDrop').classList.add('dragging'); });
  $('materialDrop').addEventListener('dragleave', e => { if (!$('materialDrop').contains(e.relatedTarget)) $('materialDrop').classList.remove('dragging'); });
  $('materialDrop').addEventListener('drop', e => { e.preventDefault(); $('materialDrop').classList.remove('dragging'); importFiles([...e.dataTransfer.files]); });
  updateMode();
  readMixSelection();
  setBusy(true); status(tr('正在整理已有素材…'));
  api('/api/material-library/sync', {method:'POST'}).then(load).then(() => status()).catch(e => status(e.message, true)).finally(() => setBusy(false));
  setInterval(() => { if (!busy && !document.hidden && !$('materialSettings').open) load().catch(e => status(e.message,true)); }, 10000);
})();
