(() => {
  'use strict';

  const $ = (s) => document.querySelector(s);
  const thread = $('#thread');
  const scroller = $('#scroller');
  const empty = $('#empty');
  const input = $('#input');
  const sendBtn = $('#send');
  const form = $('#composer');
  const thinkToggle = $('#think-toggle');
  const statusBtn = $('#status');
  const statusDot = $('#status-dot');
  const statusText = $('#status-text');
  const dialog = $('#settings');

  const SETTINGS_KEY = 'llmchat.settings.v1';
  const CHAT_KEY = 'llmchat.chat.v1';

  // localStorage can be unavailable (private mode, blocked storage) — never let that break the app.
  const store = {
    get(k, fallback) {
      try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : fallback; } catch { return fallback; }
    },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* ignore */ } },
  };

  const settings = Object.assign(
    { base_url: '', api_key: '', model: '', system: '', temperature: null, think: true },
    store.get(SETTINGS_KEY, {}),
  );
  let serverConfig = { base_url: '', model: 'qwen3.6', has_key: false };
  let messages = store.get(CHAT_KEY, []); // [{role, content, think?, thinkLabel?, meta?}]
  let busy = false;
  let controller = null;
  let stick = true; // keep scrolled to the bottom while streaming unless the user scrolls up

  const persist = () => store.set(CHAT_KEY, messages);
  const overrides = () => ({ base_url: settings.base_url, api_key: settings.api_key, model: settings.model });
  const modelName = () => settings.model || serverConfig.model || 'the model';

  // ------------------------------------------------------------------ rendering helpers

  if (window.marked) marked.setOptions({ gfm: true, breaks: true });

  function md(text) {
    if (window.marked && window.DOMPurify) return DOMPurify.sanitize(marked.parse(text));
    const d = document.createElement('div');
    d.textContent = text;
    return d.innerHTML.replace(/\n/g, '<br>');
  }

  async function copyText(text, btn) {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = document.createElement('textarea');
      ta.value = text; document.body.appendChild(ta); ta.select();
      document.execCommand('copy'); ta.remove();
    }
    if (btn) { const old = btn.textContent; btn.textContent = 'Copied'; setTimeout(() => { btn.textContent = old; }, 1200); }
  }

  function enhanceCode(root) {
    root.querySelectorAll('pre > code').forEach((code) => {
      if (window.hljs && !code.dataset.highlighted) { try { hljs.highlightElement(code); } catch { /* ignore */ } }
      const pre = code.parentElement;
      if (!pre.querySelector('.copy-code')) {
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'copy-code'; b.textContent = 'Copy';
        b.addEventListener('click', () => copyText(code.innerText, b));
        pre.appendChild(b);
      }
    });
  }

  // Qwen may put its reasoning inside <think>…</think> in the content (or only send </think>).
  function splitThink(text) {
    const t = text.trimStart();
    if (t && '<think>'.startsWith(t)) return { think: '', answer: '', open: true };
    const m = text.match(/^\s*<think>([\s\S]*?)(<\/think>|$)/);
    if (m) return { think: m[1], answer: text.slice(m[0].length), open: !m[2] };
    const close = text.indexOf('</think>');
    if (close !== -1) return { think: text.slice(0, close), answer: text.slice(close + 8), open: false };
    return { think: '', answer: text, open: false };
  }

  function nearBottom() { return scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 140; }
  function toBottom(force) { if (force || stick) scroller.scrollTop = scroller.scrollHeight; }
  scroller.addEventListener('scroll', () => { stick = nearBottom(); }, { passive: true });

  function hideEmpty() { empty.hidden = true; }

  function addUser(text) {
    hideEmpty();
    const el = document.createElement('div');
    el.className = 'msg user';
    const b = document.createElement('div');
    b.className = 'bubble';
    b.textContent = text;
    el.appendChild(b);
    thread.appendChild(el);
    return el;
  }

  function addAssistant() {
    hideEmpty();
    const el = document.createElement('div');
    el.className = 'msg assistant';
    el.innerHTML =
      '<details class="think" hidden><summary><span class="label">Thinking…</span></summary>' +
      '<div class="think-body"></div></details><div class="bubble md"></div><div class="meta"></div>';
    thread.appendChild(el);
    return {
      el,
      think: el.querySelector('.think'),
      thinkLabel: el.querySelector('.think .label'),
      thinkBody: el.querySelector('.think-body'),
      bubble: el.querySelector('.bubble'),
      meta: el.querySelector('.meta'),
    };
  }

  function paint(view, { think, answer, thinking, streaming, label }) {
    if (think && think.trim()) {
      view.think.hidden = false;
      view.thinkBody.textContent = think.trim();
      view.think.classList.toggle('live', !!thinking);
      if (label) view.thinkLabel.textContent = label;
      if (thinking) view.thinkBody.scrollTop = view.thinkBody.scrollHeight;
    }
    view.bubble.innerHTML = answer ? md(answer) : '';
    view.bubble.classList.remove('cursor');
    if (streaming && !thinking) {
      let last = view.bubble;
      while (last.lastElementChild && last.tagName !== 'PRE') last = last.lastElementChild;
      last.classList.add('cursor');
    }
  }

  function renderMeta(view, answer, metaStr, isLast) {
    view.meta.innerHTML = '';
    if (metaStr) {
      const s = document.createElement('span');
      s.textContent = metaStr;
      view.meta.appendChild(s);
    }
    const copy = document.createElement('button');
    copy.type = 'button'; copy.textContent = 'Copy';
    copy.addEventListener('click', () => copyText(answer, copy));
    view.meta.appendChild(copy);
    if (isLast) {
      document.querySelectorAll('.regen').forEach((n) => n.remove());
      const regen = document.createElement('button');
      regen.type = 'button'; regen.className = 'regen'; regen.textContent = 'Regenerate';
      regen.addEventListener('click', () => {
        if (busy) return;
        if (messages.length && messages[messages.length - 1].role === 'assistant') messages.pop();
        persist();
        view.el.remove();
        generate();
      });
      view.meta.appendChild(regen);
    }
  }

  function showError(view, message, canRetry) {
    const box = document.createElement('div');
    box.className = 'error';
    box.textContent = message;
    if (canRetry) {
      const br = document.createElement('div');
      const b = document.createElement('button');
      b.type = 'button'; b.textContent = 'Retry';
      b.addEventListener('click', () => { view.el.remove(); generate(); });
      br.appendChild(b);
      box.appendChild(br);
    }
    view.bubble.after(box);
  }

  function metaText(elapsed, usage, stopped) {
    const parts = [];
    if (elapsed != null) parts.push(`${elapsed.toFixed(1)}s`);
    const toks = usage && usage.completion_tokens;
    if (toks) {
      parts.push(`${toks} tokens`);
      if (elapsed > 0) parts.push(`${(toks / elapsed).toFixed(1)} tok/s`);
    }
    if (stopped) parts.push('stopped');
    return parts.join(' · ');
  }

  // ------------------------------------------------------------------ chat

  function setBusy(on) {
    busy = on;
    sendBtn.classList.toggle('busy', on);
    sendBtn.title = on ? 'Stop' : 'Send';
    updateSend();
  }
  function updateSend() { sendBtn.disabled = !busy && !input.value.trim(); }

  function autosize() {
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight, 220) + 'px';
    updateSend();
  }

  async function send(text) {
    text = (text || '').trim();
    if (busy || !text) return;
    messages.push({ role: 'user', content: text });
    persist();
    addUser(text);
    input.value = '';
    autosize();
    await generate();
  }

  async function generate() {
    const view = addAssistant();
    let reasoning = '';
    let content = '';
    let thinkStart = null;
    let thinkEnd = null;
    let error = null;
    let stopped = false;
    let usage = null;
    let serverElapsed = null;
    const t0 = performance.now();

    setBusy(true);
    stick = true;
    toBottom(true);
    controller = new AbortController();

    const compute = (streaming) => {
      const split = splitThink(content);
      const think = [reasoning, split.think].filter((s) => s && s.trim()).join('\n\n');
      const hasAnswer = !!split.answer.trim();
      const now = performance.now();
      if (think && thinkStart === null) thinkStart = now;
      if (hasAnswer && thinkStart !== null && thinkEnd === null) thinkEnd = now;
      const thinking = streaming && !!think && (split.open || !hasAnswer);
      const label = thinking
        ? 'Thinking…'
        : thinkStart !== null ? `Thought for ${(((thinkEnd ?? now) - thinkStart) / 1000).toFixed(1)}s` : '';
      return { think, answer: split.answer, thinking, label };
    };

    let raf = 0;
    let opened = false;
    let collapsed = false;
    const render = (streaming) => {
      const state = compute(streaming);
      paint(view, { ...state, streaming });
      // Open the thinking panel once while it streams, fold it once the answer starts.
      // After that the user's own open/close choice is left alone.
      if (state.thinking && !opened) { view.think.open = true; opened = true; }
      if (opened && !collapsed && state.answer.trim()) { view.think.open = false; collapsed = true; }
      toBottom();
      return state;
    };
    const schedule = () => {
      if (!raf) raf = requestAnimationFrame(() => { raf = 0; render(true); });
    };
    render(true);

    try {
      const res = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: controller.signal,
        body: JSON.stringify({
          messages: messages.map(({ role, content: c }) => ({ role, content: c })),
          system: settings.system || '',
          temperature: typeof settings.temperature === 'number' ? settings.temperature : null,
          think: settings.think,
          settings: overrides(),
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
          if (ev.type === 'reasoning') reasoning += ev.text;
          else if (ev.type === 'content') content += ev.text;
          else if (ev.type === 'error') error = ev.message;
          else if (ev.type === 'done') { usage = ev.usage; serverElapsed = ev.elapsed; }
          schedule();
        }
      }
    } catch (e) {
      if (e.name === 'AbortError') stopped = true;
      else error = (e && e.message) || String(e);
    }

    if (raf) { cancelAnimationFrame(raf); raf = 0; }
    controller = null;

    const final = render(false);
    view.think.classList.remove('live');
    enhanceCode(view.bubble);
    const answer = final.answer.trim();
    const elapsed = serverElapsed ?? (performance.now() - t0) / 1000;

    if (answer) {
      const meta = metaText(elapsed, usage, stopped);
      messages.push({ role: 'assistant', content: answer, think: final.think || undefined, thinkLabel: final.label || undefined, meta });
      persist();
      renderMeta(view, answer, meta, true);
    } else if (stopped) {
      view.meta.textContent = 'Stopped before the model answered.';
    }
    if (error) showError(view, error, !answer);
    else if (!answer && !stopped) showError(view, 'The model sent back an empty reply.', true);

    setBusy(false);
    toBottom();
    input.focus();
  }

  function restore() {
    if (!Array.isArray(messages) || !messages.length) { messages = []; return; }
    messages.forEach((m, i) => {
      if (m.role === 'user') addUser(m.content);
      else if (m.role === 'assistant') {
        const v = addAssistant();
        paint(v, { think: m.think || '', answer: m.content, thinking: false, streaming: false, label: m.thinkLabel || 'Thoughts' });
        enhanceCode(v.bubble);
        renderMeta(v, m.content, m.meta || '', i === messages.length - 1);
      }
    });
    toBottom(true);
  }

  function newChat() {
    if (controller) controller.abort();
    messages = [];
    persist();
    thread.querySelectorAll('.msg').forEach((n) => n.remove());
    empty.hidden = false;
    input.focus();
  }

  // ------------------------------------------------------------------ status + settings

  function setStatus(kind, text) {
    statusDot.className = 'dot ' + kind;
    statusText.textContent = text;
    statusBtn.title = text + ' — click to re-check';
  }

  function fillModels(models) {
    const list = $('#model-list');
    list.innerHTML = '';
    (models || []).forEach((id) => { const o = document.createElement('option'); o.value = id; list.appendChild(o); });
  }

  async function checkHealth(cfg) {
    setStatus('pending', 'Connecting…');
    try {
      const r = await fetch('/api/health', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ settings: cfg || overrides() }),
      });
      const d = await r.json();
      if (d.ok) {
        fillModels(d.models);
        if (d.model_listed) setStatus('ok', `${d.model} · connected`);
        else setStatus('warn', `Connected, but "${d.model}" isn't listed (server has: ${d.models.slice(0, 3).join(', ')})`);
      } else {
        setStatus('bad', d.error || 'Not connected');
      }
      return d;
    } catch {
      setStatus('bad', 'The Flask app isn’t responding');
      return { ok: false, error: 'The Flask app isn’t responding.' };
    }
  }

  const f = {
    url: $('#s-url'), key: $('#s-key'), model: $('#s-model'), system: $('#s-system'),
    temp: $('#s-temp'), tempVal: $('#s-temp-val'), result: $('#s-test-result'),
  };
  const showTemp = () => {
    const v = Number(f.temp.value);
    f.tempVal.textContent = v < 0 ? 'server default' : v.toFixed(1);
  };
  const formValues = () => ({
    base_url: f.url.value.trim(), api_key: f.key.value.trim(), model: f.model.value.trim(),
  });

  function openSettings() {
    f.url.value = settings.base_url;
    f.key.value = settings.api_key;
    f.model.value = settings.model;
    f.system.value = settings.system;
    f.temp.value = typeof settings.temperature === 'number' ? settings.temperature : -0.1;
    f.url.placeholder = serverConfig.base_url || 'https://your-tunnel.example.com/v1';
    f.key.placeholder = serverConfig.has_key ? '•••••• (using key from .env / api-key.txt)' : 'Bearer key';
    f.model.placeholder = serverConfig.model || 'qwen3.6';
    f.result.textContent = ''; f.result.className = 'muted';
    showTemp();
    dialog.returnValue = '';
    dialog.showModal();
  }

  f.temp.addEventListener('input', showTemp);
  $('#open-settings').addEventListener('click', openSettings);
  $('#s-cancel').addEventListener('click', () => dialog.close('cancel'));
  $('#s-test').addEventListener('click', async () => {
    f.result.className = 'muted'; f.result.textContent = 'Testing…';
    const d = await checkHealth(formValues());
    f.result.className = d.ok ? 'ok' : 'bad';
    f.result.textContent = d.ok
      ? `Connected${d.models && d.models.length ? ' · models: ' + d.models.join(', ') : ''}`
      : d.error;
  });
  dialog.addEventListener('close', () => {
    if (dialog.returnValue !== 'save') { checkHealth(); return; }
    Object.assign(settings, formValues(), {
      system: f.system.value.trim(),
      temperature: Number(f.temp.value) < 0 ? null : Number(f.temp.value),
    });
    store.set(SETTINGS_KEY, settings);
    $('#empty-sub').textContent = `Chatting with ${modelName()} on your other machine.`;
    checkHealth();
  });

  // ------------------------------------------------------------------ wiring

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    if (busy) { if (controller) controller.abort(); return; }
    send(input.value);
  });
  input.addEventListener('input', autosize);
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); }
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && busy && !dialog.open && controller) controller.abort();
  });
  document.querySelectorAll('.suggestions button').forEach((b) => {
    b.addEventListener('click', () => send(b.dataset.prompt));
  });
  thinkToggle.checked = settings.think !== false;
  thinkToggle.addEventListener('change', () => { settings.think = thinkToggle.checked; store.set(SETTINGS_KEY, settings); });
  $('#new-chat').addEventListener('click', newChat);
  statusBtn.addEventListener('click', () => checkHealth());

  (async () => {
    try { serverConfig = await (await fetch('/api/config')).json(); } catch { /* ignore */ }
    $('#empty-sub').textContent = `Chatting with ${modelName()} on your other machine.`;
    restore();
    autosize();
    input.focus();
    const d = await checkHealth();
    if (!d.ok && !settings.base_url && !serverConfig.base_url) openSettings();
  })();
})();
