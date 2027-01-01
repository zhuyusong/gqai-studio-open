const $ = id => document.getElementById(id);
let jobId, timeline, busy = false;
const path = suffix => "/api/jobs/" + encodeURIComponent(jobId) + suffix;
const element = (tag, text) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
};

async function request(url, method = "GET", data) {
  const options = {method};
  if (data instanceof File) {
    options.headers = {"Content-Type": "application/octet-stream"};
    options.body = data;
  } else if (data !== undefined) {
    options.headers = {"Content-Type": "application/json"};
    options.body = JSON.stringify(data);
  }
  const response = await fetch(url, options);
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "操作失败");
  return result;
}

async function run(message, action) {
  if (busy) return;
  busy = true;
  $("project").inert = true;
  $("source-file").disabled = $("jobs").disabled = true;
  $("status").textContent = message;
  try {
    await action();
    $("status").textContent = "";
  } catch (error) {
    $("status").textContent = error.message;
  } finally {
    busy = false;
    $("project").inert = false;
    $("source-file").disabled = $("jobs").disabled = false;
  }
}

const seconds = duration => duration.toFixed(2) + " 秒";
const range = entry => [entry.start, entry.end].map(seconds).join(" – ");

function clearResult() {
  $("result").hidden = true;
  $("result-video").removeAttribute("src");
  $("result-video").load();
  $("downloads").replaceChildren();
}

function revise(suffix, changes, method = "PATCH") {
  return run("正在保存剪点…", async () => {
    timeline = await request(path("/timeline" + suffix), method,
      {...changes, expected_revision: timeline.revision});
    clearResult();
    drawTimeline();
  });
}

function drawTimeline() {
  $("transcript-field").hidden = Boolean(timeline);
  $("timeline").hidden = !timeline;
  if (!timeline) return;
  const stats = timeline.summary;
  $("summary").textContent = [
    "原片 " + seconds(stats.source_seconds),
    "预计成片 " + seconds(stats.output_seconds),
    "已启用 " + stats.active_cuts + " 个剪点",
  ].join(" · ");
  $("undo").disabled = stats.history_depth === 0;

  $("segments").replaceChildren(...timeline.segments.map(segment => {
    const row = element("div");
    row.className = "segment";
    const seek = element("button", range(segment));
    seek.onclick = () => { $("source-video").currentTime = segment.start; };
    const input = element("textarea");
    input.value = segment.text;
    input.rows = 2;
    input.setAttribute("aria-label", "文稿片段 " + range(segment));
    const save = element("button", "保存文字");
    save.onclick = () => revise("/segments/" + segment.id, {text: input.value});
    const toggle = element("button", segment.included ? "剪除" : "恢复");
    toggle.onclick = () => revise("/segments/" + segment.id, {included: !segment.included});
    row.append(seek, input, save, toggle);
    if (!segment.included) row.classList.add("excluded");
    return row;
  }));

  const cutLabels = {
    silence: "静音", repeat: "相邻重复", mistake: "疑似重说",
  };
  $("cuts").replaceChildren(...timeline.cuts.map(cut => {
    const row = element("div");
    row.className = "cut";
    const name = cut.label || cutLabels[cut.kind] || "剪点";
    const toggle = element("button", cut.enabled ? "撤销剪点" : "启用剪点");
    toggle.onclick = () => revise("/cuts/" + cut.id, {enabled: !cut.enabled});
    row.append(element("span", name + " · " + range(cut)), toggle);
    return row;
  }));
  if (!timeline.cuts.length) $("cuts").append(element("p", "没有检测到自动剪点。"));
}

async function listJobs() {
  const value = await request("/api/jobs");
  $("jobs").replaceChildren(new Option("选择项目", ""),
    ...value.jobs.map(job => new Option(job.filename, job.job_id)));
  $("jobs").value = jobId || "";
}

async function openJob(id) {
  const value = await request("/api/jobs/" + encodeURIComponent(id));
  const nextTimeline = value.has_timeline ? await request("/api/jobs/" + id + "/timeline") : null;
  jobId = id;
  timeline = nextTimeline;
  history.replaceState(null, "", "/?job=" + encodeURIComponent(id));
  $("jobs").value = id;
  $("project").hidden = false;
  $("project-name").textContent = value.filename;
  $("source-video").src = value.source_url;
  clearResult();
  drawTimeline();
}

function transcriptPayload(file, text) {
  if (!file.name.toLowerCase().endsWith(".srt")) return JSON.parse(text);
  const timecode = "([0-9]{2,}:[0-9]{2}:[0-9]{2}[,.][0-9]{3})";
  const timing = new RegExp("^" + timecode + "\\s+-->\\s+" + timecode);
  const segments = [];
  for (const block of text.trim().split(/\r?\n\s*\r?\n/)) {
    const lines = block.split(/\r?\n/);
    const index = lines.findIndex(line => timing.test(line));
    if (index === -1) continue;
    const [, start, end] = lines[index].match(timing);
    segments.push({start, end, text: lines.slice(index + 1).join("\n")});
  }
  if (!segments.length) throw new Error("SRT 文件里没有可读取的字幕。");
  return {segments};
}

$("source-file").onchange = () => {
  const [file] = $("source-file").files;
  if (!file) return;
  run("正在导入视频…", async () => {
    const job = await request("/api/jobs/raw?filename=" + encodeURIComponent(file.name), "POST", file);
    await listJobs();
    await openJob(job.job_id);
  }).finally(() => { $("source-file").value = ""; });
};

$("jobs").onchange = () => {
  if ($("jobs").value) run("正在打开项目…", () => openJob($("jobs").value));
};

$("transcript").onchange = () => {
  const [file] = $("transcript").files;
  if (!file) return;
  run("正在分析文稿与静音…", async () => {
    if (file.size > 20 * 1024 * 1024) throw new Error("文稿文件超过 20 MB。");
    const data = transcriptPayload(file, await file.text());
    timeline = await request(path("/transcript"), "POST", data);
    drawTimeline();
  }).finally(() => { $("transcript").value = ""; });
};

$("undo").onclick = () => revise("/undo", {}, "POST");
function render(preview) {
  return run(preview ? "正在生成预览…" : "正在导出成片…", async () => {
    const value = await request(path(preview ? "/preview" : "/timeline/export"), "POST");
    $("result-video").src = value.video_url;
    $("downloads").replaceChildren();
    for (const [url, label] of [[value.video_url, "下载 MP4"], [value.xml_url, "下载 FCPXML"],
                               [value.master_timeline_url, "下载主时间轴"]]) {
      if (!url || preview) continue;
      const link = element("a", label);
      link.href = url;
      link.download = "";
      link.className = "button button-light";
      $("downloads").append(link);
    }
    $("result").hidden = false;
    $("result").scrollIntoView({block: "nearest"});
  });
}
$("preview").onclick = () => render(true);
$("export").onclick = () => render(false);
run("正在读取本地项目…", async () => {
  await listJobs();
  const id = new URLSearchParams(location.search).get("job");
  if (id) await openJob(id);
});
