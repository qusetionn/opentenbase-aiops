/* OpenTenBase AIOps 平台 前端逻辑 */
const $ = (s) => document.querySelector(s);
const $$ = (s) => document.querySelectorAll(s);

const api = async (path, opts = {}) => {
  const r = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  });
  try { return await r.json(); }
  catch { return { ok: false, error: `HTTP ${r.status}` }; }
};
const post = (p, body) => api(p, { method: 'POST', body: JSON.stringify(body ?? {}) });
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

/* ---------- 极简 Markdown 渲染 ---------- */
function md(text) {
  if (!text) return '';
  const blocks = [];
  let t = String(text).replace(/\r/g, '');
  t = t.replace(/```(\w*)\n([\s\S]*?)```/g, (_, lang, code) => {
    blocks.push(`<pre><code>${esc(code.replace(/\n$/, ''))}</code></pre>`);
    return `\u0000${blocks.length - 1}\u0000`;
  });
  t = esc(t);
  t = t.replace(/^#### (.*)$/gm, '<h4>$1</h4>')
       .replace(/^### (.*)$/gm, '<h3>$1</h3>')
       .replace(/^## (.*)$/gm, '<h2>$1</h2>')
       .replace(/^# (.*)$/gm, '<h2>$1</h2>');
  t = t.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
       .replace(/`([^`]+)`/g, '<code>$1</code>');
  t = t.replace(/^\s*[-*] (.*)$/gm, '<li>$1</li>');
  t = t.replace(/^\s*(\d+)\. (.*)$/gm, '<li>$2</li>');
  t = t.replace(/(<li>[\s\S]*?<\/li>)(?!\s*<li>)/g, (m) => `<ul>${m}</ul>`);
  const parts = t.split(/\n{2,}/).map((p) => {
    if (/^\s*<(h\d|ul|pre|table|blockquote)/.test(p)) return p;
    if (!p.trim()) return '';
    return `<p>${p.replace(/\n/g, '<br>')}</p>`;
  });
  let out = parts.join('\n');
  out = out.replace(/\u0000(\d+)\u0000/g, (_, i) => blocks[+i]);
  return out;
}
const mdBox = (text) => `<div class="md">${md(text)}</div>`;
const srcPill = (s) => s === 'llm' ? '<span class="src-pill llm">大模型生成</span>'
  : s === 'vision' ? '<span class="src-pill llm">视觉模型生成</span>'
  : '<span class="src-pill">规则引擎生成</span>';
const lvBadge = (lv) => `<span class="badge badge-${lv === 'ok' ? 'ok' : lv === 'warn' ? 'warn' : 'crit'}">${
  { ok: '正常', warn: '隐患', critical: '严重', unknown: '未知' }[lv] || lv}</span>`;

/* ---------- 视图切换 ---------- */
$$('.nav-item').forEach((b) => b.addEventListener('click', () => {
  $$('.nav-item').forEach((x) => x.classList.remove('active'));
  b.classList.add('active');
  $$('.view').forEach((v) => v.classList.remove('active'));
  $(`#view-${b.dataset.view}`).classList.add('active');
}));

/* ---------- 启动：元信息 ---------- */
async function loadMeta() {
  const m = await api('/api/meta');
  if (!m.ok) {
    $('#llm-badge').textContent = '后端未连接';
    $('#llm-badge').className = 'badge badge-crit';
    $('#cluster-badge').textContent = m.error || '';
    return;
  }
  const llm = m.llm;
  $('#llm-badge').className = 'badge ' + (llm.enabled ? (llm.calls && llm.failures === llm.calls ? 'badge-warn' : 'badge-ok') : 'badge-warn');
  $('#llm-badge').textContent = llm.enabled ? `LLM ${llm.model} 就绪` : 'LLM 未启用（走规则引擎）';
  const up = Object.entries(m.cluster.ping).filter(([, v]) => v.ok).length;
  $('#cluster-badge').textContent = `节点 ${up}/3 连通 · 知识库 ${m.knowledge.count} 条`;
  $('#kb-count').textContent = `${m.knowledge.count} 条案例`;
  $('#ov-version').textContent = (m.cluster.version || '').split(' on ')[0];

  // 总览卡片
  $('#ov-cards').innerHTML = `
    <div class="stat"><div class="k">集群节点</div><div class="v">${m.cluster.nodes.length}</div>
      <div class="m">${Object.entries(m.cluster.ping).map(([k, v]) => `${k} ${v.ok ? '✓' : '✗'}`).join(' · ')}</div></div>
    <div class="stat"><div class="k">知识库案例</div><div class="v">${m.knowledge.count}</div>
      <div class="m">${m.knowledge.categories.length} 个分类</div></div>
    <div class="stat"><div class="k">LLM 调用</div><div class="v">${llm.calls}</div>
      <div class="m">${llm.prompt_tokens + llm.completion_tokens} tokens · 失败 ${llm.failures}</div></div>
    <div class="stat"><div class="k">慢查询采样</div><div class="v">${m.sampler.samples}</div>
      <div class="m">${m.sampler.running ? '运行中' : '未启动'} · 最近 ${m.sampler.last_tick || '—'}</div></div>`;

  $('#ov-nodes').innerHTML = m.cluster.nodes.map((n) => `
    <div class="node-row">
      <span><b>${esc(n.node_name)}</b> · ${n.node_type === 'C' ? '协调节点 CN' : n.node_type === 'D' ? '数据节点 DN' : '全局事务管理 GTM'}</span>
      <span>${esc(n.node_host)}:${n.node_port} · forward ${n.node_forward_port}</span>
      <span class="badge ${n.node_forward_port || n.node_type === 'G' ? 'badge-ok' : 'badge-crit'}">${n.node_forward_port || n.node_type === 'G' ? '已注册' : 'forward=0'}</span>
    </div>`).join('');

  $('#ov-cap').innerHTML = [
    ['智能问答', `知识库 ${m.knowledge.count} 条真实运维案例，错误码精确匹配 + TF-IDF 检索，LLM 生成回答`],
    ['健康巡检', '12 项检查，加权评分 + 严重项一票否决，LLM 生成巡检报告'],
    ['会话诊断', '逐节点采集 pg_locks 还原阻塞链，检测空闲事务、死锁日志、冗余索引'],
    ['慢查询诊断', 'EXPLAIN (ANALYZE, BUFFERS) + 规则判读（重分布/全表扫/排序落盘/估算偏差）'],
    ['SQL 审核', '静态规则 + 计划审核双层，DML 无 WHERE 直接拦截'],
    ['多模态输入', '文本 / 日志 / 截图三种通道（截图需配置视觉模型）'],
  ].map(([t, d]) => `<div class="cap"><div class="t">${t}</div><div class="d">${d}</div></div>`).join('');

  $('#qa-chips').innerHTML = [
    'ERROR: (42P10) Unique index of distributed table must contain the distribution column',
    '分片表一插入数据连接就断了，日志里有 forward port 0',
    'psql: command not found',
    '排序的时候出现 Sort Disk 落盘',
    '两个会话卡住了，怎么查锁',
    'SELECT DISTINCT 在分布式下很慢',
  ].map((q) => `<div class="chip">${esc(q.slice(0, 46))}${q.length > 46 ? '…' : ''}</div>`).join('');
  $$('#qa-chips .chip').forEach((c, i) => c.addEventListener('click', () => {
    $('#qa-input').value = [
      'ERROR: (42P10) Unique index of distributed table must contain the distribution column',
      '分片表一插入数据连接就断了，日志里有 forward port 0',
      'psql: command not found',
      '排序的时候出现 Sort Disk 落盘',
      '两个会话卡住了，怎么查锁',
      'SELECT DISTINCT 在分布式下很慢'][i];
    doQA();
  }));
}
loadMeta();

/* ================= 健康巡检 ================= */
$('#btn-health').addEventListener('click', async () => {
  const b = $('#btn-health'); b.disabled = true;
  $('#health-result').innerHTML = `<div class="card"><span class="spin"></span> 正在巡检 12 项…</div>`;
  const r = await post(`/api/health/report?use_llm=${$('#health-llm').checked}`);
  b.disabled = false;
  if (!r.ok) { $('#health-result').innerHTML = `<div class="err">${esc(r.error)}</div>`; return; }
  const h = r.result;
  const c = h.counts;
  $('#health-result').innerHTML = `
    <div class="card">
      <div style="display:flex;align-items:center;gap:22px;flex-wrap:wrap">
        <div><div class="tiny">健康分</div>
          <div class="score-big" style="color:${h.level === 'ok' ? 'var(--ok)' : h.level === 'warn' ? 'var(--warn)' : 'var(--crit)'}">${h.score}</div>
          <div class="tiny">${h.capped ? `原始分 ${h.raw_score}，存在严重项已一票否决` : '加权得分'}</div></div>
        <div style="flex:1;min-width:220px">
          <div>${lvBadge(h.level)} &nbsp; <span class="tiny">正常 ${c.ok} · 隐患 ${c.warn} · 严重 ${c.critical} · 未知 ${c.unknown}</span></div>
          <div class="bar"><i style="width:${h.score}%;background:${h.level === 'ok' ? 'var(--ok)' : h.level === 'warn' ? 'var(--warn)' : 'var(--crit)'}"></i></div>
          <div class="tiny">${esc(h.cluster.version.split(' on ')[0])} · 巡检时间 ${esc(h.generated_at)}</div>
        </div>
      </div>
    </div>
    <div class="card"><div class="card-head"><h2>AI 巡检报告</h2>${srcPill(r.narrative_source)}</div>
      ${mdBox(r.narrative)}</div>
    <div class="card"><div class="card-head"><h2>检查项明细</h2><span class="tag">${h.checks.length} 项</span></div>
      ${h.checks.map((i) => `<div class="check-row">
        <div class="dot ${i.level}"></div>
        <div style="flex:1">
          <div class="check-name">${esc(i.name)} ${lvBadge(i.level)} <span class="tiny">权重 ${i.weight} · 得分 ${i.score}</span></div>
          <div class="check-val">${esc(i.value)}</div>
          ${i.detail ? `<div class="check-detail">${esc(i.detail)}</div>` : ''}
          ${i.advice ? `<div class="check-advice">→ ${esc(i.advice)}</div>` : ''}
        </div></div>`).join('')}
    </div>`;
});

/* ================= 会话诊断 ================= */
$('#btn-session').addEventListener('click', async () => {
  const b = $('#btn-session'); b.disabled = true;
  $('#session-result').innerHTML = `<div class="card"><span class="spin"></span> 正在逐个节点采集 pg_locks…</div>`;
  const r = await post(`/api/sessions/diagnose?use_llm=${$('#session-llm').checked}`);
  b.disabled = false;
  if (!r.ok) { $('#session-result').innerHTML = `<div class="err">${esc(r.error)}</div>`; return; }
  const pairs = r.blocking_pairs || [];
  const tree = (r.blocking_tree || []).map((n) => renderTree(n, 0)).join('');
  $('#session-result').innerHTML = `
    <div class="kv">
      <div class="i"><div class="k">阻塞关系</div><div class="v" style="color:${pairs.length ? 'var(--crit)' : 'var(--ok)'}">${pairs.length}</div></div>
      <div class="i"><div class="k">空闲事务</div><div class="v">${(r.idle_transactions || []).length}</div></div>
      <div class="i"><div class="k">历史死锁</div><div class="v">${(r.deadlocks || {}).count ?? 0}</div></div>
      <div class="i"><div class="k">重复索引</div><div class="v">${(r.index_waste || {}).duplicate_count ?? 0}</div></div>
      <div class="i"><div class="k">未使用索引</div><div class="v">${(r.index_waste || {}).unused_count ?? 0}</div></div>
    </div>
    ${tree ? `<div class="card"><div class="card-head"><h2>阻塞树</h2></div>${tree}</div>` : ''}
    ${pairs.length ? `<div class="card"><div class="card-head"><h2>阻塞详情</h2></div>
      <table class="t"><tr><th>节点</th><th>被阻塞</th><th>等待</th><th>等待对象</th><th>已等待</th><th>阻塞源</th></tr>
      ${pairs.map((p) => `<tr><td>${esc(p.node)}</td><td>pid ${p.blocked_pid}<br><span class="tiny">${esc(p.blocked_state)}</span></td>
        <td>${esc(p.locktype)}/${esc(p.mode)}</td><td>${esc(p.locked_object)}</td><td>${p.wait_s}s</td>
        <td>pid ${p.blocking_pid}<br><span class="tiny">${esc(p.blocking_state)} · 事务 ${p.blocker_xact_s}s</span></td></tr>`).join('')}
      </table></div>` : ''}
    <div class="card"><div class="card-head"><h2>AI 处置建议</h2>${srcPill(r.narrative_source)}</div>${mdBox(r.narrative)}</div>
    ${renderIndexWaste(r.index_waste)}
    ${(r.errors || []).length ? `<div class="card"><div class="err">${(r.errors || []).map(esc).join('<br>')}</div></div>` : ''}`;
});

function renderTree(n, depth) {
  const pad = '&nbsp;'.repeat(depth * 6);
  let h = `<div style="font-family:var(--mono);font-size:12.5px;padding:3px 0">${pad}🔒 <b>pid ${n.pid}</b> <span class="tiny">阻塞源</span></div>`;
  for (const w of n.waits || []) {
    h += `<div style="font-family:var(--mono);font-size:12.5px;padding:3px 0">${pad}&nbsp;&nbsp;└─▶ <b>pid ${w.pid}</b> 等 ${esc(w.lock)} · ${esc(w.object)} · ${w.wait_s}s</div>`;
    if (w.next && w.next.waits && w.next.waits.length) h += renderTree(w.next, depth + 2);
  }
  return h;
}

function renderIndexWaste(iw) {
  if (!iw) return '';
  const dups = iw.duplicates || [], unused = iw.unused || [];
  if (!dups.length && !unused.length) return '';
  return `<div class="card"><div class="card-head"><h2>索引体检</h2><span class="tag">总计 ${iw.total_indexes} 个索引</span></div>
    ${dups.length ? `<div class="muted" style="margin-bottom:8px">重复索引（保留一个即可）</div>
      <table class="t"><tr><th>表</th><th>列</th><th>索引</th><th>建议删除</th></tr>
      ${dups.map((g) => `<tr><td>${esc(g.table)}</td><td>${esc(g.columns)}</td>
        <td>${g.indexes.map((x) => esc(x.name) + ` <span class="tiny">${(x.bytes / 1024) | 0}kB</span>`).join('<br>')}</td>
        <td>${g.suggest_drop.map(esc).join(', ')}</td></tr>`).join('')}</table>` : ''}
    ${unused.length ? `<div class="muted" style="margin:10px 0 8px">未使用索引（从未被扫描，共 ${(iw.unused_bytes / 1024) | 0} kB）</div>
      <table class="t"><tr><th>表</th><th>索引</th><th>大小</th><th>表扫描次数</th></tr>
      ${unused.slice(0, 12).map((u) => `<tr><td>${esc(u.table)}</td><td>${esc(u.index)}</td><td>${(u.bytes / 1024) | 0} kB</td><td>${u.table_seq_scan}</td></tr>`).join('')}</table>` : ''}
  </div>`;
}

/* ================= 慢查询 ================= */
$('#btn-slow').addEventListener('click', async () => {
  const sql = $('#slow-sql').value.trim();
  if (!sql) return;
  const b = $('#btn-slow'); b.disabled = true;
  $('#slow-result').innerHTML = `<div class="card"><span class="spin"></span> 正在取执行计划并分析…</div>`;
  const r = await post('/api/slow/diagnose', { sql, use_llm: $('#slow-llm').checked, with_analyze: $('#slow-analyze').checked });
  b.disabled = false;
  if (!r.ok) { $('#slow-result').innerHTML = `<div class="err">${esc(r.error)}</div>`; return; }
  $('#slow-result').innerHTML = `
    <div class="kv">
      <div class="i"><div class="k">实际耗时</div><div class="v">${r.execution_ms ?? '—'} <span class="tiny">ms</span></div></div>
      <div class="i"><div class="k">严重程度</div><div class="v" style="color:${r.severity === 'high' ? 'var(--crit)' : r.severity === 'mid' ? 'var(--warn)' : 'var(--ok)'}">${r.severity}</div></div>
      <div class="i"><div class="k">规则命中</div><div class="v">${r.findings.length}</div></div>
    </div>
    <div class="card"><div class="card-head"><h2>规则引擎判读</h2></div>
      ${r.findings.map((f) => `<div class="check-row"><div class="dot ${f.level === 'high' ? 'critical' : f.level === 'mid' ? 'warn' : 'ok'}"></div>
        <div style="flex:1"><div class="check-name">${esc(f.title)}</div>
          <div class="check-detail">${esc(f.evidence)}</div>
          <div class="check-advice">→ ${esc(f.advice)}</div></div></div>`).join('')}
    </div>
    <div class="card"><div class="card-head"><h2>AI 优化建议</h2>${srcPill(r.narrative_source)}</div>${mdBox(r.narrative)}</div>
    <div class="card"><div class="card-head"><h2>执行计划</h2><span class="tag">${$('#slow-analyze').checked ? 'EXPLAIN ANALYZE' : 'EXPLAIN'}</span></div>
      <div class="md"><pre><code>${esc((r.plan_analyze || r.plan || '').slice(0, 9000))}</code></pre></div></div>
    ${(r.errors || []).length ? `<div class="card"><div class="err">${r.errors.map(esc).join('<br>')}</div></div>` : ''}`;
});

$('#btn-log').addEventListener('click', async () => {
  $('#log-result').innerHTML = `<span class="spin"></span> 读取日志…`;
  const r = await api('/api/slow/log?limit=40');
  if (!r.ok || !r.available) { $('#log-result').innerHTML = `<div class="err">${esc(r.error || '日志不可用')}</div>`; return; }
  if (!r.count) { $('#log-result').innerHTML = `<div class="muted">日志里没有 duration 记录。先点「把阈值调到 300ms」再跑一条慢 SQL。</div>`; return; }
  $('#log-result').innerHTML = `<table class="t"><tr><th>节点</th><th>时间</th><th>耗时</th><th>语句</th></tr>
    ${r.items.slice(0, 30).map((i) => `<tr><td>${esc(i.node)}</td><td>${esc(i.time)}</td><td>${i.duration_ms.toFixed(1)} ms</td>
      <td>${esc(i.statement)}${i.is_fragment ? ' <span class="tag">Remote Fragment</span>' : ''}</td></tr>`).join('')}</table>
    <div class="tiny">OpenTenBase 把查询拆成 fragment 下发，DN 日志只记录 "Remote Fragment"，原始 SQL 不会出现在日志里（本集群未安装 pg_stat_statements）。因此日志通道用于发现耗时热点，SQL 级归因请用上方的手动分析。</div>`;
});

$('#btn-enablelog').addEventListener('click', async () => {
  const r = await post('/api/slow/enable-log', { threshold_ms: 300 });
  alert(r.ok ? `已调整：${(r.reloaded || []).join(', ')}` : `部分失败：${JSON.stringify(r.failed || r.error)}`);
});

/* ================= SQL 审核 ================= */
$('#btn-audit').addEventListener('click', async () => {
  const sql = $('#audit-sql').value.trim();
  if (!sql) return;
  const b = $('#btn-audit'); b.disabled = true;
  $('#audit-result').innerHTML = `<div class="card"><span class="spin"></span> 审核中…</div>`;
  const r = await post('/api/audit', { sql, use_llm: $('#audit-llm').checked });
  b.disabled = false;
  if (!r.ok) { $('#audit-result').innerHTML = `<div class="err">${esc(r.error)}</div>`; return; }
  const color = { block: 'var(--crit)', warn: 'var(--warn)', pass: 'var(--ok)', pass_with_notes: 'var(--info)' }[r.verdict];
  const label = { block: '🚫 拦截', warn: '⚠️ 警告', pass: '✅ 通过', pass_with_notes: 'ℹ️ 通过（有提示）' }[r.verdict];
  $('#audit-result').innerHTML = `
    <div class="card"><div style="display:flex;gap:22px;align-items:center;flex-wrap:wrap">
      <div><div class="tiny">审核结论</div><div style="font-size:26px;font-weight:800;color:${color}">${label}</div></div>
      <div style="flex:1;min-width:200px"><div class="tiny">风险分 ${r.risk_score} · 阻断 ${r.blocking_count} · 警告 ${r.warn_count}</div>
        <div class="bar"><i style="width:${r.risk_score}%;background:${color}"></i></div></div>
    </div></div>
    <div class="card"><div class="card-head"><h2>审核发现</h2></div>
      ${r.findings.map((f) => `<div class="check-row"><div class="dot ${f.level === 'block' ? 'critical' : f.level === 'warn' ? 'warn' : 'ok'}"></div>
        <div style="flex:1"><div class="check-name">${esc(f.title)} ${f.blocking ? '<span class="badge badge-crit">阻断</span>' : ''}</div>
          <div class="check-detail">${esc(f.detail)}</div>
          <div class="check-advice">→ ${esc(f.advice)}</div></div></div>`).join('')}
    </div>
    <div class="card"><div class="card-head"><h2>AI 审核意见</h2>${srcPill(r.narrative_source)}</div>${mdBox(r.narrative)}</div>
    ${r.plan ? `<div class="card"><div class="card-head"><h2>执行计划</h2></div><div class="md"><pre><code>${esc(r.plan.slice(0, 6000))}</code></pre></div></div>` : ''}`;
});
$$('[data-sample]').forEach((b) => b.addEventListener('click', () => { $('#audit-sql').value = b.dataset.sample; }));

/* ================= 智能问答 ================= */
let qaMode = 'text';
$$('.tab').forEach((t) => t.addEventListener('click', () => {
  $$('.tab').forEach((x) => x.classList.remove('active'));
  t.classList.add('active');
  qaMode = t.dataset.mode;
  $('#qa-image-row').classList.toggle('hidden', qaMode !== 'image');
  $('#qa-input').placeholder = qaMode === 'log'
    ? '粘贴报错日志，平台会自动抽取 ERROR/FATAL/DETAIL 等关键行再提问'
    : qaMode === 'image' ? '在下方选择截图文件；可在此补充说明'
    : '例如：ERROR: (42P10) Unique index of distributed table must contain the distribution column';
}));

async function doQA() {
  const b = $('#btn-qa'); b.disabled = true;
  $('#qa-result').innerHTML = `<div class="card"><span class="spin"></span> 检索知识库并生成回答…</div>`;
  let r;
  if (qaMode === 'image') {
    const f = $('#qa-image').files[0];
    if (!f) { $('#qa-result').innerHTML = `<div class="err">请先选择一张图片</div>`; b.disabled = false; return; }
    const fd = new FormData(); fd.append('file', f); fd.append('hint', $('#qa-input').value);
    const resp = await fetch('/api/qa/image', { method: 'POST', body: fd });
    r = await resp.json();
  } else {
    const useLlm = $('#qa-llm').checked;
    const val = $('#qa-input').value.trim();
    if (!val) { $('#qa-result').innerHTML = `<div class="err">请输入内容</div>`; b.disabled = false; return; }
    r = await post(qaMode === 'log' ? '/api/qa/log' : '/api/qa/ask',
      qaMode === 'log' ? { log_text: val, use_llm: useLlm } : { question: val, use_llm: useLlm });
  }
  b.disabled = false;
  if (!r.ok) {
    $('#qa-result').innerHTML = `<div class="err">${esc(r.error)}${r.hint ? '<div class="tiny">' + esc(r.hint) + '</div>' : ''}</div>`;
    return;
  }
  $('#qa-result').innerHTML = `
    ${(r.sources || []).length ? `<div class="card"><div class="card-head"><h2>知识库命中</h2>
      <span class="tag">置信度 ${r.retrieval_confidence ?? 0}</span></div>
      ${r.sources.map((s) => `<div class="hit"><span class="tag">${esc(s.id)}</span>
        <b>${esc(s.title)}</b><span class="tiny">${esc(s.category)} · 得分 ${s.score}</span>
        ${s.code_hit ? '<span class="badge badge-ok">报错码精确命中</span>' : ''}</div>`).join('')}
      ${(r.detected_codes || []).length ? `<div class="tiny">识别到的错误码：${r.detected_codes.map((c) => `<code>${esc(c)}</code>`).join(' ')}</div>` : ''}
    </div>` : ''}
    <div class="card"><div class="card-head"><h2>回答</h2>${srcPill(r.source)}</div>${mdBox(r.answer)}</div>`;
}
$('#btn-qa').addEventListener('click', doQA);

/* 首次进入自动跑一次巡检，方便演示 */
setTimeout(() => $('#btn-health').click(), 400);
