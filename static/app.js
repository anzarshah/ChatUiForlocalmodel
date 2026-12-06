(() => {
  'use strict';

  // ------------------------------------------------------------------ tiny helpers
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const SVGNS = 'http://www.w3.org/2000/svg';

  function el(tag, attrs = {}, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === 'class') n.className = v;
      else if (k === 'text') n.textContent = v;
      else if (k.startsWith('on') && typeof v === 'function') n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? '' : v);
    }
    for (const kid of kids.flat(Infinity)) if (kid != null && kid !== false) n.append(kid);
    return n;
  }
  function icon(name) {
    const s = document.createElementNS(SVGNS, 'svg');
    const u = document.createElementNS(SVGNS, 'use');
    u.setAttribute('href', '#i-' + name);
    s.append(u);
    return s;
  }
  const store = {
    get(k, fb) { try { const v = localStorage.getItem(k); return v === null ? fb : JSON.parse(v); } catch { return fb; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* storage unavailable */ } },
  };
  const IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
  const fmtK = (n) => (n >= 1000 ? `${(n / 1000).toFixed(n >= 10000 ? 0 : 1).replace(/\.0$/, '')}k` : String(n));
  const fmtSecs = (s) => (s < 60 ? `${(+s).toFixed(1)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`);
  const hostOf = (url) => { try { return new URL(url).hostname.replace(/^www\./, ''); } catch { return url || ''; } };
  const fmtParams = (n) => (!n ? '' : n >= 1e9 ? `${(n / 1e9).toFixed(n >= 1e10 ? 0 : 1)}B` : `${Math.round(n / 1e6)}M`);
  function prettyModelFile(f) {
    const base = String(f).replace(/\.gguf$/i, '');
    const m = base.match(/^(.*?)[-.]((?:UD-)?(?:I?Q\d\w*|F16|BF16|F32|MXFP4\w*))$/i);
    return m ? { name: m[1], quant: m[2] } : { name: base, quant: '' };
  }

  let toastTimer;
  function toast(msg) {
    const t = $('#toast');
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove('show'), 2800);
  }

  async function api(path, opts = {}) {
    const init = { method: opts.method || 'GET', headers: {} };
    if (opts.body !== undefined) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(opts.body); }
    if (opts.form) init.body = opts.form;
    const res = await fetch(path, init);
    let data = null;
    try { data = await res.json(); } catch { /* not JSON */ }
    if (!res.ok) throw new Error((data && data.error) || `${res.status} ${res.statusText}`);
    return data;
  }

  async function copyText(text) {
    try { await navigator.clipboard.writeText(text); } catch {
      const ta = el('textarea'); ta.value = text; document.body.append(ta); ta.select(); document.execCommand('copy'); ta.remove();
    }
    toast('Copied');
  }

  // ------------------------------------------------------------------ state + elements
  const app = $('#app');
  const thread = $('#thread');
  const scroller = $('#scroller');
  const input = $('#input');
  const dialog = $('#settings');

  const S = {
    settings: null, personas: [], tools: [], server: null,
    chats: [], chatId: null, chat: null, messages: [],
    busy: false, controller: null, streamChatId: null, liveView: null,
    attachments: [], liveSpeed: null, lastSpeed: null,
  };

  // ------------------------------------------------------------------ markdown + math
  if (window.marked) marked.setOptions({ gfm: true, breaks: true });
  if (window.DOMPurify) {
    DOMPurify.addHook('afterSanitizeAttributes', (node) => {
      if (node.tagName === 'A') { node.setAttribute('target', '_blank'); node.setAttribute('rel', 'noopener noreferrer'); }
    });
  }

  function renderMarkdown(text) {
    // Pull math out first so Markdown doesn't eat the backslashes; never touch code.
    const math = [];
    const parts = text.split(/(```[\s\S]*?(?:```|$)|`[^`\n]+`)/g);
    for (let i = 0; i < parts.length; i += 2) {
      parts[i] = parts[i].replace(/\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)/g, (m, a, b, c) => {
        math.push({ tex: a ?? b ?? c, display: a !== undefined || b !== undefined });
        return `@@MATH${math.length - 1}@@`;
      });
    }
    const src = parts.join('');
    let html;
    if (window.marked && window.DOMPurify) html = DOMPurify.sanitize(marked.parse(src));
    else { const d = el('div'); d.textContent = src; html = d.innerHTML.replace(/\n/g, '<br>'); }
    if (math.length) {
      html = html.replace(/@@MATH(\d+)@@/g, (m, i) => {
        const { tex, display } = math[+i];
        if (window.katex) {
          try { return katex.renderToString(tex, { displayMode: display, throwOnError: false }); } catch { /* fall through */ }
        }
        const d = el('span'); d.textContent = display ? `\\[${tex}\\]` : `\\(${tex}\\)`; return d.innerHTML;
      });
    }
    return html;
  }

  function enhanceCode(root) {
    $$('pre > code', root).forEach((code) => {
      if (window.hljs && !code.dataset.highlighted) { try { hljs.highlightElement(code); } catch { /* ignore */ } }
      const pre = code.parentElement;
      if (!$('.copy-code', pre)) {
        const b = el('button', { type: 'button', class: 'copy-code', text: 'Copy' });
        b.addEventListener('click', async () => {
          await copyText(code.innerText);
          b.textContent = 'Copied'; setTimeout(() => { b.textContent = 'Copy'; }, 1200);
        });
        pre.append(b);
      }
    });
  }

  // ------------------------------------------------------------------ scrolling
  let stick = true;
  const nearBottom = () => scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 140;
  scroller.addEventListener('scroll', () => { stick = nearBottom(); }, { passive: true });
  function toBottom(force) { if (force || stick) scroller.scrollTop = scroller.scrollHeight; }

  // ------------------------------------------------------------------ sidebar & chat list
  const isNarrow = () => matchMedia('(max-width: 900px)').matches;
  function closeDrawer() { app.classList.remove('drawer'); }

  async function loadChats() {
    const q = $('#search').value.trim();
    try { S.chats = (await api('/api/chats' + (q ? `?q=${encodeURIComponent(q)}` : ''))).chats; } catch (e) { toast(e.message); return; }
    renderChatList();
  }

  function groupOf(ts) {
    const now = new Date();
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const t = ts * 1000;
    const day = 864e5;
    if (t >= start) return 'Today';
    if (t >= start - day) return 'Yesterday';
    if (t >= start - 6 * day) return 'Previous 7 days';
    if (t >= start - 29 * day) return 'Previous 30 days';
    return 'Older';
  }

  function renderChatList() {
    const list = $('#chat-list');
    list.innerHTML = '';
    if (S.storage === 'ephemeral') {
      list.append(el('div', { class: 'list-empty', text: 'Chats on this deployment reset when Vercel restarts the app. Add a database (DATABASE_URL) to keep them.' }));
    }
    if (!S.chats.length) {
      list.append(el('div', { class: 'list-empty', text: $('#search').value ? 'No chats match that search.' : 'Your chats will show up here.' }));
      return;
    }
    let current = '';
    for (const c of S.chats) {
      const g = c.pinned ? 'Pinned' : groupOf(c.updated_at);
      if (g !== current) { list.append(el('div', { class: 'group-label', text: g })); current = g; }
      list.append(chatItem(c));
    }
  }

  function chatItem(c) {
    const a = el('a', { class: `chat-item${c.id === S.chatId ? ' active' : ''}`, href: `#/c/${c.id}`, 'data-id': c.id });
    const t = el('span', { class: 't', text: c.title, title: c.title });
    const rename = el('button', { type: 'button', title: 'Rename', 'aria-label': 'Rename chat' }, icon('pencil'));
    const del = el('button', { type: 'button', title: 'Delete', 'aria-label': 'Delete chat' }, icon('trash'));
    const acts = el('span', { class: 'acts' }, rename, del);
    a.append(t, acts);
    rename.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); renameInline(a, t, c); });
    let timer;
    del.addEventListener('click', async (e) => {
      e.preventDefault(); e.stopPropagation();
      if (del.classList.contains('confirm')) { clearTimeout(timer); await deleteChat(c.id); return; }
      del.classList.add('confirm'); del.textContent = 'Delete'; acts.classList.add('armed');
      timer = setTimeout(() => { del.classList.remove('confirm'); del.textContent = ''; del.append(icon('trash')); acts.classList.remove('armed'); }, 3000);
    });
    a.addEventListener('click', closeDrawer);
    return a;
  }

  function renameInline(row, span, c) {
    const inp = el('input', { 'aria-label': 'Chat name' });
    inp.value = c.title;
    span.replaceWith(inp);
    inp.focus(); inp.select();
    let finished = false;
    const finish = async (save) => {
      if (finished) return; finished = true;
      const title = inp.value.trim();
      inp.replaceWith(span);
      if (save && title && title !== c.title) { try { await renameChat(c.id, title); } catch (e) { toast(e.message); } }
    };
    inp.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); });
    inp.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); finish(true); }
      if (e.key === 'Escape') { e.preventDefault(); finish(false); }
    });
    inp.addEventListener('blur', () => finish(true));
  }

  async function renameChat(id, title) {
    const { chat } = await api(`/api/chats/${id}`, { method: 'PATCH', body: { title } });
    const c = S.chats.find((x) => x.id === id);
    if (c) c.title = chat.title;
    if (id === S.chatId) { S.chat = chat; $('#chat-title').textContent = chat.title; }
    renderChatList();
  }

  async function deleteChat(id) {
    try { await api(`/api/chats/${id}`, { method: 'DELETE' }); } catch (e) { toast(e.message); return; }
    S.chats = S.chats.filter((x) => x.id !== id);
    if (id === S.chatId) newChat();
    renderChatList();
    toast('Chat deleted');
  }

  function highlightActive() {
    $$('.chat-item').forEach((n) => n.classList.toggle('active', n.dataset.id === S.chatId));
  }

  // ------------------------------------------------------------------ opening chats
  function route() {
    const m = location.hash.match(/^#\/c\/([\w-]+)/);
    if (m) openChat(m[1]); else newChat(false);
  }
  window.addEventListener('hashchange', route);

  async function openChat(id) {
    closeDrawer();
    let data;
    try { data = await api(`/api/chats/${id}`); } catch (e) { toast(e.message); newChat(); return; }
    S.chatId = id;
    S.chat = data.chat;
    S.messages = data.messages.filter((m) => !(m.role === 'assistant' && m.meta && m.meta.pending));
    renderThread();
    if (S.busy && S.streamChatId === id && S.liveView) thread.append(S.liveView.el);
    $('#chat-title').textContent = data.chat.title;
    setPersonaSelect(data.chat.persona_id);
    const lastSpeed = [...S.messages].reverse().find((m) => m.meta && m.meta.tok_s);
    if (lastSpeed && !S.busy) { S.lastSpeed = lastSpeed.meta.tok_s; paintMachine(); }
    highlightActive(); updateGauge(); updateSend();
    stick = true; toBottom(true);
  }

  function newChat(clearHash = true) {
    S.chatId = null; S.chat = null; S.messages = [];
    if (clearHash && location.hash) history.replaceState(null, '', location.pathname);
    renderThread();
    $('#chat-title').textContent = 'New chat';
    setPersonaSelect(S.settings && S.settings.default_persona_id);
    highlightActive(); updateGauge(); updateSend(); closeDrawer();
    input.focus();
  }

  function renderThread() {
    thread.innerHTML = '';
    $('#empty').hidden = S.messages.length > 0;
    S.messages.forEach((m, i) => {
      thread.append(m.role === 'user' ? userView(m) : assistantView(m, i === S.messages.length - 1).el);
    });
  }

  // ------------------------------------------------------------------ message views
  function fileChip(a) {
    const size = a.kind === 'text' && a.chars ? `${fmtK(a.chars)} chars${a.truncated ? ', cut to fit' : ''}` : '';
    return el('span', { class: 'chip', title: a.name }, icon('file'), el('span', { class: 'name', text: a.name }),
      size ? el('span', { class: 'size', text: size }) : null);
  }

  function userView(m) {
    const wrap = el('article', { class: 'msg user', 'data-id': m.id || '' });
    if (m.content) wrap.append(el('div', { class: 'bubble', text: m.content }));
    const atts = m.attachments || [];
    if (atts.length) {
      wrap.append(el('div', { class: 'att-row' }, atts.map((a) => (a.kind === 'image'
        ? el('img', { src: a.data_url, alt: a.name, title: a.name }) : fileChip(a)))));
    }
    const edit = el('button', { type: 'button', title: 'Edit and send again' }, icon('pencil'), 'Edit');
    const copy = el('button', { type: 'button', title: 'Copy message' }, icon('copy'), 'Copy');
    edit.addEventListener('click', () => startEdit(wrap, m));
    copy.addEventListener('click', () => copyText(m.content || ''));
    wrap.append(el('div', { class: 'msg-foot' }, edit, m.content ? copy : null));
    return wrap;
  }

  function startEdit(wrap, m) {
    if (S.busy) { toast('Wait for the current reply to finish.'); return; }
    if (!m.id) return;
    const ta = el('textarea', { 'aria-label': 'Edit message' });
    ta.value = m.content || '';
    const cancel = el('button', { type: 'button', class: 'btn ghost small', text: 'Cancel' });
    const save = el('button', { type: 'button', class: 'btn primary small', text: 'Send edited message' });
    const box = el('div', { class: 'edit-box' }, ta, el('div', {}, cancel, save));
    const bubble = $('.bubble', wrap);
    if (bubble) bubble.replaceWith(box); else wrap.prepend(box);
    $('.msg-foot', wrap).hidden = true;
    ta.focus();
    ta.setSelectionRange(ta.value.length, ta.value.length);
    cancel.addEventListener('click', () => wrap.replaceWith(userView(m)));
    save.addEventListener('click', () => {
      const content = ta.value.trim();
      if (!content && !(m.attachments || []).length) return;
      const idx = S.messages.indexOf(m);
      S.messages = S.messages.slice(0, idx + 1);
      m.content = content;
      let n = wrap.nextElementSibling;
      while (n) { const next = n.nextElementSibling; n.remove(); n = next; }
      wrap.replaceWith(userView(m));
      runChat({ mode: 'edit', messageId: m.id, content });
    });
    ta.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); save.click(); }
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); cancel.click(); }
    });
  }

  function makeAssistantShell() {
    const label = el('span', { class: 'work-label', text: 'Thinking' });
    const work = el('details', { class: 'work', hidden: true }, el('summary', {}, icon('chev'), label), el('ol', { class: 'work-steps' }));
    const answer = el('div', { class: 'answer' });
    const notices = el('div', { class: 'notices' });
    const foot = el('div', { class: 'msg-foot' });
    return {
      el: el('article', { class: 'msg assistant' }, work, answer, notices, foot),
      work, workLabel: label, stepsList: $('.work-steps', work), answer, notices, foot,
      steps: [], content: '', meta: {}, opened: false, collapsed: false, waitingText: 'Waiting for the model',
    };
  }

  function assistantView(m, isLast) {
    const v = makeAssistantShell();
    v.steps = m.steps || [];
    v.content = m.content || '';
    v.meta = m.meta || {};
    v.el.dataset.id = m.id || '';
    paintSteps(v, false);
    paintAnswer(v, false);
    enhanceCode(v.answer);
    for (const n of v.meta.notices || []) v.notices.append(el('div', { class: 'notice', text: n }));
    if (v.meta.error) showError(v, v.meta.error, isLast && !v.content.trim());
    finishFoot(v, m, isLast);
    return v;
  }

  const TOOL_ICON = { web_search: 'globe', read_webpage: 'page', calculator: 'calc', get_current_time: 'clock', run_python: 'code' };

  function toolRunningLabel(s) {
    const a = s.args || {};
    switch (s.name) {
      case 'web_search': return `Searching the web for “${a.query || ''}”`;
      case 'read_webpage': return `Reading ${hostOf(a.url)}`;
      case 'calculator': return `Calculating ${a.expression || ''}`;
      case 'get_current_time': return 'Checking the time';
      case 'run_python': return 'Running Python';
      default: return `Using ${s.name}`;
    }
  }

  function toolBody(s) {
    const body = el('div', { class: 'step-body' });
    const d = s.display || {};
    const a = s.args || {};
    if (s.name === 'web_search' && d.results) {
      body.append(el('ul', { class: 'results' }, d.results.map((r) => el('li', {},
        el('a', { href: r.url, target: '_blank', rel: 'noopener noreferrer', text: r.title || r.url }),
        el('span', { class: 'host', text: hostOf(r.url) }),
        r.snippet ? el('p', { text: r.snippet }) : null))));
    } else if (s.name === 'read_webpage') {
      const url = d.url || a.url;
      if (url) body.append(el('a', { href: url, target: '_blank', rel: 'noopener noreferrer', text: d.title || url }));
      if (d.chars) body.append(el('p', { class: 'hint', text: `${fmtK(d.chars)} characters read` }));
    } else if (s.name === 'run_python') {
      body.append(el('pre', { text: a.code || d.code || '' }));
      if (d.stdout) body.append(el('pre', { text: d.stdout }));
      if (d.stderr) body.append(el('pre', { class: 'err', text: d.stderr }));
    } else if (s.name === 'calculator') {
      body.append(el('pre', { text: d.result != null ? `${d.expression} = ${d.result}` : (a.expression || '') }));
    } else {
      body.append(el('pre', { text: d.now || JSON.stringify(a, null, 2) }));
    }
    if (s.status === 'done' && !s.ok) body.prepend(el('p', { class: 'hint', text: s.summary || 'The tool failed.' }));
    return body;
  }

  function stepNode(s) {
    if (s.kind === 'think') return el('li', { class: 'step-think', 'data-kind': 'think', text: s.text || '' });
    const li = el('li', { class: 'step-tool', 'data-kind': 'tool', 'data-tid': s.id || '' });
    const head = el('button', { type: 'button', 'aria-expanded': 'false' }, icon(TOOL_ICON[s.name] || 'spark'), el('span'), icon('chev'));
    $$('svg', head)[1].classList.add('chev');
    head.addEventListener('click', () => {
      const open = li.classList.toggle('open');
      head.setAttribute('aria-expanded', String(open));
    });
    li.append(head);
    updateStepNode(li, s);
    return li;
  }

  function updateStepNode(li, s) {
    if (s.kind === 'think') {
      if (li.textContent !== s.text) li.textContent = s.text;
      return;
    }
    const status = s.status === 'running' ? 'running' : s.ok === false ? 'fail' : 'done';
    li.classList.toggle('running', status === 'running');
    li.classList.toggle('fail', status === 'fail');
    $('button > span', li).textContent = status === 'running' ? `${toolRunningLabel(s)}…` : (s.summary || toolRunningLabel(s));
    if (li.dataset.status !== status) {
      li.dataset.status = status;
      const old = $('.step-body', li);
      const body = toolBody(s);
      if (old) old.replaceWith(body); else li.append(body);
    }
  }

  function workLabel(v, live) {
    const tools = v.steps.filter((s) => s.kind === 'tool');
    const running = tools.find((s) => s.status === 'running');
    if (live && running) return `${toolRunningLabel(running)}…`;
    if (live && !v.content.trim()) return 'Thinking…';
    const parts = [];
    const secs = v.meta.think_secs ?? v.thinkSecs;
    if (v.steps.some((s) => s.kind === 'think')) parts.push(secs ? `Thought for ${fmtSecs(secs)}` : 'Thought it through');
    const n = (name) => tools.filter((t) => t.name === name && t.ok !== false).length;
    const failed = tools.filter((t) => t.ok === false).length;
    if (n('web_search')) parts.push(n('web_search') > 1 ? `searched the web ${n('web_search')} times` : 'searched the web');
    if (n('read_webpage')) parts.push(`read ${n('read_webpage')} page${n('read_webpage') > 1 ? 's' : ''}`);
    if (n('calculator')) parts.push('calculated');
    if (n('run_python')) parts.push(n('run_python') > 1 ? `ran Python ${n('run_python')} times` : 'ran Python');
    if (n('get_current_time')) parts.push('checked the time');
    if (failed) parts.push(`${failed} tool call${failed > 1 ? 's' : ''} failed`);
    const s = parts.join(', ');
    return s.charAt(0).toUpperCase() + s.slice(1);
  }

  function paintSteps(v, live) {
    if (!v.steps.length) { v.work.hidden = true; return; }
    v.work.hidden = false;
    const list = v.stepsList;
    v.steps.forEach((s, i) => {
      const li = list.children[i];
      if (!li || li.dataset.kind !== s.kind || (s.kind === 'tool' && li.dataset.tid !== (s.id || ''))) {
        const node = stepNode(s);
        if (li) list.replaceChild(node, li); else list.append(node);
      } else {
        updateStepNode(li, s);
      }
    });
    while (list.children.length > v.steps.length) list.lastChild.remove();
    const working = live && (!v.content.trim() || v.steps.some((s) => s.status === 'running'));
    v.work.classList.toggle('live', working);
    v.workLabel.textContent = workLabel(v, live);
    if (live) {
      if (!v.opened) { v.work.open = true; v.opened = true; }
      if (v.opened && !v.collapsed && v.content.trim() && !v.steps.some((s) => s.status === 'running')) {
        v.work.open = false; v.collapsed = true;
      }
      const lastThink = list.lastElementChild;
      if (lastThink && lastThink.classList.contains('step-think')) lastThink.scrollTop = lastThink.scrollHeight;
    }
  }

  function paintAnswer(v, live) {
    if (!v.content.trim()) {
      v.answer.innerHTML = '';
      if (live && !v.steps.length) {
        v.answer.append(el('div', { class: 'waiting' }, el('span', { class: 'cursor' }), v.waitingText));
      }
      return;
    }
    v.answer.innerHTML = renderMarkdown(v.content);
    if (live && !v.steps.some((s) => s.status === 'running')) {
      let last = v.answer;
      while (last.lastElementChild && last.tagName !== 'PRE' && !last.classList.contains('katex')) last = last.lastElementChild;
      last.classList.add('cursor');
    }
  }

  function statsText(meta) {
    let s = '';
    const toks = meta.usage && meta.usage.completion_tokens;
    if (meta.tok_s && toks) s = `${meta.tok_s} tok/s, ${toks} tokens in ${fmtSecs(meta.elapsed)}`;
    else if (meta.elapsed != null) s = fmtSecs(meta.elapsed);
    if (meta.stopped) s = s ? `${s}, stopped` : 'Stopped';
    return s;
  }

  function finishFoot(v, m, isLast) {
    v.foot.innerHTML = '';
    const meta = m.meta || {};
    const stats = statsText(meta);
    if (stats) v.foot.append(el('span', { class: 'stats', text: stats, title: meta.model_file ? `Model file: ${meta.model_file}` : null }));
    if ((m.content || '').trim()) {
      const copy = el('button', { type: 'button', title: 'Copy answer' }, icon('copy'), 'Copy');
      copy.addEventListener('click', () => copyText(m.content));
      v.foot.append(copy);
    }
    if (isLast) {
      const regen = el('button', { type: 'button', class: 'regen', title: 'Write a new answer' }, icon('redo'), 'Regenerate');
      regen.addEventListener('click', () => runChat({ mode: 'regenerate' }));
      v.foot.append(regen);
    }
  }

  function showError(v, message, canRetry) {
    const box = el('div', { class: 'error-box' }, el('div', { text: message }));
    if (canRetry) {
      const b = el('button', { type: 'button', class: 'btn small' }, icon('redo'), 'Try again');
      b.addEventListener('click', () => runChat({ mode: 'regenerate' }));
      box.append(b);
    }
    v.notices.after(box);
  }

  // ------------------------------------------------------------------ the chat stream
  async function runChat({ mode = 'send', content = '', attachments = [], messageId = null }) {
    if (S.busy) return;
    const startedOnNewChat = !S.chatId;
    $('#empty').hidden = true;
    let tempUser = null;
    let userEl = null;
    if (mode === 'send') {
      tempUser = { id: null, role: 'user', content, attachments };
      S.messages.push(tempUser);
      userEl = userView(tempUser);
      thread.append(userEl);
    } else if (mode === 'regenerate') {
      while (S.messages.length && S.messages[S.messages.length - 1].role === 'assistant') S.messages.pop();
      const nodes = $$('.msg', thread);
      for (let i = nodes.length - 1; i >= 0 && nodes[i].classList.contains('assistant'); i--) nodes[i].remove();
    }
    $$('.regen', thread).forEach((n) => n.remove());

    const v = makeAssistantShell();
    thread.append(v.el);
    S.liveView = v;
    S.busy = true;
    S.streamChatId = S.chatId;
    S.liveSpeed = null;
    paintMachine(); updateSend();
    stick = true; toBottom(true);

    const t0 = performance.now();
    let firstAt = null;
    let count = 0;
    let lastSpeedPaint = 0;
    let saved = null;
    let error = null;
    const waitTimer = setInterval(() => {
      if (!v.content && !v.steps.length) {
        v.waitingText = `Waiting for the model, ${Math.round((performance.now() - t0) / 1000)} s`;
        paintAnswer(v, true);
      }
    }, 1000);
    let raf = 0;
    const schedule = () => {
      if (raf) return;
      raf = requestAnimationFrame(() => { raf = 0; paintSteps(v, true); paintAnswer(v, true); toBottom(); });
    };
    const tick = () => {
      const now = performance.now();
      if (firstAt === null) firstAt = now;
      count += 1;
      if (now - firstAt > 1000 && now - lastSpeedPaint > 500) {
        S.liveSpeed = count / ((now - firstAt) / 1000);
        lastSpeedPaint = now;
        paintMachine();
      }
    };
    const addThink = (text) => {
      if (!v.thinkStart) v.thinkStart = performance.now();
      const last = v.steps[v.steps.length - 1];
      if (last && last.kind === 'think') last.text += text; else v.steps.push({ kind: 'think', text });
    };

    const handle = (ev) => {
      switch (ev.type) {
        case 'meta':
          S.streamChatId = ev.chat_id;
          if (startedOnNewChat && S.chatId === null) {
            S.chatId = ev.chat_id;
            S.chat = { id: ev.chat_id, title: ev.title, persona_id: ev.persona_id };
            history.replaceState(null, '', `#/c/${ev.chat_id}`);
          }
          if (S.chatId === ev.chat_id) $('#chat-title').textContent = ev.title;
          if (ev.user_message && tempUser) { Object.assign(tempUser, ev.user_message); userEl.dataset.id = ev.user_message.id; }
          loadChats().then(highlightActive);
          break;
        case 'reasoning': addThink(ev.text); tick(); break;
        case 'content':
          if (v.thinkStart && !v.thinkSecs && ev.text.trim()) v.thinkSecs = (performance.now() - v.thinkStart) / 1000;
          v.content += ev.text; tick();
          break;
        case 'reclassify': {
          const n = Math.min(ev.chars, v.content.length);
          const moved = v.content.slice(v.content.length - n);
          v.content = v.content.slice(0, v.content.length - n);
          addThink(moved);
          break;
        }
        case 'tool_start': v.steps.push({ kind: 'tool', id: ev.id, name: ev.name, args: ev.args, status: 'running' }); break;
        case 'tool_end': {
          const s = v.steps.find((x) => x.kind === 'tool' && x.id === ev.id && x.status === 'running');
          if (s) Object.assign(s, { status: 'done', ok: ev.ok, summary: ev.summary, display: ev.display, ms: ev.ms });
          break;
        }
        case 'notice': v.notices.append(el('div', { class: 'notice', text: ev.message })); break;
        case 'error': error = ev.message; break;
        case 'done': saved = ev.message; break;
        default: break;
      }
      schedule();
    };

    S.controller = new AbortController();
    try {
      const res = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: S.controller.signal,
        body: JSON.stringify({
          chat_id: S.chatId, mode, content, attachments, message_id: messageId,
          options: { think: $('#think').checked, tools: $('#tools').checked, persona_id: $('#persona').value },
        }),
      });
      if (!res.ok) {
        let msg = `${res.status} ${res.statusText}`;
        try { msg = (await res.json()).error || msg; } catch { /* ignore */ }
        throw new Error(msg);
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let nl;
        while ((nl = buf.indexOf('\n')) >= 0) {
          const line = buf.slice(0, nl).trim();
          buf = buf.slice(nl + 1);
          if (!line) continue;
          let ev;
          try { ev = JSON.parse(line); } catch { continue; }
          handle(ev);
        }
      }
    } catch (e) {
      if (e.name === 'AbortError') v.meta.stopped = true;
      else error = (e && e.message) || String(e);
    }

    clearInterval(waitTimer);
    if (raf) { cancelAnimationFrame(raf); raf = 0; }
    if (saved) {
      v.meta = saved.meta || {};
      v.steps = saved.steps || v.steps;
      v.content = saved.content || '';
      v.el.dataset.id = saved.id;
    }
    v.steps.forEach((s) => { if (s.status === 'running') Object.assign(s, { status: 'done', ok: false, summary: 'Interrupted' }); });
    const msg = saved || { id: null, role: 'assistant', content: v.content.trim(), steps: v.steps, meta: v.meta };
    if (S.chatId && S.chatId === S.streamChatId && (saved || msg.content || msg.steps.length)) S.messages.push(msg);

    paintSteps(v, false);
    paintAnswer(v, false);
    enhanceCode(v.answer);
    if (error) showError(v, error, !v.content.trim());
    else if (!v.content.trim() && !v.meta.stopped && !v.steps.length) showError(v, 'The model sent back an empty reply.', true);
    finishFoot(v, msg, true);

    S.busy = false;
    S.controller = null;
    S.liveView = null;
    S.liveSpeed = null;
    if (msg.meta && msg.meta.tok_s) S.lastSpeed = msg.meta.tok_s;
    paintMachine(); updateGauge(); updateSend();
    toBottom();
    loadChats().then(highlightActive);
    if (!isNarrow()) input.focus();
  }

  async function stop() {
    if (!S.busy) return;
    const id = S.streamChatId;
    if (!id) { if (S.controller) S.controller.abort(); return; }
    try { await api(`/api/chats/${id}/stop`, { method: 'POST' }); } catch { /* fall back below */ }
    setTimeout(() => { if (S.busy && S.controller) S.controller.abort(); }, 4000);
  }

  // ------------------------------------------------------------------ composer
  function autosize() {
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight, 260)}px`;
    updateSend();
  }

  function updateSend() {
    const btn = $('#send');
    const here = S.busy && (S.streamChatId === S.chatId || (!S.chatId && !S.streamChatId));
    btn.classList.toggle('busy', here);
    if (S.busy && !here) { btn.disabled = true; btn.title = 'Another chat is still answering'; return; }
    btn.disabled = !S.busy && !input.value.trim() && !S.attachments.some((a) => !a.loading);
    btn.title = S.busy ? 'Stop (Esc)' : 'Send (Enter)';
  }

  function send() {
    if (S.busy) {
      if (S.streamChatId === S.chatId || !S.chatId) stop();
      return;
    }
    if (S.attachments.some((a) => a.loading)) { toast('Still reading an attachment'); return; }
    const content = input.value.trim();
    const attachments = S.attachments.map(({ name, kind, text, data_url, chars, truncated }) => ({ name, kind, text, data_url, chars, truncated }));
    if (!content && !attachments.length) return;
    S.attachments = [];
    renderChips();
    input.value = '';
    autosize();
    runChat({ mode: 'send', content, attachments });
  }

  $('#composer').addEventListener('submit', (e) => { e.preventDefault(); send(); });
  input.addEventListener('input', autosize);
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && !isNarrow()) { e.preventDefault(); send(); }
  });

  // attachments
  function renderChips() {
    const box = $('#chips');
    box.innerHTML = '';
    for (const a of S.attachments) {
      const chip = el('span', { class: `chip${a.loading ? ' loading' : ''}`, title: a.name });
      chip.append(a.kind === 'image' && a.data_url ? el('img', { src: a.data_url, alt: '' }) : icon('file'));
      chip.append(el('span', { class: 'name', text: a.name }));
      if (!a.loading && a.kind === 'text') chip.append(el('span', { class: 'size', text: `${fmtK(a.chars)} chars${a.truncated ? ', cut to fit' : ''}` }));
      const rm = el('button', { type: 'button', title: 'Remove', 'aria-label': `Remove ${a.name}` }, icon('x'));
      rm.addEventListener('click', () => { S.attachments = S.attachments.filter((x) => x !== a); renderChips(); updateSend(); });
      chip.append(rm);
      box.append(chip);
    }
  }

  async function imageToDataURL(file) {
    const url = URL.createObjectURL(file);
    try {
      const img = await new Promise((resolve, reject) => {
        const i = new Image();
        i.onload = () => resolve(i);
        i.onerror = () => reject(new Error("couldn't read that image"));
        i.src = url;
      });
      const scale = Math.min(1, 1600 / Math.max(img.naturalWidth, img.naturalHeight));
      const c = el('canvas');
      c.width = Math.max(1, Math.round(img.naturalWidth * scale));
      c.height = Math.max(1, Math.round(img.naturalHeight * scale));
      const ctx = c.getContext('2d');
      ctx.fillStyle = '#fff';
      ctx.fillRect(0, 0, c.width, c.height);
      ctx.drawImage(img, 0, 0, c.width, c.height);
      return c.toDataURL('image/jpeg', 0.86);
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  async function addFiles(files) {
    for (const f of files) {
      if (S.attachments.length >= 10) { toast('Up to 10 attachments per message'); break; }
      const isImage = (f.type || '').startsWith('image/');
      if (isImage && S.server && S.server.vision === false) {
        toast(`This model can't see images, so ${f.name || 'the image'} wasn't attached.`);
        continue;
      }
      const item = { name: f.name || 'pasted-image.png', kind: isImage ? 'image' : 'text', loading: true };
      S.attachments.push(item);
      renderChips(); updateSend();
      try {
        if (isImage) {
          item.data_url = await imageToDataURL(f);
        } else {
          const form = new FormData();
          form.append('file', f, item.name);
          Object.assign(item, await api('/api/extract', { method: 'POST', form }));
        }
        item.loading = false;
      } catch (e) {
        S.attachments = S.attachments.filter((a) => a !== item);
        toast(`${item.name}: ${e.message}`);
      }
      renderChips(); updateSend();
    }
  }

  $('#attach').addEventListener('click', () => $('#file-input').click());
  $('#file-input').addEventListener('change', (e) => { addFiles([...e.target.files]); e.target.value = ''; });
  input.addEventListener('paste', (e) => {
    const files = [...((e.clipboardData && e.clipboardData.files) || [])];
    if (files.length) { e.preventDefault(); addFiles(files); }
  });
  const hasFiles = (e) => [...((e.dataTransfer && e.dataTransfer.types) || [])].includes('Files');
  let dragDepth = 0;
  window.addEventListener('dragenter', (e) => { if (hasFiles(e)) { e.preventDefault(); dragDepth += 1; $('#drop').classList.add('show'); } });
  window.addEventListener('dragover', (e) => { if (hasFiles(e)) e.preventDefault(); });
  window.addEventListener('dragleave', (e) => {
    if (!hasFiles(e)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) $('#drop').classList.remove('show');
  });
  window.addEventListener('drop', (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dragDepth = 0;
    $('#drop').classList.remove('show');
    addFiles([...e.dataTransfer.files]);
  });

  // dictation (Chrome, Edge, Safari)
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (Recognition) {
    const mic = $('#mic');
    mic.hidden = false;
    let rec = null;
    mic.addEventListener('click', () => {
      if (rec) { rec.stop(); return; }
      rec = new Recognition();
      rec.lang = navigator.language || 'en-US';
      rec.interimResults = true;
      rec.continuous = true;
      const base = input.value ? `${input.value.replace(/\s*$/, '')} ` : '';
      rec.onresult = (e) => {
        let text = '';
        for (const r of e.results) text += r[0].transcript;
        input.value = base + text;
        autosize();
      };
      rec.onerror = (e) => toast(e.error === 'not-allowed' ? 'Microphone access is blocked for this page.' : `Dictation stopped (${e.error}).`);
      rec.onend = () => { rec = null; mic.classList.remove('recording'); mic.title = 'Dictate'; };
      rec.start();
      mic.classList.add('recording');
      mic.title = 'Stop dictation';
    });
  }

  // switches are saved as defaults
  function saveToggle(key, value) { api('/api/settings', { method: 'PUT', body: { [key]: value } }).then((r) => { S.settings = r.settings; }).catch(() => {}); }
  $('#think').addEventListener('change', (e) => saveToggle('think', e.target.checked));
  $('#tools').addEventListener('change', (e) => {
    saveToggle('tools_on', e.target.checked);
    if (e.target.checked && S.settings && !Object.values(S.settings.tools).some(Boolean)) {
      toast('No tools are turned on yet. Choose them in Settings, Tools.');
    }
  });

  // starters
  $$('.starters button').forEach((b) => b.addEventListener('click', () => {
    input.value = b.dataset.prompt;
    autosize();
    if (b.dataset.tools && !$('#tools').checked) { $('#tools').checked = true; saveToggle('tools_on', true); }
    if (b.dataset.attach) { $('#file-input').click(); input.focus(); return; }
    send();
  }));

  // ------------------------------------------------------------------ top bar
  function fillPersonaSelects() {
    for (const sel of [$('#persona'), $('#s-default-persona')]) {
      const cur = sel.value;
      sel.innerHTML = '';
      for (const p of S.personas) sel.append(el('option', { value: p.id, text: p.name }));
      if (cur && S.personas.some((p) => p.id === cur)) sel.value = cur;
    }
  }
  function setPersonaSelect(id) {
    const sel = $('#persona');
    const fallback = (S.settings && S.settings.default_persona_id) || (S.personas[0] && S.personas[0].id);
    sel.value = S.personas.some((p) => p.id === id) ? id : fallback;
  }
  $('#persona').addEventListener('change', async (e) => {
    const id = e.target.value;
    const name = (S.personas.find((p) => p.id === id) || {}).name;
    if (!S.chatId) { toast(`New chat will use ${name}`); return; }
    try {
      await api(`/api/chats/${S.chatId}`, { method: 'PATCH', body: { persona_id: id } });
      if (S.chat) S.chat.persona_id = id;
      toast(`This chat now uses ${name}`);
    } catch (err) { toast(err.message); }
  });

  function startTitleEdit() {
    if (!S.chatId) return;
    const h = $('#chat-title');
    if ($('input', h)) return;
    const inp = el('input', { 'aria-label': 'Chat name' });
    inp.value = (S.chat && S.chat.title) || h.textContent;
    h.textContent = '';
    h.append(inp);
    inp.focus(); inp.select();
    let finished = false;
    const finish = async (save) => {
      if (finished) return; finished = true;
      const title = inp.value.trim();
      h.textContent = (S.chat && S.chat.title) || '';
      if (save && title && title !== (S.chat && S.chat.title)) { try { await renameChat(S.chatId, title); } catch (e) { toast(e.message); } }
    };
    inp.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); finish(true); }
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); finish(false); }
    });
    inp.addEventListener('blur', () => finish(true));
  }
  $('#chat-title').addEventListener('click', startTitleEdit);
  $('#chat-title').addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target.id === 'chat-title') startTitleEdit(); });

  $('#export').addEventListener('click', () => {
    if (!S.chatId) { toast('Send a message first'); return; }
    location.href = `/api/chats/${S.chatId}/export`;
  });

  let delTimer;
  $('#delete-chat').addEventListener('click', async (e) => {
    const b = e.currentTarget;
    if (!S.chatId) { toast('Nothing to delete yet'); return; }
    if (b.classList.contains('on')) { clearTimeout(delTimer); b.classList.remove('on'); await deleteChat(S.chatId); return; }
    b.classList.add('on');
    toast('Click the trash again to delete this chat');
    delTimer = setTimeout(() => b.classList.remove('on'), 3000);
  });

  $('#new-chat').addEventListener('click', () => newChat());
  $('#hide-sidebar').addEventListener('click', () => { app.classList.add('collapsed'); store.set('sidebar', 'collapsed'); });
  $('#show-sidebar').addEventListener('click', () => {
    if (isNarrow()) app.classList.add('drawer');
    else { app.classList.remove('collapsed'); store.set('sidebar', 'open'); }
  });
  $('#scrim').addEventListener('click', closeDrawer);
  let searchTimer;
  $('#search').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadChats, 200); });

  document.addEventListener('keydown', (e) => {
    const mod = e.metaKey || e.ctrlKey;
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName);
    if (mod && e.key.toLowerCase() === 'k') { e.preventDefault(); newChat(); }
    else if (e.key === 'Escape' && !dialog.open) { if (S.busy) stop(); else closeDrawer(); }
    else if (e.key === '/' && !typing && !dialog.open) { e.preventDefault(); input.focus(); }
  });

  // ------------------------------------------------------------------ model server status
  function paintMachine(d) {
    d = d || S.server || {};
    const led = $('#led');
    const state = $('#machine-state');
    if (S.busy) { led.className = 'led busy'; state.textContent = 'Generating'; }
    else if (d.ok) { led.className = 'led ok'; state.textContent = 'Connected'; }
    else if (d.error) { led.className = 'led bad'; state.textContent = 'Not connected'; }
    else { led.className = 'led'; state.textContent = 'Checking the model server'; }
    const file = $('#machine-file');
    file.innerHTML = '';
    file.title = '';
    if (d.ok && d.model_file) {
      const p = prettyModelFile(d.model_file);
      file.append(p.name, el('small', { text: [p.quant, d.n_params ? `${fmtParams(d.n_params)} parameters` : ''].filter(Boolean).join(', ') }));
      file.title = d.model_file;
    } else if (d.ok) {
      file.append(d.model || 'Model', el('small', { text: 'This server doesn’t report its model file' }));
    } else if (d.error) {
      file.append(el('small', { text: d.error }));
    } else {
      file.textContent = '–';
    }
    $('#m-ctx').textContent = d.n_ctx ? fmtK(d.n_ctx) : '–';
    $('#m-vision').textContent = d.vision === true ? 'Yes' : d.vision === false ? 'No' : '–';
    const speed = S.liveSpeed || S.lastSpeed;
    $('#m-speed').textContent = speed ? `${(+speed).toFixed(1)} tok/s` : '–';
    paintEmpty();
  }

  function paintEmpty() {
    const sub = $('#empty-sub');
    const d = S.server;
    if (d && d.ok && d.model_file) {
      const p = prettyModelFile(d.model_file);
      sub.textContent = `Running ${p.name}${p.quant ? ` (${p.quant})` : ''} on your PC.${d.n_ctx ? ` It can hold about ${fmtK(d.n_ctx)} tokens of conversation.` : ''}`;
    } else if (d && d.ok) {
      sub.textContent = `Connected to ${d.model}.`;
    } else {
      sub.textContent = 'Not connected yet. The panel at the bottom left shows why; Settings has the server URL and key.';
    }
  }

  async function checkHealth() {
    if (!S.busy) { $('#led').className = 'led'; $('#machine-state').textContent = 'Checking the model server'; }
    let d;
    try { d = await api('/api/health', { method: 'POST', body: {} }); } catch (e) { d = { ok: false, error: e.message }; }
    S.server = d.ok ? d : { ok: false, error: d.error };
    if (d.ok) fillModelList(d.models);
    paintMachine();
    updateGauge();
    return d;
  }
  $('#machine').addEventListener('click', () => checkHealth());

  function fillModelList(models) {
    const list = $('#model-list');
    list.innerHTML = '';
    for (const m of models || []) list.append(el('option', { value: m }));
  }

  function updateGauge() {
    const g = $('#gauge');
    const n = S.server && S.server.n_ctx;
    const last = [...S.messages].reverse().find((m) => m.role === 'assistant' && m.meta && m.meta.usage && m.meta.usage.prompt_tokens);
    const used = last ? (last.meta.usage.prompt_tokens || 0) + (last.meta.usage.completion_tokens || 0) : 0;
    if (!n || !used) { g.hidden = true; return; }
    const pct = Math.min(1, used / n);
    g.hidden = false;
    $('#gauge-fill').style.width = `${(pct * 100).toFixed(1)}%`;
    $('#gauge-text').textContent = `${fmtK(used)} / ${fmtK(n)}`;
    g.classList.toggle('warn', pct >= 0.75 && pct < 0.92);
    g.classList.toggle('full', pct >= 0.92);
    g.title = `This chat uses about ${fmtK(used)} of the model's ${fmtK(n)}-token context window.${pct >= 0.75 ? ' Start a new chat soon so older messages still fit.' : ''}`;
  }

  // ------------------------------------------------------------------ settings dialog
  const TOOL_HELP = {
    web_search: 'Searches the web (DuckDuckGo and other engines). The model sees titles, links and snippets.',
    read_webpage: 'Opens a page or PDF the model picks and reads its main text. Addresses on your own network are blocked.',
    calculator: 'Exact arithmetic and math functions, so the model doesn’t do sums in its head.',
    get_current_time: 'The current date and time in any time zone.',
    run_python: 'Lets the model write a Python script, run it and read the output.',
  };

  function selectTab(name) {
    $$('.tabs button').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.tab === name)));
    $$('.tab-panel').forEach((p) => { p.hidden = p.dataset.panel !== name; });
  }
  $$('.tabs button').forEach((b) => b.addEventListener('click', () => selectTab(b.dataset.tab)));

  function personaCard(p) {
    const card = el('div', { class: 'persona-card', 'data-id': p.id || '' });
    const name = el('input', { placeholder: 'Name', 'aria-label': 'Persona name', maxlength: '60' });
    name.value = p.name || '';
    const del = el('button', { type: 'button', class: 'icon-btn danger-hover', title: 'Remove persona' }, icon('trash'));
    del.addEventListener('click', () => {
      if ($$('.persona-card').length <= 1) { toast('Keep at least one persona'); return; }
      card.remove();
    });
    const prompt = el('textarea', { placeholder: 'System prompt: who the model should be and how it should answer', 'aria-label': 'System prompt' });
    prompt.value = p.prompt || '';
    card.append(el('div', { class: 'row' }, name, del), prompt);
    return card;
  }
  $('#add-persona').addEventListener('click', () => {
    const c = personaCard({ name: '', prompt: '' });
    $('#persona-editor').append(c);
    $('input', c).focus();
  });

  function renderToolList() {
    const box = $('#tool-list');
    box.innerHTML = '';
    for (const t of S.tools) {
      const id = `tool-${t.name}`;
      const cb = el('input', { type: 'checkbox', id, value: t.name });
      cb.checked = !!S.settings.tools[t.name] && t.available !== false;
      cb.disabled = t.available === false;
      const row = el('label', { class: 'tool-row', for: id }, cb, el('b', { text: t.label }), el('p', { text: TOOL_HELP[t.name] || t.description }));
      if (t.available === false) {
        row.append(el('p', { class: 'warn', text: 'Not available on the Vercel deployment. It works when you run the app on your Mac.' }));
      } else if (t.name === 'run_python') {
        row.append(el('p', { class: 'warn', text: 'The code runs on this Mac under your user account, in a temporary folder with a 30-second limit. Only turn this on if you’re comfortable with that.' }));
      }
      box.append(row);
    }
  }

  function openSettings(tab = 'connection') {
    const s = S.settings;
    const d = (S.server && S.server.defaults) || {};
    $('#s-url').value = s.base_url || '';
    $('#s-url').placeholder = s.env.base_url || 'https://your-tunnel.ngrok-free.dev/v1';
    $('#s-key').value = '';
    $('#s-key').placeholder = s.has_key ? 'Saved. Type a new key to replace it' : 'Paste the key from api-key.txt';
    $('#s-key-hint').textContent = s.key_source === 'env' ? 'Using the key from your .env file.'
      : s.key_source === 'settings' ? 'Using the key saved in this app.' : 'No key set yet.';
    $('#s-model').value = s.model || '';
    $('#s-model').placeholder = s.env.model || 'qwen3.6';
    $('#s-temp').value = s.temperature ?? '';
    $('#s-temp').placeholder = d.temperature != null ? `Server default ${d.temperature}` : 'Server default';
    $('#s-topp').value = s.top_p ?? '';
    $('#s-topp').placeholder = d.top_p != null ? `Server default ${d.top_p}` : 'Server default';
    $('#s-max').value = s.max_tokens ?? '';
    fillPersonaSelects();
    $('#s-default-persona').value = s.default_persona_id;
    const editor = $('#persona-editor');
    editor.innerHTML = '';
    S.personas.forEach((p) => editor.append(personaCard(p)));
    renderToolList();
    $('#s-test-result').hidden = true;
    $('#s-status').textContent = '';
    selectTab(tab);
    dialog.showModal();
  }

  async function testConnection() {
    const box = $('#s-test-result');
    box.hidden = false;
    box.className = 'test-result';
    box.textContent = 'Testing…';
    const draft = { base_url: $('#s-url').value.trim(), api_key: $('#s-key').value.trim(), model: $('#s-model').value.trim() };
    let d;
    try { d = await api('/api/health', { method: 'POST', body: { draft } }); } catch (e) { d = { ok: false, error: e.message }; }
    box.innerHTML = '';
    if (!d.ok) { box.className = 'test-result bad'; box.textContent = d.error; return; }
    box.className = 'test-result ok';
    fillModelList(d.models);
    box.append(el('b', { text: 'Connected.' }));
    const rows = [
      ['Model file', d.model_file || 'Not reported'],
      ['Server name', (d.models || []).join(', ') || d.alias],
      ['Context window', d.n_ctx ? `${d.n_ctx.toLocaleString()} tokens` : null],
      ['Parameters', d.n_params ? fmtParams(d.n_params) : null],
      ['Reads images', d.vision === true ? 'Yes' : d.vision === false ? 'No' : null],
      ['Server defaults', d.defaults && Object.keys(d.defaults).length ? Object.entries(d.defaults).map(([k, v]) => `${k.replace('_', '-')} ${v}`).join(', ') : null],
      ['Build', d.build],
    ].filter(([, v]) => v);
    box.append(el('dl', {}, rows.map(([k, v]) => [el('dt', { text: k }), el('dd', { text: String(v) })])));
    if (!d.model_listed) {
      box.append(el('p', { class: 'hint', text: `The server calls its model “${(d.models || [])[0]}”. llama-server ignores the name you send, so this is only a label.` }));
    }
  }

  async function saveSettings() {
    const body = {
      base_url: $('#s-url').value.trim(),
      model: $('#s-model').value.trim(),
      temperature: $('#s-temp').value,
      top_p: $('#s-topp').value,
      max_tokens: $('#s-max').value,
      default_persona_id: $('#s-default-persona').value,
      tools: Object.fromEntries($$('#tool-list input').map((i) => [i.value, i.checked])),
    };
    const key = $('#s-key').value.trim();
    if (key) body.api_key = key;
    const personas = $$('.persona-card').map((c) => ({ id: c.dataset.id, name: $('input', c).value, prompt: $('textarea', c).value }));
    try {
      S.personas = (await api('/api/personas', { method: 'PUT', body: { personas } })).personas;
      if (!S.personas.some((p) => p.id === body.default_persona_id)) body.default_persona_id = S.personas[0].id;
      S.settings = (await api('/api/settings', { method: 'PUT', body })).settings;
    } catch (e) {
      $('#s-status').textContent = e.message;
      return;
    }
    fillPersonaSelects();
    setPersonaSelect(S.chat ? S.chat.persona_id : S.settings.default_persona_id);
    dialog.close();
    toast('Settings saved');
    checkHealth();
  }

  $('#open-settings').addEventListener('click', () => { closeDrawer(); openSettings(); });
  $('#s-test').addEventListener('click', testConnection);
  $('#s-close').addEventListener('click', () => dialog.close());
  $('#s-cancel').addEventListener('click', () => dialog.close());
  $('#settings-form').addEventListener('submit', (e) => { e.preventDefault(); saveSettings(); });

  // ------------------------------------------------------------------ start
  (async function boot() {
    $('#kbd-new').textContent = IS_MAC ? '⌘K' : 'Ctrl K';
    if (store.get('sidebar', 'open') === 'collapsed' && !isNarrow()) app.classList.add('collapsed');
    let b;
    try { b = await api('/api/bootstrap'); } catch (e) { toast(`Couldn't load the app: ${e.message}`); return; }
    S.settings = b.settings;
    S.personas = b.personas;
    S.tools = b.tools;
    S.server = b.server;
    S.storage = b.storage;
    fillPersonaSelects();
    $('#think').checked = S.settings.think !== false;
    $('#tools').checked = !!S.settings.tools_on;
    paintMachine();
    route();
    loadChats();
    autosize();
    const d = await checkHealth();
    if (!d.ok && !S.settings.base_url && !S.settings.env.base_url) openSettings('connection');
  })();
})();
