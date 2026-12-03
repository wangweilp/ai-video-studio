(function () {
  'use strict';

  const S = {
    health: null,
    projects: [],
    projectId: null,
    data: null,
    tab: 'director',
    pollTimer: null,
    polling: false,
    recorder: null,
    chunks: [],
    seedanceQuote: null,
    busy: false,
    uploading: {},
    ttsVoices: [],
    ttsChecked: {},
  };

  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtTime(iso) {
    if (!iso) return '';
    try {
      const d = new Date(iso);
      return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
    } catch (e) {
      return '';
    }
  }

  function fmtSize(bytes) {
    const n = Number(bytes || 0);
    if (n > 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + ' MB';
    if (n > 1024) return (n / 1024).toFixed(0) + ' KB';
    return n + ' B';
  }

  function toast(message) {
    const el = $('#toast');
    el.textContent = message;
    el.classList.add('show');
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.remove('show'), 2400);
  }

  async function api(path, options) {
    const opts = Object.assign({ headers: {} }, options || {});
    if (opts.body && !(opts.body instanceof FormData)) {
      opts.headers['Content-Type'] = 'application/json';
    }
    const res = await fetch(path, opts);
    let data = null;
    try {
      data = await res.json();
    } catch (e) {
      data = null;
    }
    if (!res.ok) {
      const message = (data && (data.error || data.detail)) || ('请求失败 ' + res.status);
      throw new Error(message);
    }
    return data;
  }

  // ---------------- health & projects ----------------

  async function loadHealth() {
    try {
      const data = await api('/api/health');
      S.health = data;
      const dot = $('#healthDot');
      dot.className = 'health-dot';
      const directorOk = (data.claude && data.claude.available) || data.has_chat_key;
      if (!directorOk) dot.classList.add('bad');
      else if (!data.has_video_key || !(data.ffmpeg && data.ffmpeg.available)) dot.classList.add('warn');
      else dot.classList.add('ok');
      dot.title = directorOk ? '服务可用' : '导演通道不可用';
      if (S.tab === 'settings') renderSettings();
    } catch (e) {
      const dot = $('#healthDot');
      dot.className = 'health-dot bad';
      dot.title = '后端未连接';
    }
  }

  async function loadProjects() {
    try {
      const data = await api('/api/projects');
      S.projects = data.projects || [];
      const select = $('#projectSelect');
      const current = S.projectId || '';
      select.innerHTML = '<option value="">选择项目…</option>' + S.projects.map(p =>
        '<option value="' + esc(p.id) + '">' + esc(p.title) + ' · ' + esc(stageName(p.stage)) + '</option>'
      ).join('');
      if (current && S.projects.some(p => p.id === current)) select.value = current;
      if (S.projectId && !S.projects.some(p => p.id === S.projectId)) {
        S.projectId = null;
        S.data = null;
        localStorage.removeItem('ai-video-studio:last');
        stopPolling();
        renderDirector();
      }
      if (!S.projectId && S.projects.length) {
        const last = localStorage.getItem('ai-video-studio:last');
        const found = S.projects.find(p => p.id === last) || S.projects[0];
        if (found) openProject(found.id);
      }
    } catch (e) {
      toast(e.message);
    }
  }

  function stageName(id) {
    const names = {
      story: '剧情', storyboard: '分镜', style: '画风', keyframes: '首尾帧',
      video_prompts: '提示词', videos: '生成视频', post: '后期', review: '复核', copy: '文案', done: '完成'
    };
    return names[id] || id || '';
  }

  const VIDEO_PROVIDER_FALLBACK = [
    { id: 'hybrid_c', name: '方案 C · 混合（H3 + Blender 2.5D）', desc: 'H3 首尾帧为主，推拉/俯仰镜头转 Blender 2.5D。', cost_label: '¥0', kind: 'local' },
    { id: 'comfyui_local', name: 'ComfyUI 本地（MiniMax H3）', desc: '本机 ComfyUI + H3，免费。', cost_label: '¥0', kind: 'local' },
    { id: 'minimax_local', name: 'MiniMax H3 本地', desc: '本机部署，免费，需要本地服务在线。', cost_label: '¥0', kind: 'local' },
    { id: 'blender', name: 'Blender 5.3 渲染', desc: '用本地 bland 工程的 .blend / 已渲染帧出片，免费。', cost_label: '¥0', kind: 'local' },
    { id: 'codex_code', name: 'Codex 代码渲染', desc: '用首尾帧和 ffmpeg 代码渲染，不按秒计费。', cost_label: '¥0', kind: 'code' },
    { id: 'seedance', name: 'Seedance 2.5 云端', desc: '质量最高，720p 约 ¥1.5/秒，提交前报价。', cost_label: '¥1.5/秒', kind: 'cloud' },
  ];

  function videoProviderList() {
    const list = S.health && S.health.video_providers;
    return (Array.isArray(list) && list.length) ? list : VIDEO_PROVIDER_FALLBACK;
  }

  function videoProviderName(id) {
    const found = videoProviderList().find(p => p.id === id);
    return found ? found.name : (id || '未选择');
  }

  function providerOptionsHtml(selected, interactive) {
    return videoProviderList().map(p => {
      const available = p.available !== false;
      const stateText = available ? '可用' : (p.status_message || (p.id === 'minimax_local' ? '未连接' : '需配置'));
      const cls = 'provider-option' + (selected === p.id ? ' selected' : '');
      const inner = '<span class="p-name">' + esc(p.name) + ' · ' + esc(p.cost_label || '') + '</span>' +
        '<span class="p-desc">' + esc(p.desc || '') + '</span>' +
        '<span class="p-state ' + (available ? 'ok' : 'bad') + '">' + esc(stateText) + '</span>';
      if (interactive) {
        return '<button type="button" class="' + cls + '" data-video-provider="' + esc(p.id) + '">' + inner + '</button>';
      }
      return '<div class="' + cls + '">' + inner + '</div>';
    }).join('');
  }

  async function openProject(id) {
    if (!id) return;
    S.projectId = id;
    localStorage.setItem('ai-video-studio:last', id);
    $('#projectSelect').value = id;
    await loadProject();
    startPolling();
  }

  async function loadProject() {
    if (!S.projectId || S.polling) return;
    S.polling = true;
    try {
      const data = await api('/api/projects/' + encodeURIComponent(S.projectId));
      S.data = data;
      renderDirector();
      if (S.tab === 'videos') renderVideos();
      if (S.tab === 'voiceover') renderVoiceover();
      if (S.tab === 'images') renderTasks();
      if (S.tab === 'files') renderFiles();
      if (S.tab === 'settings') renderSettings();
    } catch (e) {
      if (String(e.message).indexOf('项目不存在') >= 0) {
        S.data = null;
        S.projectId = null;
        stopPolling();
        renderDirector();
      }
    } finally {
      S.polling = false;
    }
  }

  function startPolling() {
    stopPolling();
    S.pollTimer = setInterval(loadProject, 2500);
  }

  function stopPolling() {
    if (S.pollTimer) clearInterval(S.pollTimer);
    S.pollTimer = null;
  }

  // ---------------- director ----------------

  function stageStatusLabel(status) {
    const map = {
      ready: '待运行', running: '运行中', awaiting_answer: '等你回答',
      awaiting_images: '等图片', awaiting_provider: '等选模型', awaiting_approval: '等批准',
      error: '出错', done: '完成'
    };
    return map[status] || status || '';
  }

  function renderDirector() {
    const has = !!S.data;
    $('#emptyDirector').classList.toggle('hidden', has);
    $('#directorWorkspace').classList.toggle('hidden', !has);
    if (!has) return;

    const project = S.data.project || {};
    const index = Number(S.data.stage_index);
    const stages = S.data.stages || [];
    const checks = S.data.checks || [];
    const checkMap = {};
    checks.forEach(c => { checkMap[c.id] = c; });
    const progress = project.stage === 'done' ? stages.length : Math.max(0, index + 1);
    $('#stageProgress').textContent = progress + ' / ' + stages.length;

    $('#stageList').innerHTML = stages.map((stage, i) => {
      let cls = '';
      let state = String(i + 1).padStart(2, '0');
      if (project.stage === 'done' || i < index) {
        cls = 'done'; state = '✓';
      } else if (i === index) {
        cls = project.stage_status === 'error' ? 'error'
          : (project.stage_status && project.stage_status.indexOf('awaiting') === 0) ? 'awaiting active'
          : 'active';
        state = project.stage_status === 'running' ? '…'
          : project.stage_status === 'error' ? '×'
          : project.stage_status && project.stage_status.indexOf('awaiting') === 0 ? '!' : '→';
      }
      const chk = checkMap[stage.id];
      let gap = '';
      if (chk && !chk.ok) {
        const tip = chk.requirements.filter(r => !r.ok)
          .map(r => r.label + (r.detail ? '：' + r.detail : '')).join('；');
        gap = '<span class="stage-gap" title="' + esc(tip) + '">缺' + chk.missing_count + '</span>';
      }
      return '<div class="stage-item ' + cls + '">' +
        '<span class="num">' + esc(state) + '</span>' +
        '<span class="name">' + esc(stage.name) + '<span class="desc">' + esc(stage.desc) + '</span></span>' +
        gap +
        '</div>';
    }).join('');

    renderStageChecks(project, checks);

    $('#projectMeta').innerHTML =
      '<div><b>' + esc(project.title) + '</b></div>' +
      '<div>' + esc(project.duration) + ' 秒 · ' + esc(project.aspect) + ' · 预算 ¥' + Number(project.budget || 0).toFixed(0) + '</div>' +
      '<div>导演花费 $' + Number(project.cost || 0).toFixed(2) + ' · 视频 ¥' + Number(project.video_spent || 0).toFixed(2) + '</div>';

    $('#chatTitle').textContent = project.title || '导演台';
    const provider = project.last_provider || '—';
    $('#chatProvider').textContent = '当前：' + stageStatusLabel(project.stage_status) + ' · 上次调用 ' + provider;

    $('#projectInfo').innerHTML =
      '<div><b>' + esc(project.title) + '</b></div>' +
      '<div>片长：' + esc(project.duration) + ' 秒</div>' +
      '<div>画幅：' + esc(project.aspect) + '</div>' +
      '<div>预算：¥' + Number(project.budget || 0).toFixed(2) + '</div>' +
      '<div>导演：' + esc(project.director_provider || 'auto') + '</div>' +
      '<div>视频模型：' + esc(project.video_provider ? videoProviderName(project.video_provider) : '未选择') + '</div>' +
      '<div>文件夹：' + esc(project.folder) + '</div>' +
      '<div>镜头数：' + esc(S.data.shot_count || '—') + '</div>';

    renderProviderGate(project);
    renderChat();
    renderPending();
    renderLatestVideo();
    renderEvents();
    renderRunButtons();
  }

  function renderStageChecks(project, checks) {
    const card = $('#stageCheckCard');
    if (!card) return;
    const chk = (checks || []).find(c => c.id === project.stage);
    if (!chk) {
      card.classList.add('hidden');
      card.innerHTML = '';
      return;
    }
    const stage = ((S.data && S.data.stages) || []).find(s => s.id === project.stage) || {};
    const okCount = (chk.requirements || []).filter(r => r.ok).length;
    const total = (chk.requirements || []).length;
    const rows = (chk.requirements || []).map(r =>
      '<div class="stage-check-row ' + (r.ok ? 'ok' : 'bad') + '">' +
        '<span class="ico">' + (r.ok ? '✓' : '×') + '</span>' +
        '<span class="check-text">' + esc(r.label) +
          (r.detail ? '<span class="check-detail">' + esc(r.detail) + '</span>' : '') +
        '</span></div>'
    ).join('');
    let foot;
    if (chk.waiting) {
      foot = '当前在等：' + chk.waiting;
    } else if (!chk.ok) {
      foot = '还差 ' + chk.missing_count + ' 项。点「下一步」会先运行本阶段补齐，图片类需要你先上传或生成。';
    } else {
      foot = '本阶段材料齐全，可以进入下一步。';
    }
    card.classList.remove('hidden');
    card.innerHTML = '<div class="stage-check-head"><h4>本阶段检查 · ' + esc(stage.name || project.stage) + '</h4>' +
      '<span class="muted">' + okCount + '/' + total + '</span></div>' +
      rows +
      '<div class="stage-check-foot' + (!chk.ok && !chk.waiting ? ' warn' : '') + '">' + esc(foot) + '</div>';
  }

  function renderProviderGate(project) {
    const gate = $('#videoProviderBanner');
    if (project.video_provider) {
      gate.classList.add('hidden');
      gate.innerHTML = '';
      return;
    }
    gate.classList.remove('hidden');
    gate.innerHTML = '<h4>先选择视频模型，再开始创作</h4>' +
      '<p>选好之后才会开始下一步。MiniMax 本地需要本地服务在线；Codex 代码渲染免费；Seedance 按秒计费。</p>' +
      '<div class="provider-options">' + providerOptionsHtml(project.video_provider, true) + '</div>';
  }

  function linkifyChatFiles(text) {
    let html = esc(text);
    const files = ((S.data && S.data.files) || [])
      .filter(f => /\.(md|markdown|txt|json|srt)$/i.test(f.path))
      .sort((a, b) => b.path.length - a.path.length);
    const anchors = [];
    files.forEach(f => {
      const safePath = esc(f.path);
      if (!safePath || html.indexOf(safePath) < 0) return;
      const token = '\u0000F' + anchors.length + '\u0000';
      html = html.split(safePath).join(token);
      anchors.push('<a href="#" class="chat-file-link" data-file-view="' + safePath + '">' + safePath + '</a>');
    });
    anchors.forEach((anchor, i) => {
      html = html.split('\u0000F' + i + '\u0000').join(anchor);
    });
    return html;
  }

  function renderChat() {
    const list = $('#chatList');
    const chat = (S.data && S.data.chat) || [];
    const files = (S.data && S.data.files) || [];
    const sig = chat.length + '|' + files.length + '|' + (files.length ? files[files.length - 1].path : '');
    if (list.dataset.count === sig) return;
    const nearBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 90;
    list.innerHTML = chat.map(msg => {
      const role = msg.role || 'system';
      const cls = ['msg', role];
      if (msg.kind === 'question') cls.push('question');
      if (msg.kind === 'error') cls.push('error');
      if (msg.kind === 'artifact') cls.push('artifact');
      const meta = msg.role === 'director' && (msg.provider || msg.cost)
        ? '<span class="meta">' + esc(msg.provider || '') + (msg.cost ? ' · $' + Number(msg.cost).toFixed(2) : '') + '</span>'
        : '';
      return '<div class="' + cls.join(' ') + '">' + linkifyChatFiles(msg.content) + meta + '</div>';
    }).join('');
    list.dataset.count = sig;
    if (nearBottom) list.scrollTop = list.scrollHeight;
  }

  function renderPending() {
    const card = $('#pendingCard');
    const pending = S.data && S.data.project && S.data.project.pending;
    if (!pending) {
      card.innerHTML = '';
      card.classList.add('hidden');
      return;
    }
    card.classList.remove('hidden');
    if (pending.type === 'question') {
      card.innerHTML = '<h4>导演在等你回答</h4><p>' + esc(pending.question) + '</p><p class="quote">直接在下方输入框回答即可。</p>';
    } else if (pending.type === 'provider') {
      if (!S.data.project.video_provider) {
        card.innerHTML = '<h4>等待选择视频模型</h4><p>在上方视频模型里选一个，选完才会进入下一步。</p>';
      } else {
        card.innerHTML = '<h4>选择视频模型</h4><p>选好后会进入报价/生成。</p>' +
          '<div class="provider-options">' + providerOptionsHtml(S.data.project.video_provider, true) + '</div>';
      }
    } else if (pending.type === 'approval') {
      const quote = pending.quote || {};
      const providerName = quote.provider_name || videoProviderName(S.data.project.video_provider);
      const items = (quote.items || []).map(i =>
        '<div class="quote">' + esc(i.id) + ' · ' + esc(i.duration) + 's · ¥' + Number(i.cost != null ? i.cost : (i.quote && i.quote.estimated_cost) || 0).toFixed(2) + '</div>'
      ).join('');
      card.innerHTML = '<h4>确认用 ' + esc(providerName) + ' 生成</h4>' +
        '<p>合计约 <b>¥' + Number(quote.total || 0).toFixed(2) + '</b>。确认后才开始生成。</p>' +
        (quote.note ? '<p class="hint">' + esc(quote.note) + '</p>' : '') +
        items + '<div class="row" style="margin-top:8px"><button class="btn primary" data-action="approve">确认并开始生成</button></div>';
    } else if (pending.type === 'images') {
      const n = (pending.task_ids || []).length;
      card.innerHTML = '<h4>等待图片</h4><p>还有 ' + n + ' 张图片没有就位。去「图片队列」上传，或跳过图片继续。</p>' +
        '<div class="row" style="margin-top:8px"><button class="btn" data-tab-jump="images">去图片队列</button>' +
        '<button class="btn" data-action="skip">跳过图片继续</button></div>';
    } else if (pending.type === 'error') {
      card.innerHTML = '<h4>阶段出错</h4><p>' + esc(pending.error || '未知错误') + '</p>' +
        '<div class="row" style="margin-top:8px"><button class="btn" data-action="run">重试本阶段</button></div>';
    } else {
      card.innerHTML = '';
      card.classList.add('hidden');
    }
  }

  function renderEvents() {
    const events = (S.data && S.data.events) || [];
    $('#eventList').innerHTML = events.slice(-14).reverse().map(e =>
      '<div class="event-item"><span class="t">' + esc(fmtTime(e.ts)) + '</span>' + esc(e.message) + '</div>'
    ).join('');
  }

  function renderRunButtons() {
    const project = S.data && S.data.project;
    if (!project) return;
    const status = project.stage_status || '';
    const runBtn = $('#runBtn');
    const nextBtn = $('#nextBtn');
    const skipBtn = $('#skipImagesBtn');
    const approveBtn = $('#approveBtn');
    const running = status === 'running' || project.stage === 'done';
    const noProvider = !project.video_provider;
    const hasFinal = ((S.data && S.data.files) || []).some(f => f.path === '05_成片/成片_v1.mp4');
    const currentCheck = ((S.data && S.data.checks) || []).find(c => c.id === project.stage);
    const canNext = !running && !noProvider
      && status !== 'awaiting_approval' && status !== 'awaiting_answer' && status !== 'awaiting_images';
    if (nextBtn) {
      nextBtn.disabled = !canNext;
      nextBtn.textContent = project.stage === 'videos' && videoFiles().length ? '下一步：进入后期'
        : project.stage === 'post' ? (hasFinal ? '下一步：复核' : '下一步：生成成片')
        : project.stage === 'review' ? '下一步：文案'
        : project.stage === 'copy' ? '完成流程' : '下一步 →';
      nextBtn.title = currentCheck && !currentCheck.ok
        ? '本阶段还差 ' + currentCheck.missing_count + ' 项：' + (currentCheck.missing || []).join('、')
        : '';
    }
    runBtn.disabled = running || noProvider;
    runBtn.textContent = status === 'error' ? '重试当前阶段'
      : status === 'awaiting_images' ? '继续本阶段'
      : status === 'awaiting_provider' ? '先选择视频模型'
      : project.stage === 'done' ? '已完成' : '运行当前阶段';
    skipBtn.classList.toggle('hidden', status !== 'awaiting_images');
    skipBtn.disabled = running;
    approveBtn.classList.toggle('hidden', status !== 'awaiting_approval');
    approveBtn.disabled = running;
    const gapHint = currentCheck && !currentCheck.ok
      ? '本阶段还差 ' + currentCheck.missing_count + ' 项，详见左侧「本阶段检查」'
      : '';
    $('#runStatus').textContent = noProvider
      ? '先在上方选择视频模型'
      : (project.stage_status === 'running' ? '正在运行，完成后会自动刷新…' : gapHint);
  }

  async function sendMessage() {
    if (!S.projectId) { toast('先建一个项目'); return; }
    const input = $('#chatInput');
    const message = input.value.trim();
    if (!message) return;
    input.value = '';
    try {
      const data = await api('/api/projects/' + encodeURIComponent(S.projectId) + '/message', {
        method: 'POST', body: JSON.stringify({ message })
      });
      if (data.queued) {
        toast('回答已提交，导演继续执行');
        startPolling();
      } else {
        toast('导演回复了');
      }
      await loadProject();
      startPolling();
    } catch (e) {
      toast(e.message);
      input.value = message;
    }
  }

  async function runStage(opts) {
    if (!S.projectId) { toast('先建一个项目'); return; }
    const body = Object.assign({ stage: null, approve: false, skip_images: false }, opts || {});
    try {
      await api('/api/projects/' + encodeURIComponent(S.projectId) + '/run', {
        method: 'POST', body: JSON.stringify(body)
      });
      toast(body.approve ? '已批准，正在生成视频…' : '已开始运行');
      startPolling();
      setTimeout(loadProject, 400);
    } catch (e) {
      toast(e.message);
    }
  }

  async function chooseVideoProvider(providerId) {
    if (!S.projectId) { toast('先建一个项目'); return; }
    if (!providerId) { toast('先选择一个视频模型'); return; }
    const meta = videoProviderList().find(p => p.id === providerId);
    if (meta && meta.available === false) {
      const ok = confirm(meta.name + ' 当前不可用：' + (meta.status_message || '') + '\n仍然选择吗？');
      if (!ok) return;
    }
    try {
      await api('/api/projects/' + encodeURIComponent(S.projectId) + '/video-provider', {
        method: 'POST', body: JSON.stringify({ provider: providerId })
      });
      toast('视频模型已选择：' + videoProviderName(providerId));
      await loadProject();
      startPolling();
    } catch (e) {
      toast(e.message);
    }
  }

  async function approveVideos() {
    if (!S.projectId) return;
    if (!confirm('确认批准这次视频生成吗？会产生真实费用。')) return;
    try {
      await api('/api/projects/' + encodeURIComponent(S.projectId) + '/approve', { method: 'POST' });
      toast('已批准，正在生成');
      startPolling();
    } catch (e) {
      toast(e.message);
    }
  }

  // ---------------- voiceover ----------------

  function renderVoiceover() {
    const p = S.data && S.data.project;
    if (!p) {
      $('#voiceStatus').textContent = '先创建一个项目。';
      $('#transcriptBox').textContent = '（还没有项目）';
      $('#segmentList').innerHTML = '<div class="muted">还没有转写段落。</div>';
      return;
    }
    const transcript = p.transcript || '';
    $('#voiceStatus').textContent = p.voiceover
      ? ('口播文件：' + p.voiceover + (transcript ? ' · 已转写' : ' · 未转写'))
      : '还没有上传口播。';
    $('#transcriptBox').textContent = transcript || '（转写结果会显示在这里）';
    const segs = p.transcript_segments || [];
    $('#segmentList').innerHTML = segs.length
      ? segs.map(s => '<div class="segment"><span class="time">' + Number(s.start).toFixed(1) + '–' + Number(s.end).toFixed(1) + 's</span><span>' + esc(s.text) + '</span></div>').join('')
      : '<div class="muted">还没有转写段落。</div>';
    const ttsText = $('#ttsText');
    if (ttsText && !ttsText.value && transcript) ttsText.value = transcript;
    renderTTSCandidates(p);
  }

  async function loadTTSVoices() {
    if (S.ttsVoices.length) return;
    try {
      const data = await api('/api/tts/voices');
      S.ttsVoices = data.voices || [];
      S.ttsVoices.forEach((v, i) => {
        if (S.ttsChecked[v.id] == null) S.ttsChecked[v.id] = i < 3;
      });
      const engine = $('#ttsEngine');
      if (engine) {
        engine.textContent = data.engine === 'edge-tts'
          ? 'edge-tts 神经语音 · 免费'
          : ('系统语音 · ' + (data.fallback || 'Windows SAPI'));
      }
      renderTTSVoices();
    } catch (e) {
      const engine = $('#ttsEngine');
      if (engine) engine.textContent = '语音引擎检测失败：' + e.message;
    }
  }

  function renderTTSVoices() {
    const box = $('#ttsVoiceList');
    if (!box) return;
    box.innerHTML = S.ttsVoices.map(v =>
      '<label class="voice-option"><input type="checkbox" value="' + esc(v.id) + '"' +
        (S.ttsChecked[v.id] ? ' checked' : '') + '>' +
        '<span><b>' + esc(v.name) + '</b> · ' + esc(v.gender || '') +
        '<span class="v-desc">' + esc(v.desc || '') + '</span></span></label>'
    ).join('');
  }

  function renderTTSCandidates(p) {
    const box = $('#ttsCandidates');
    if (!box) return;
    const items = (S.data && S.data.tts_candidates) || [];
    if (!items.length) {
      box.innerHTML = '<div class="muted" style="font-size:11.5px">还没有 AI 语音，生成后会出现在这里。</div>';
      return;
    }
    box.innerHTML = items.map(c => {
      const selected = p.voiceover === c.path;
      const url = '/api/projects/' + encodeURIComponent(S.projectId) + '/file?path=' + encodeURIComponent(c.path);
      return '<div class="tts-candidate' + (selected ? ' selected' : '') + '">' +
        '<div class="tts-meta"><strong>' + esc(c.voice_name || 'AI 语音') + '</strong>' +
          esc(c.voice_desc || '') + '<br>' + esc(c.engine || '') + ' · ' + esc(fmtTime(c.created_at)) + '</div>' +
        '<audio controls preload="none" src="' + url + '"></audio>' +
        '<button class="btn small" type="button" data-tts-select="' + esc(c.path) + '"' +
          (selected ? ' disabled' : '') + '>' + (selected ? '已选用' : '用这条') + '</button>' +
        '</div>';
    }).join('');
  }

  async function fillTTSCopy() {
    if (!S.projectId) { toast('先建一个项目'); return; }
    try {
      const res = await fetch('/api/projects/' + encodeURIComponent(S.projectId) + '/file?path=' + encodeURIComponent('06_脚本/文案.md'));
      if (!res.ok) throw new Error('还没有 06_脚本/文案.md，先运行文案阶段或直接输入');
      const text = await res.text();
      $('#ttsText').value = text.trim();
      toast('已填入文案.md');
    } catch (e) {
      toast(e.message || '读取文案失败');
    }
  }

  async function generateTTS() {
    if (!S.projectId) { toast('先建一个项目'); return; }
    const text = $('#ttsText').value.trim();
    if (!text) { toast('先输入要读的文字'); return; }
    const voices = Object.keys(S.ttsChecked).filter(id => S.ttsChecked[id]);
    if (!voices.length) { toast('至少勾选一个声音'); return; }
    const btn = $('#ttsGenerateBtn');
    btn.disabled = true;
    $('#ttsStatus').textContent = '正在生成 ' + voices.length + ' 条语音…';
    try {
      const data = await api('/api/projects/' + encodeURIComponent(S.projectId) + '/tts/generate', {
        method: 'POST',
        body: JSON.stringify({ text, voices, rate: $('#ttsRate').value || '+0%' })
      });
      toast('已生成 ' + ((data.candidates || []).length) + ' 条语音');
      if (data.errors && data.errors.length) toast('部分失败：' + data.errors[0]);
      await loadProject();
    } catch (e) {
      toast(e.message);
    } finally {
      if ($('#ttsStatus')) $('#ttsStatus').textContent = '';
      btn.disabled = false;
    }
  }

  async function selectTTS(path) {
    if (!S.projectId) return;
    try {
      await api('/api/projects/' + encodeURIComponent(S.projectId) + '/voiceover/select', {
        method: 'POST', body: JSON.stringify({ path })
      });
      toast('已选为口播');
      await loadProject();
    } catch (e) {
      toast(e.message);
    }
  }

  async function uploadAudio(file) {
    if (!S.projectId) { toast('先建一个项目'); return; }
    if (!file) { toast('先选一个音频文件'); return; }
    const form = new FormData();
    form.append('file', file);
    form.append('kind', 'voiceover');
    try {
      await api('/api/projects/' + encodeURIComponent(S.projectId) + '/upload', { method: 'POST', body: form });
      toast('音频已上传，开始转写');
      await api('/api/projects/' + encodeURIComponent(S.projectId) + '/transcribe', { method: 'POST' });
      startPolling();
    } catch (e) {
      toast(e.message);
    }
  }

  async function transcribeAgain() {
    if (!S.projectId) return;
    try {
      await api('/api/projects/' + encodeURIComponent(S.projectId) + '/transcribe', { method: 'POST' });
      toast('正在转写，首次会下载模型');
      startPolling();
    } catch (e) {
      toast(e.message);
    }
  }

  async function makeVoicePlan() {
    if (!S.projectId) return;
    try {
      await api('/api/projects/' + encodeURIComponent(S.projectId) + '/voiceover-plan', { method: 'POST' });
      toast('正在按口播拆分镜');
      startPolling();
      setTimeout(() => { setTab('director'); loadProject(); }, 1800);
    } catch (e) {
      toast(e.message);
    }
  }

  async function toggleRecord() {
    const btn = $('#recordBtn');
    if (S.recorder && S.recorder.state === 'recording') {
      S.recorder.stop();
      btn.textContent = '开始录音';
      $('#recordStatus').textContent = '已停止，正在上传…';
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      S.chunks = [];
      const recorder = new MediaRecorder(stream);
      S.recorder = recorder;
      recorder.ondataavailable = e => { if (e.data.size) S.chunks.push(e.data); };
      recorder.onstop = async () => {
        stream.getTracks().forEach(t => t.stop());
        const blob = new Blob(S.chunks, { type: 'audio/webm' });
        const file = new File([blob], '口播_录制.webm', { type: 'audio/webm' });
        $('#recordStatus').textContent = '录音完成，上传中…';
        await uploadAudio(file);
        $('#recordStatus').textContent = '已上传';
      };
      recorder.start();
      btn.textContent = '停止录音';
      $('#recordStatus').textContent = '正在录音…';
    } catch (e) {
      toast('无法打开麦克风：' + e.message);
    }
  }

  // ---------------- image tasks ----------------

  function taskSignature(tasks) {
    return tasks.map(t => [t.id, t.status || '', t.error || '', t.target || ''].join(':')).join('|');
  }

  function renderTasks() {
    const tasks = (S.data && S.data.image_tasks) || [];
    const notice = $('#imageQueueNotice');
    if (S.health && S.health.codex && S.health.codex.quota_blocked) {
      notice.classList.remove('hidden');
      notice.textContent = 'Codex 当前额度受限：' + (S.health.codex.quota_message || '') + '。任务将转入手动队列。';
    } else {
      notice.classList.add('hidden');
    }
    const list = $('#taskList');
    const sig = taskSignature(tasks);
    if (list.dataset.sig === sig) return;
    list.dataset.sig = sig;
    if (!tasks.length) {
      list.innerHTML = '<div class="panel muted">还没有图片任务。运行「画风与设定图」或「首尾帧」后，这里会出现任务。</div>';
      return;
    }
    list.innerHTML = tasks.map(t => {
      const status = t.status || 'pending';
      const badge = '<span class="badge ' + esc(status) + '">' + esc(status) + '</span>';
      return '<div class="task" data-task="' + esc(t.id) + '">' +
        '<div class="task-head"><strong>' + esc(t.id) + '</strong>' + badge +
        '<span class="path">' + esc(t.target) + '</span></div>' +
        '<div class="task-prompt">' + esc(t.prompt) + '</div>' +
        (t.error ? '<div class="task-error">' + esc(t.error) + '</div>' : '') +
        '<div class="task-actions">' +
        '<button class="btn small copy-btn" type="button" data-copy-task="' + esc(t.id) + '">复制提示词</button>' +
        (status !== 'done' ? '<input type="file" accept="image/*" data-upload="' + esc(t.id) + '">' : '') +
        (status !== 'done' ? '<button class="btn small" data-retry="' + esc(t.id) + '">重试 Codex</button>' : '') +
        '</div></div>';
    }).join('');
    $$('[data-upload]', list).forEach(input => {
      input.addEventListener('change', () => {
        uploadTaskImage(input.dataset.upload, input.files && input.files[0], input);
      });
    });
  }

  async function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (e) {
        // 回退到旧接口
      }
    }
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand('copy');
    } catch (e) {
      ok = false;
    }
    ta.remove();
    return ok;
  }

  function openCopyFallback(text) {
    $('#previewTitle').textContent = '手动复制提示词';
    $('#previewBody').innerHTML = '<p class="muted" style="margin:0 0 10px">浏览器拒绝了自动复制，提示词已全选，按 Ctrl+C 复制即可。</p>' +
      '<textarea class="copy-fallback" rows="14" readonly></textarea>';
    const ta = $('#previewBody textarea');
    ta.value = text;
    $('#preview').classList.remove('hidden');
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, text.length);
  }

  async function copyTaskPrompt(taskId) {
    const task = ((S.data && S.data.image_tasks) || []).find(t => t.id === taskId);
    if (!task) return;
    const text = task.prompt || '';
    const ok = await copyText(text);
    if (ok) {
      toast('提示词已复制，去 ChatGPT 粘贴生成，再回来上传图片');
    } else {
      openCopyFallback(text);
    }
  }

  async function uploadTaskImage(taskId, file, input) {
    if (!file) return;
    if (S.uploading[taskId]) {
      toast('这张图正在上传，请稍候');
      return;
    }
    S.uploading[taskId] = true;
    if (input) input.value = '';
    if (input) input.disabled = true;
    const actions = input && input.closest('.task-actions');
    const hint = document.createElement('span');
    hint.className = 'muted upload-hint';
    hint.textContent = '上传中…';
    if (actions) actions.appendChild(hint);
    const form = new FormData();
    form.append('file', file);
    try {
      await api('/api/projects/' + encodeURIComponent(S.projectId) + '/image-tasks/' + encodeURIComponent(taskId) + '/upload', {
        method: 'POST', body: form
      });
      toast('图片已回填');
      await loadProject();
    } catch (e) {
      toast('上传失败：' + e.message);
    } finally {
      S.uploading[taskId] = false;
      hint.remove();
      if (input && input.isConnected) input.disabled = false;
    }
  }

  async function retryTask(taskId) {
    try {
      await api('/api/projects/' + encodeURIComponent(S.projectId) + '/image-tasks/run', {
        method: 'POST', body: JSON.stringify({ task_id: taskId })
      });
      toast('已尝试调用 Codex');
      startPolling();
    } catch (e) {
      toast(e.message);
    }
  }

  async function scanImages() {
    if (!S.projectId) return;
    try {
      const data = await api('/api/projects/' + encodeURIComponent(S.projectId) + '/scan-images', { method: 'POST' });
      toast('扫描完成，回填 ' + ((data.completed || []).length) + ' 张');
      await loadProject();
    } catch (e) {
      toast(e.message);
    }
  }

  // ---------------- files ----------------

  function renderFiles() {
    const files = (S.data && S.data.files) || [];
    if (!files.length) {
      $('#fileList').innerHTML = '<div class="panel muted">项目文件夹还是空的。运行一个阶段后，素材会出现在这里。</div>';
      return;
    }
    const groups = {};
    files.forEach(f => {
      const parts = f.path.split('/');
      const key = parts.length > 1 ? parts.slice(0, -1).join('/') : '根目录';
      (groups[key] = groups[key] || []).push(f);
    });
    $('#fileList').innerHTML = Object.keys(groups).sort().map(key => {
      return '<div class="file-group"><h4>' + esc(key) + '</h4>' +
        groups[key].map(f => '<div class="file-row' + (S.activeFile === f.path ? ' active' : '') + '">' +
          '<a href="#" data-file="' + esc(f.path) + '">' + esc(f.name) + '</a>' +
          '<span class="size">' + fmtSize(f.size) + '</span></div>').join('') +
        '</div>';
    }).join('');
  }

  // ---------------- video preview ----------------

  function videoFiles() {
    return ((S.data && S.data.files) || []).filter(f =>
      f.size > 1024 && (f.kind === 'video' || /\.(mp4|webm|mov)$/i.test(f.path))
    );
  }

  function videoUrl(path) {
    return '/api/projects/' + encodeURIComponent(S.projectId) + '/file?path=' + encodeURIComponent(path);
  }

  function renderVideos() {
    const list = $('#videoPreviewList');
    if (!list) return;
    if (!S.data) {
      list.innerHTML = '<div class="panel muted">先选择一个项目。</div>';
      list.dataset.sig = '';
      return;
    }
    const files = videoFiles().sort((a, b) => {
      const af = a.path.indexOf('05_成片') === 0 ? 0 : 1;
      const bf = b.path.indexOf('05_成片') === 0 ? 0 : 1;
      return af - bf || String(b.mtime).localeCompare(String(a.mtime));
    });
    const sig = files.map(f => f.path + ':' + f.size).join('|');
    if (list.dataset.sig === sig) return;
    list.dataset.sig = sig;
    if (!files.length) {
      list.innerHTML = '<div class="panel muted">还没有生成视频。完成「生成视频」阶段后，这里会出现可播放的片段。</div>';
      return;
    }
    list.innerHTML = files.map(f =>
      '<button class="video-tile" type="button" data-video="' + esc(f.path) + '">' +
        '<video src="' + videoUrl(f.path) + '" preload="auto" muted playsinline></video>' +
        '<span class="video-play">▶</span>' +
        '<div class="video-meta"><strong>' + esc(f.name) + '</strong>' +
        '<span>' + esc(f.path) + '</span></div>' +
      '</button>'
    ).join('');
  }

  function openVideo(path) {
    if (!S.projectId) return;
    const url = videoUrl(path);
    $('#previewTitle').textContent = path;
    $('#previewBody').innerHTML =
      '<div class="preview-video-wrap">' +
        '<video id="previewVideo" controls autoplay playsinline src="' + url + '"></video>' +
        '<div class="preview-actions">' +
          '<button class="btn" type="button" id="fullscreenVideoBtn">全屏播放</button>' +
          '<a class="btn" href="' + url + '&download=1">下载视频</a>' +
        '</div>' +
      '</div>';
    $('#preview').classList.remove('hidden');
  }

  function renderLatestVideo() {
    const card = $('#latestVideoCard');
    if (!card) return;
    const files = videoFiles();
    if (!files.length) {
      card.classList.add('hidden');
      card.innerHTML = '';
      card.dataset.path = '';
      return;
    }
    const finalFile = files.find(f => f.path === '05_成片/成片_v1.mp4');
    const file = finalFile || files.sort((a, b) => String(b.mtime).localeCompare(String(a.mtime)))[0];
    if (card.dataset.path === file.path) return;
    card.dataset.path = file.path;
    card.classList.remove('hidden');
    card.innerHTML =
      '<button class="lv-thumb" type="button" data-video="' + esc(file.path) + '">' +
        '<video src="' + videoUrl(file.path) + '" preload="auto" muted playsinline></video>' +
        '<span class="video-play">▶</span>' +
      '</button>' +
      '<div class="lv-caption">最新视频 · 点击全屏播放</div>';
  }

  async function nextStage() {
    if (!S.projectId) { toast('先建一个项目'); return; }
    try {
      await api('/api/projects/' + encodeURIComponent(S.projectId) + '/next', { method: 'POST' });
      toast('正在进入下一步…');
      startPolling();
      setTimeout(loadProject, 400);
    } catch (e) {
      toast(e.message);
    }
  }

  function inlineMd(text) {
    let s = esc(text);
    s = s.replace(/`([^`]+)`/g, '<code>$1</code>');
    s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
    s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
    return s;
  }

  function renderMarkdown(md) {
    const lines = String(md || '').replace(/\r\n/g, '\n').split('\n');
    const out = [];
    let i = 0;
    const isTableSep = (s) => /^\s*\|?[\s:|-]+\|?\s*$/.test(s) && s.indexOf('-') >= 0;
    const tableCells = (s) => s.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());

    while (i < lines.length) {
      const line = lines[i];

      if (/^```/.test(line)) {
        const code = [];
        i++;
        while (i < lines.length && !/^```/.test(lines[i])) {
          code.push(lines[i]);
          i++;
        }
        i++;
        out.push('<pre><code>' + esc(code.join('\n')) + '</code></pre>');
        continue;
      }

      if (/^\s*$/.test(line)) { i++; continue; }

      const h = line.match(/^(#{1,4})\s+(.*)$/);
      if (h) {
        const level = h[1].length;
        out.push('<h' + level + '>' + inlineMd(h[2]) + '</h' + level + '>');
        i++;
        continue;
      }

      if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
        out.push('<hr>');
        i++;
        continue;
      }

      if (/^\s*>\s?/.test(line)) {
        const quote = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
          quote.push(lines[i].replace(/^\s*>\s?/, ''));
          i++;
        }
        out.push('<blockquote>' + inlineMd(quote.join(' ')) + '</blockquote>');
        continue;
      }

      if (/^\s*\|/.test(line) && i + 1 < lines.length && isTableSep(lines[i + 1])) {
        const header = line;
        const rows = [];
        i += 2;
        while (i < lines.length && /^\s*\|/.test(lines[i])) {
          rows.push(lines[i]);
          i++;
        }
        let html = '<table><thead><tr>' +
          tableCells(header).map(c => '<th>' + inlineMd(c) + '</th>').join('') +
          '</tr></thead><tbody>';
        rows.forEach(r => {
          html += '<tr>' + tableCells(r).map(c => '<td>' + inlineMd(c) + '</td>').join('') + '</tr>';
        });
        out.push(html + '</tbody></table>');
        continue;
      }

      if (/^\s*([-*+]|\d+\.)\s+/.test(line)) {
        const ordered = /^\s*\d+\./.test(line);
        const items = [];
        while (i < lines.length) {
          const m = lines[i].match(ordered ? /^\s*\d+\.\s+(.*)$/ : /^\s*[-*+]\s+(.*)$/);
          if (!m) break;
          items.push('<li>' + inlineMd(m[1]) + '</li>');
          i++;
        }
        out.push((ordered ? '<ol>' : '<ul>') + items.join('') + (ordered ? '</ol>' : '</ul>'));
        continue;
      }

      const para = [line];
      i++;
      while (i < lines.length
        && !/^\s*$/.test(lines[i])
        && !/^#{1,4}\s+/.test(lines[i])
        && !/^```/.test(lines[i])
        && !/^\s*([-*+]|\d+\.)\s+/.test(lines[i])
        && !/^\s*\|/.test(lines[i])
        && !/^\s*>\s?/.test(lines[i])) {
        para.push(lines[i]);
        i++;
      }
      out.push('<p>' + inlineMd(para.join(' ')) + '</p>');
    }
    return out.join('');
  }

  async function showFileInViewer(path) {
    if (!S.projectId) return;
    S.activeFile = path;
    $$('[data-file]').forEach(a => {
      const row = a.closest('.file-row');
      if (row) row.classList.toggle('active', a.dataset.file === path);
    });
    const viewer = $('#fileViewer');
    if (!viewer) return;
    const url = videoUrl(path);
    const lower = path.toLowerCase();
    viewer.innerHTML =
      '<div class="file-viewer-head"><strong>' + esc(path) + '</strong>' +
      '<a class="btn small" href="' + url + '&download=1">下载</a></div>' +
      '<div class="file-viewer-body"><div class="muted">加载中…</div></div>';
    const body = viewer.querySelector('.file-viewer-body');

    if (/\.(png|jpe?g|webp|gif)$/.test(lower)) {
      body.innerHTML = '<img src="' + url + '" alt="">';
      return;
    }
    if (/\.(mp4|webm|mov)$/.test(lower)) {
      body.innerHTML = '<video controls autoplay playsinline src="' + url + '"></video>';
      return;
    }
    if (/\.(mp3|wav|m4a|ogg)$/.test(lower)) {
      body.innerHTML = '<audio controls src="' + url + '"></audio>';
      return;
    }
    if (/\.(md|markdown)$/.test(lower)) {
      try {
        const res = await fetch(url);
        const text = await res.text();
        body.innerHTML = '<article class="markdown-body">' + renderMarkdown(text) + '</article>';
      } catch (e) {
        body.innerHTML = '<div class="muted">读取失败：' + esc(e.message) + '</div>';
      }
      return;
    }
    if (/\.(txt|json|srt|py|js|css|html|toml|yml|yaml|log)$/i.test(lower)) {
      try {
        const res = await fetch(url);
        const text = await res.text();
        body.innerHTML = '<pre class="doc-pre">' + esc(text.slice(0, 300000)) + '</pre>';
      } catch (e) {
        body.innerHTML = '<div class="muted">读取失败：' + esc(e.message) + '</div>';
      }
      return;
    }
    body.innerHTML = '<div class="muted">这个文件不能直接预览，请点右上角下载。</div>';
  }

  async function previewFile(path) {
    if (!S.projectId) return;
    const url = '/api/projects/' + encodeURIComponent(S.projectId) + '/file?path=' + encodeURIComponent(path);
    const lower = path.toLowerCase();
    $('#previewTitle').textContent = path;
    const body = $('#previewBody');
    body.innerHTML = '<div class="muted">加载中…</div>';
    $('#preview').classList.remove('hidden');
    if (/\.(png|jpe?g|webp|gif)$/.test(lower)) {
      body.innerHTML = '<img src="' + url + '" alt="">';
    } else if (/\.(mp4|webm|mov)$/.test(lower)) {
      openVideo(path);
      return;
    } else if (/\.(mp3|wav|m4a|ogg)$/.test(lower)) {
      body.innerHTML = '<audio src="' + url + '" controls></audio>';
    } else {
      try {
        const res = await fetch(url);
        const text = await res.text();
        body.innerHTML = '<pre>' + esc(text.slice(0, 200000)) + '</pre>';
      } catch (e) {
        body.innerHTML = '<div class="muted">无法预览这个文件。</div>';
      }
    }
  }

  async function openDocPreview(path) {
    if (!S.projectId) return;
    const url = '/api/projects/' + encodeURIComponent(S.projectId) + '/file?path=' + encodeURIComponent(path);
    $('#previewTitle').textContent = path;
    const body = $('#previewBody');
    body.innerHTML = '<div class="muted">加载中…</div>';
    $('#preview').classList.remove('hidden');
    try {
      const res = await fetch(url);
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const text = await res.text();
      body.innerHTML = /\.(md|markdown)$/i.test(path)
        ? '<article class="markdown-body">' + renderMarkdown(text) + '</article>'
        : '<pre class="doc-pre">' + esc(text.slice(0, 300000)) + '</pre>';
    } catch (e) {
      body.innerHTML = '<div class="muted">读取失败：' + esc(e.message) + '</div>';
    }
  }

  // ---------------- settings ----------------

  function renderSettings() {
    if (!S.health) {
      $('#healthGrid').innerHTML = '<div class="panel muted">正在检测…</div>';
      return;
    }
    const h = S.health;
    const cards = [
      {
        title: 'Claude Code 导演',
        ok: h.claude && h.claude.available,
        text: h.claude ? (h.claude.available ? ('可用 · ' + h.claude.model) : h.claude.message) : '未检测',
        sub: h.claude ? h.claude.bin : ''
      },
      {
        title: 'GPT-6 备用导演',
        ok: h.has_chat_key,
        text: h.has_chat_key ? ('Key 已配置 · ' + h.chat_model) : '未配置 KEDAYA_CHAT_KEY',
        sub: 'Claude 503 时自动兜底'
      },
      {
        title: 'Codex 出图',
        ok: h.codex && h.codex.exists && !h.codex.quota_blocked,
        warn: h.codex && h.codex.exists && h.codex.quota_blocked,
        text: h.codex ? (h.codex.quota_blocked ? h.codex.quota_message : (h.codex.exists ? '可用' : '未找到可执行文件')) : '未检测',
        sub: h.codex ? h.codex.bin : ''
      },
      {
        title: 'Seedance 视频',
        ok: h.has_video_key,
        text: h.has_video_key ? ('Key 已配置 · ' + h.seedance.model + ' · ¥' + h.seedance.price_per_second + '/秒') : '未配置视频 Key',
        sub: h.seedance.using_ark ? '使用火山方舟 ARK' : '使用 kedaya 原生 Ark 接口'
      },
      {
        title: 'ComfyUI 本地 H3',
        ok: h.comfyui && h.comfyui.available,
        warn: h.comfyui && h.comfyui.starting,
        text: h.comfyui ? (h.comfyui.available ? ('可用 · ' + (h.comfyui.base || '')) : h.comfyui.message) : '未检测',
        sub: h.comfyui ? ('自动启动：' + (h.comfyui.autostart ? '开' : '关') + (h.comfyui.started_by_us ? ' · 由工作台启动' : '')) : ''
      },
      {
        title: 'Whisper 转写',
        ok: h.whisper && h.whisper.installed,
        text: h.whisper && h.whisper.installed ? ('已安装 · 模型 ' + h.whisper.model) : '未安装',
        sub: '本地转写，音频不出电脑'
      },
      {
        title: 'ffmpeg',
        ok: h.ffmpeg && h.ffmpeg.available,
        text: h.ffmpeg && h.ffmpeg.available ? '可用' : '不可用',
        sub: h.ffmpeg ? h.ffmpeg.path : ''
      }
    ];
    $('#healthGrid').innerHTML = cards.map(c => {
      const cls = c.ok ? 'ok' : (c.warn ? 'warn' : 'bad');
      return '<div class="health-card"><h4><span class="dot ' + cls + '"></span>' + esc(c.title) + '</h4>' +
        '<p>' + esc(c.text) + '</p>' + (c.sub ? '<p class="hint">' + esc(c.sub) + '</p>' : '') + '</div>';
    }).join('');

    const project = S.data && S.data.project;
    const providerSelect = $('#providerSelect');
    if (project && document.activeElement !== providerSelect) {
      providerSelect.value = project.director_provider || 'auto';
    }

    const providers = videoProviderList();
    const vpSelect = $('#videoProviderSelect');
    if (document.activeElement !== vpSelect) {
      vpSelect.innerHTML = '<option value="">请选择视频模型…</option>' + providers.map(p =>
        '<option value="' + esc(p.id) + '">' + esc(p.name) + ' · ' + esc(p.cost_label || '') + '</option>'
      ).join('');
      if (project) vpSelect.value = project.video_provider || '';
    }
    $('#settingsVideoProviders').innerHTML = providerOptionsHtml(project ? project.video_provider : '', false);

    const mm = (S.health && S.health.minimax) || {};
    if (document.activeElement !== $('#minimaxBase')) $('#minimaxBase').value = mm.base || '';
    if (document.activeElement !== $('#minimaxModel')) $('#minimaxModel').value = mm.model || '';
    $('#minimaxStatus').textContent = mm.reachable
      ? ('已连接：' + (mm.base || '') + (mm.model ? ' · ' + mm.model : ''))
      : (mm.message || '未连接，请填写 MiniMax 本地接口地址');

    const blenderProvider = (S.health && S.health.video_providers || []).find(p => p.id === 'blender') || {};
    const bd = blenderProvider.detail || {};
    const bs = bd.settings || {};
    const setIf = (id, value) => {
      const el = $(id);
      if (el && document.activeElement !== el) el.value = value == null ? '' : value;
    };
    setIf('#blenderExe', bs.exe || '');
    setIf('#blenderProject', bs.project || '');
    setIf('#blenderBlend', bs.blend || '');
    setIf('#blenderMode', bs.mode || 'render');
    setIf('#blenderExecMode', bs.exec_mode || 'auto');
    setIf('#blenderFramesDir', bs.frames_dir || '');
    setIf('#blenderCamera', bs.camera || '');
    setIf('#blenderEngine', bs.engine || 'cycles');
    setIf('#blenderSamples', bs.samples || 64);
    setIf('#blenderRes', bs.res || '1920x1080');
    setIf('#blenderFps', bs.fps || 24);
    setIf('#blenderStart', bs.start || 1);
    setIf('#blenderEnd', bs.end || 48);
    const cs = (h && h.comfyui) || {};
    setIf('#comfyuiBase', cs.base || 'http://127.0.0.1:8188');
    setIf('#comfyuiAutostart', cs.autostart ? '1' : '0');
    setIf('#comfyuiWidth', cs.width || 672);
    setIf('#comfyuiHeight', cs.height || 384);
    setIf('#comfyuiLength', cs.length || 124);
    setIf('#comfyuiFps', cs.fps || 24);
    const csEl = $('#comfyuiStatus');
    if (csEl) {
      csEl.textContent = (cs.available
        ? ('已连接 · ' + (cs.base || '') + ' · ' + (cs.width || 672) + 'x' + (cs.height || 384))
        : (cs.message || 'ComfyUI 未启动'))
        + ' · 自动启动：' + (cs.autostart ? '开' : '关')
        + (cs.started_by_us ? ' · 由工作台启动' : '');
    }
    const shotsEl = $('#blenderShots');
    if (shotsEl && document.activeElement !== shotsEl) {
      shotsEl.value = JSON.stringify(bs.shots || {}, null, 2);
    }
    const list = $('#blenderBlendList');
    if (list) {
      list.innerHTML = (bd.blends || []).map(b => '<option value="' + esc(b) + '"></option>').join('');
    }
    const mcp = bd.mcp || {};
    const eff = bd.effective_mode === 'realtime' ? '实时模式' : '无头模式';
    $('#blenderEffectiveMode').textContent = eff;
    $('#blenderStatus').textContent = (bd.available
      ? ('可用 · ' + (bd.blender_version || 'Blender') + (bd.frames_count ? ' · 已找到 ' + bd.frames_count + ' 帧' : ''))
      : (bd.message || 'Blender 链路不可用')) + ' · 当前 ' + eff + ' · MCP ' + (mcp.reachable ? '已连接' : '未连接');

    const hybridProvider = ((S.health && S.health.video_providers) || []).find(p => p.id === 'hybrid_c') || {};
    const hs = (hybridProvider.detail && hybridProvider.detail.settings) || {};
    setIf('#hybridRoute', hs.route || 'auto');
    const upscaleEl = $('#hybridUpscale');
    if (upscaleEl && document.activeElement !== upscaleEl) upscaleEl.value = hs.upscale === false ? '0' : '1';
    const depthEl = $('#hybridUseDepth');
    if (depthEl && document.activeElement !== depthEl) depthEl.value = hs.use_depth === false ? '0' : '1';
    const hybridShotsEl = $('#hybridShots');
    if (hybridShotsEl && document.activeElement !== hybridShotsEl) {
      hybridShotsEl.value = JSON.stringify(hs.shots || {}, null, 2);
    }
    const hybridStatusEl = $('#hybridStatus');
    if (hybridStatusEl) {
      hybridStatusEl.textContent = hybridProvider.available === false
        ? (hybridProvider.status_message || 'H3 与 Blender 都不可用')
        : ('可用 · ' + (hybridProvider.status_message || 'H3 或 Blender 在线'));
    }
  }

  async function saveBlender() {
    let shots = {};
    const rawShots = $('#blenderShots').value.trim();
    if (rawShots) {
      try {
        shots = JSON.parse(rawShots);
      } catch (e) {
        toast('按镜头覆盖不是合法 JSON');
        return;
      }
    }
    const body = {
      exe: $('#blenderExe').value.trim(),
      project: $('#blenderProject').value.trim(),
      blend: $('#blenderBlend').value.trim(),
      engine: $('#blenderEngine').value,
      samples: Number($('#blenderSamples').value || 64),
      res: $('#blenderRes').value.trim() || '1920x1080',
      fps: Number($('#blenderFps').value || 24),
      start: Number($('#blenderStart').value || 1),
      end: Number($('#blenderEnd').value || 48),
      mode: $('#blenderMode').value,
      exec_mode: $('#blenderExecMode').value,
      frames_dir: $('#blenderFramesDir').value.trim(),
      camera: $('#blenderCamera').value.trim(),
      shots: shots
    };
    try {
      const data = await api('/api/settings/blender', { method: 'POST', body: JSON.stringify(body) });
      toast(data.status && data.status.available ? 'Blender 设置已保存' : '已保存，但 Blender 链路不可用');
      await loadHealth();
      renderSettings();
    } catch (e) {
      toast(e.message);
    }
  }

  async function saveHybrid() {
    let shots = {};
    const rawShots = $('#hybridShots').value.trim();
    if (rawShots) {
      try {
        shots = JSON.parse(rawShots);
      } catch (e) {
        toast('方案 C 按镜头覆盖不是合法 JSON');
        return;
      }
    }
    const body = {
      route: $('#hybridRoute').value || 'auto',
      upscale: $('#hybridUpscale').value === '1',
      use_depth: $('#hybridUseDepth').value === '1',
      target_height: 1080,
      fps: 30,
      shots: shots
    };
    try {
      const data = await api('/api/settings/hybrid', { method: 'POST', body: JSON.stringify(body) });
      toast(data.status && data.status.available ? '方案 C 设置已保存' : '已保存，但 H3 和 Blender 都不可用');
      await loadHealth();
      renderSettings();
    } catch (e) {
      toast(e.message);
    }
  }

  async function testBlenderMcp() {
    $('#blenderStatus').textContent = '正在检测 Blender MCP…';
    try {
      const data = await api('/api/blender/mcp-test', { method: 'POST' });
      const eff = data.effective_mode === 'realtime' ? '实时模式' : '无头模式';
      $('#blenderEffectiveMode').textContent = eff;
      $('#blenderStatus').textContent = (data.mcp && data.mcp.message ? data.mcp.message : '未连接') + ' · 当前 ' + eff;
      toast(data.mcp && data.mcp.reachable ? 'Blender MCP 已连接' : 'Blender MCP 未连接');
      await loadHealth();
    } catch (e) {
      $('#blenderStatus').textContent = '检测失败：' + e.message;
    }
  }

  async function testBlender() {
    if (!confirm('测试渲染会启动 Blender 渲染一帧，可能需要几十秒。继续吗？')) return;
    $('#blenderStatus').textContent = '正在渲染测试帧…';
    try {
      const data = await api('/api/blender/test', { method: 'POST' });
      const r = data.result || {};
      $('#blenderStatus').textContent = r.ok
        ? ('测试成功：' + (r.image || r.out || '') + ' · ' + (r.engine || '') + ' · ' + (r.duration_sec || 0) + 's')
        : ('测试失败：' + (r.error || '未知错误'));
    } catch (e) {
      $('#blenderStatus').textContent = '测试失败：' + e.message;
    }
  }

  async function saveVideoProvider() {
    if (!S.projectId) { toast('先建一个项目'); return; }
    const provider = $('#videoProviderSelect').value;
    if (!provider) { toast('先选择一个视频模型'); return; }
    await chooseVideoProvider(provider);
  }

  async function saveMinimax() {
    const base = $('#minimaxBase').value.trim();
    const model = $('#minimaxModel').value.trim() || 'MiniMax-H3';
    if (!base) { toast('先填写 MiniMax 本地接口地址'); return; }
    try {
      const data = await api('/api/settings/minimax', {
        method: 'POST', body: JSON.stringify({ base_url: base, model })
      });
      toast(data.status && data.status.reachable ? 'MiniMax 连接成功' : '已保存，但连接失败');
      await loadHealth();
      renderSettings();
    } catch (e) {
      toast(e.message);
    }
  }

  async function saveComfyui() {
    const body = {
      base_url: $('#comfyuiBase').value.trim() || 'http://127.0.0.1:8188',
      autostart: $('#comfyuiAutostart').value === '1',
      width: Number($('#comfyuiWidth').value || 672),
      height: Number($('#comfyuiHeight').value || 384),
      length: Number($('#comfyuiLength').value || 124),
      fps: Number($('#comfyuiFps').value || 24),
    };
    try {
      const data = await api('/api/settings/comfyui', {
        method: 'POST', body: JSON.stringify(body)
      });
      const st = data.status || {};
      toast(st.available ? 'ComfyUI 已连接' : (st.starting ? '已保存，ComfyUI 正在启动…' : '已保存'));
      await loadHealth();
      renderSettings();
    } catch (e) {
      toast(e.message);
    }
  }

  async function testComfyui() {
    try {
      const data = await api('/api/comfyui/test', { method: 'POST' });
      const st = data.status || {};
      toast(st.available ? ('ComfyUI 已连接：' + st.base) : (st.message || 'ComfyUI 未连接'));
      await loadHealth();
      renderSettings();
    } catch (e) {
      toast(e.message);
    }
  }

  async function saveProvider() {
    if (!S.projectId) { toast('先建一个项目'); return; }
    try {
      await api('/api/projects/' + encodeURIComponent(S.projectId) + '/provider', {
        method: 'POST', body: JSON.stringify({ provider: $('#providerSelect').value })
      });
      toast('已保存');
      await loadProject();
    } catch (e) {
      toast(e.message);
    }
  }

  async function resetSession() {
    if (!S.projectId) return;
    if (!confirm('清空这个项目的导演会话？不会删除任何文件。')) return;
    try {
      await api('/api/projects/' + encodeURIComponent(S.projectId) + '/reset-session', { method: 'POST' });
      toast('会话已清空');
    } catch (e) {
      toast(e.message);
    }
  }

  async function clearCodexQuota() {
    try {
      await api('/api/codex/clear-quota', { method: 'POST' });
      toast('已清除 Codex 额度限制，下次任务会重新尝试自动出图');
      await loadHealth();
    } catch (e) {
      toast(e.message);
    }
  }

  async function quoteSeedance() {
    try {
      const data = await api('/api/test/seedance', {
        method: 'POST', body: JSON.stringify({ confirm: false, duration: 5 })
      });
      S.seedanceQuote = data.quote;
      $('#seedanceTestResult').textContent = '测试报价：' + data.quote.model + ' · 5 秒 · 约 ¥' + data.quote.estimated_cost + '。确认后才会提交。';
      $('#confirmSeedanceBtn').disabled = false;
    } catch (e) {
      toast(e.message);
    }
  }

  async function confirmSeedance() {
    if (!confirm('确认提交一条 5 秒测试视频？可能产生真实费用。')) return;
    $('#confirmSeedanceBtn').disabled = true;
    $('#seedanceTestResult').textContent = '正在提交并等待视频，可能需要几分钟…';
    try {
      const data = await api('/api/test/seedance', {
        method: 'POST', body: JSON.stringify({ confirm: true, duration: 5 })
      });
      $('#seedanceTestResult').textContent = data.ok
        ? ('测试成功：' + (data.result.path || '已生成'))
        : ('测试失败：' + (data.result && data.result.error || data.error || '未知错误'));
    } catch (e) {
      $('#seedanceTestResult').textContent = '测试失败：' + e.message;
    } finally {
      $('#confirmSeedanceBtn').disabled = false;
    }
  }

  // ---------------- tabs & modals ----------------

  function setTab(tab) {
    S.tab = tab;
    $$('.tab').forEach(t => t.classList.toggle('active', t.dataset.tab === tab));
    $$('.tab-panel').forEach(p => p.classList.toggle('active', p.id === 'tab-' + tab));
    if (tab === 'videos') { renderVideos(); loadProject(); }
    if (tab === 'voiceover') { renderVoiceover(); loadTTSVoices(); }
    if (tab === 'images') { renderTasks(); loadProject(); }
    if (tab === 'files') { renderFiles(); loadProject(); }
    if (tab === 'settings') { renderSettings(); loadHealth(); }
  }

  function openModal() { $('#modal').classList.remove('hidden'); $('#fTitle').focus(); }
  function closeModal() { $('#modal').classList.add('hidden'); }
  function closePreview() {
    const v = $('#previewVideo');
    if (v) { try { v.pause(); } catch (e) {} }
    $('#preview').classList.add('hidden');
    $('#previewBody').innerHTML = '';
  }

  async function createProject(e) {
    e.preventDefault();
    const body = {
      title: $('#fTitle').value.trim(),
      idea: $('#fIdea').value.trim(),
      duration: Number($('#fDuration').value || 30),
      aspect: $('#fAspect').value,
      budget: Number($('#fBudget').value || 0),
      style: $('#fStyle').value.trim(),
      director_provider: $('#fProvider').value,
      video_provider: $('#fVideoProvider').value
    };
    if (!body.title) { toast('片名不能为空'); return; }
    if (!body.video_provider) {
      toast('先选择视频模型，再创建项目');
      $('#fVideoProvider').focus();
      return;
    }
    const providerMeta = videoProviderList().find(p => p.id === body.video_provider);
    if (providerMeta && providerMeta.available === false) {
      const ok = confirm(providerMeta.name + ' 当前不可用：' + (providerMeta.status_message || '') + '\n仍然创建吗？');
      if (!ok) { $('#fVideoProvider').focus(); return; }
    }
    try {
      const data = await api('/api/projects', { method: 'POST', body: JSON.stringify(body) });
      closeModal();
      $('#createForm').reset();
      await loadProjects();
      await openProject(data.project.id);
      setTab('director');
      toast('项目已创建，文件夹已建好');
    } catch (err) {
      toast(err.message);
    }
  }

  // ---------------- events ----------------

  document.addEventListener('click', async (e) => {
    const tabBtn = e.target.closest('.tab');
    if (tabBtn) { setTab(tabBtn.dataset.tab); return; }

    const jump = e.target.closest('[data-tab-jump]');
    if (jump) { setTab(jump.dataset.tabJump); return; }

    const vp = e.target.closest('[data-video-provider]');
    if (vp) { chooseVideoProvider(vp.dataset.videoProvider); return; }

    const videoTrigger = e.target.closest('[data-video]');
    if (videoTrigger) { e.preventDefault(); openVideo(videoTrigger.dataset.video); return; }

    const fsBtn = e.target.closest('#fullscreenVideoBtn');
    if (fsBtn) {
      const v = $('#previewVideo');
      if (v) {
        if (v.requestFullscreen) v.requestFullscreen().catch(() => {});
        else if (v.webkitEnterFullscreen) v.webkitEnterFullscreen();
      }
      return;
    }

    const action = e.target.closest('[data-action]');
    if (action) {
      const a = action.dataset.action;
      if (a === 'approve') await approveVideos();
      if (a === 'skip') await runStage({ skip_images: true });
      if (a === 'run') await runStage({});
      return;
    }

    const fileLink = e.target.closest('[data-file]');
    if (fileLink) { e.preventDefault(); showFileInViewer(fileLink.dataset.file); return; }

    const chatFileLink = e.target.closest('[data-file-view]');
    if (chatFileLink) { e.preventDefault(); openDocPreview(chatFileLink.dataset.fileView); return; }

    const copyTaskBtn = e.target.closest('[data-copy-task]');
    if (copyTaskBtn) { copyTaskPrompt(copyTaskBtn.dataset.copyTask); return; }

    const ttsBtn = e.target.closest('[data-tts-select]');
    if (ttsBtn) { selectTTS(ttsBtn.dataset.ttsSelect); return; }

    const retry = e.target.closest('[data-retry]');
    if (retry) { retryTask(retry.dataset.retry); return; }
  });

  $('#projectSelect').addEventListener('change', (e) => {
    const id = e.target.value;
    if (id) openProject(id);
    else { S.projectId = null; S.data = null; stopPolling(); renderDirector(); }
  });

  $('#newProjectBtn').addEventListener('click', openModal);
  $('#emptyCreateBtn').addEventListener('click', openModal);
  $('#closeModal').addEventListener('click', closeModal);
  $('#cancelCreate').addEventListener('click', closeModal);
  $('#createForm').addEventListener('submit', createProject);
  $('#modal').addEventListener('click', (e) => { if (e.target.id === 'modal') closeModal(); });

  $('#sendBtn').addEventListener('click', sendMessage);
  $('#chatInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMessage(); }
  });
  $('#nextBtn').addEventListener('click', nextStage);
  $('#runBtn').addEventListener('click', () => runStage({}));
  $('#skipImagesBtn').addEventListener('click', () => runStage({ skip_images: true }));
  $('#approveBtn').addEventListener('click', approveVideos);
  $('#refreshVideosBtn').addEventListener('click', () => {
    const list = $('#videoPreviewList');
    if (list) list.dataset.sig = '';
    renderVideos();
    loadProject();
  });

  $('#ttsFillCopyBtn').addEventListener('click', fillTTSCopy);
  $('#ttsGenerateBtn').addEventListener('click', generateTTS);
  $('#ttsVoiceList').addEventListener('change', (e) => {
    const input = e.target.closest('input[type=checkbox]');
    if (input) S.ttsChecked[input.value] = input.checked;
  });

  $('#recordBtn').addEventListener('click', toggleRecord);
  $('#uploadAudioBtn').addEventListener('click', () => {
    const file = $('#audioFile').files && $('#audioFile').files[0];
    uploadAudio(file);
  });
  $('#transcribeBtn').addEventListener('click', transcribeAgain);
  $('#voicePlanBtn').addEventListener('click', makeVoicePlan);

  $('#scanImagesBtn').addEventListener('click', scanImages);
  $('#refreshFilesBtn').addEventListener('click', () => loadProject());
  $('#refreshHealthBtn').addEventListener('click', loadHealth);
  $('#clearCodexQuotaBtn').addEventListener('click', clearCodexQuota);
  $('#saveProviderBtn').addEventListener('click', saveProvider);
  $('#saveVideoProviderBtn').addEventListener('click', saveVideoProvider);
  $('#saveMinimaxBtn').addEventListener('click', saveMinimax);
  $('#saveComfyuiBtn').addEventListener('click', saveComfyui);
  $('#testComfyuiBtn').addEventListener('click', testComfyui);
  $('#saveHybridBtn').addEventListener('click', saveHybrid);
  $('#saveBlenderBtn').addEventListener('click', saveBlender);
  $('#testBlenderBtn').addEventListener('click', testBlender);
  $('#testBlenderMcpBtn').addEventListener('click', testBlenderMcp);
  $('#resetSessionBtn').addEventListener('click', resetSession);
  $('#quoteSeedanceBtn').addEventListener('click', quoteSeedance);
  $('#confirmSeedanceBtn').addEventListener('click', confirmSeedance);

  $('#closePreview').addEventListener('click', closePreview);
  $('#preview').addEventListener('click', (e) => { if (e.target.id === 'preview') closePreview(); });

  // init
  loadHealth();
  loadProjects();
  setInterval(loadHealth, 60000);
})();
