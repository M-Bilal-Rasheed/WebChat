/**
 * Tests that run the real widget source (src/widget/chatbot.js) in jsdom
 * against a mocked API, instead of re-implementing its logic.
 */
const fs = require('fs');
const path = require('path');

const SOURCE = fs.readFileSync(path.join(__dirname, '../../src/widget/chatbot.js'), 'utf8');
const API = 'http://api.test';

function json(body, ok = true) {
  return Promise.resolve({ ok, status: ok ? 200 : 500, json: () => Promise.resolve(body) });
}

const flush = () => new Promise((r) => setTimeout(r, 0));
async function settle(times = 6) { for (let i = 0; i < times; i++) await flush(); }

function siteConfig(overrides = {}) {
  return {
    appearance: { primary_color: '#0a0a0a', chat_title: 'Kestrel Physio', welcome_message: 'Hi, how can I help?', position: 'bottom-right' },
    behavior: { show_sources: true },
    quick_prompts: { enabled: true, prompts: [{ text: 'Opening hours?' }, { text: 'Prices?' }], max_display: 4 },
    ...overrides,
  };
}

function loadWidget({ config = siteConfig(), chat = { answer: 'We open at 9.', sources: [] }, attrs = '', routes = {} } = {}) {
  document.body.innerHTML = `<script src="${API}/widget/chatbot.js" data-site-id="kestrel" data-api-url="${API}" ${attrs}></script>`;
  delete window.__webchatWidgetLoaded;
  delete window.__webchatEmbed;
  global.fetch = jest.fn((url, opts) => {
    for (const [part, reply] of Object.entries(routes)) {
      if (url.includes(part)) return json(typeof reply === 'function' ? reply(url, opts) : reply);
    }
    if (url.endsWith('/api/sites/kestrel/config')) return json(config);
    if (url.endsWith('/api/chat/stream')) return json(typeof chat === 'function' ? chat(JSON.parse(opts.body)) : chat);
    return json({});
  });
  // eslint-disable-next-line no-new-func
  new Function(SOURCE)();
}

async function openAndAsk(text) {
  document.querySelector('.webchat-toggle').click();
  const input = document.querySelector('.webchat-input');
  input.value = text;
  document.querySelector('.webchat-input-form').dispatchEvent(new Event('submit', { cancelable: true }));
  await settle();
}

// A fresh in-memory Storage per test (jest's restoreMocks empties the shared mocks in setup.js)
function memoryStorage() {
  const store = {};
  return {
    store,
    getItem: (k) => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: (k) => { delete store[k]; },
    clear: () => { Object.keys(store).forEach((k) => delete store[k]); },
  };
}

let localStorage;
beforeEach(() => {
  localStorage = memoryStorage();
  Object.defineProperty(window, 'localStorage', { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(window, 'sessionStorage', { value: memoryStorage(), configurable: true, writable: true });
});

describe('real widget source', () => {
  test('applies the site settings and shows the quick prompts', async () => {
    loadWidget();
    await settle();
    expect(document.querySelector('.webchat-header h3').textContent).toBe('Kestrel Physio');
    expect(document.querySelector('.webchat-welcome p').textContent).toBe('Hi, how can I help?');
    const prompts = [...document.querySelectorAll('.webchat-suggestion')].map((b) => b.textContent);
    expect(prompts).toEqual(['Opening hours?', 'Prices?']);
  });

  test('sends the site id and session id with each question', async () => {
    loadWidget();
    await settle();
    await openAndAsk('When do you open?');
    const call = global.fetch.mock.calls.find(([url]) => url.endsWith('/api/chat/stream'));
    const body = JSON.parse(call[1].body);
    expect(body).toMatchObject({ message: 'When do you open?', site_id: 'kestrel' });
    expect(body.session_id).toMatch(/^widget-/);
  });

  test('shows numbered sources and hides trained-answer markers', async () => {
    loadWidget({
      chat: {
        answer: 'Saturday 09:00 to 13:00.',
        sources: [
          { url: 'https://kestrel.co.uk/hours', title: 'Opening hours' },
          { url: 'qa://123', title: 'Trained Q&A Response' },
          { url: 'doc://kestrel/abc', title: 'Price list.pdf' },
        ],
      },
    });
    await settle();
    await openAndAsk('Saturday?');
    const chips = [...document.querySelectorAll('.webchat-source-link')];
    expect(chips.map((c) => c.textContent)).toEqual(['1Opening hours', '2Price list.pdf']);
    expect(chips[0].tagName).toBe('A');
    expect(chips[1].tagName).toBe('SPAN'); // uploaded files have no public link
  });

  test('respects "show sources" being turned off', async () => {
    loadWidget({ config: siteConfig({ behavior: { show_sources: false } }), chat: { answer: 'Yes.', sources: [{ url: 'https://k/x', title: 'X' }] } });
    await settle();
    await openAndAsk('Hello?');
    expect(document.querySelectorAll('.webchat-source-link')).toHaveLength(0);
  });

  test('escapes HTML in answers and visitor messages', async () => {
    loadWidget({ chat: { answer: '<img src=x onerror="window.__xss=1">', sources: [] } });
    await settle();
    await openAndAsk('<b>hi</b>');
    expect(document.querySelector('.webchat-message.user').innerHTML).toBe('&lt;b&gt;hi&lt;/b&gt;');
    expect(document.querySelector('.webchat-message.bot img')).toBeNull();
    expect(window.__xss).toBeUndefined();
  });

  test('offers a person when the API suggests a handoff', async () => {
    loadWidget({ chat: { answer: "I'm not sure about that.", sources: [], suggest_handoff: true } });
    await settle();
    await openAndAsk('Can my insurer pay you?');
    expect(document.querySelector('.webchat-handoff-suggestion')).not.toBeNull();
  });
});

describe('placement', () => {
  test('the chat button moves to the corner chosen in the dashboard', async () => {
    const config = siteConfig();
    config.appearance.position = 'top-left';
    loadWidget({ config });
    await settle();
    const root = document.querySelector('.webchat-widget');
    expect(root.classList.contains('top')).toBe(true);
    expect(root.classList.contains('left')).toBe(true);
  });

  test('the hosted chat link opens as a full page with no floating button', async () => {
    loadWidget({ attrs: 'data-display="page"' });
    await settle();
    const root = document.querySelector('.webchat-widget');
    expect(root.classList.contains('page')).toBe(true);
    expect(root.classList.contains('top') || root.classList.contains('left')).toBe(false);
    expect(document.querySelector('.webchat-window').classList.contains('open')).toBe(true);
  });
  test('a custom branding link cannot inject HTML or run javascript: URLs', async () => {
    const base = siteConfig().appearance;
    loadWidget({ config: siteConfig({ appearance: { ...base, custom_branding_text: 'Kestrel', custom_branding_url: 'https://x.test/" onmouseover="alert(1)' } }) });
    await settle();
    const link = document.querySelector('.webchat-branding a');
    expect(link.getAttribute('onmouseover')).toBeNull();
    expect(link.getAttribute('href')).toBe('https://x.test/" onmouseover="alert(1)');

    loadWidget({ config: siteConfig({ appearance: { ...base, custom_branding_text: 'Kestrel', custom_branding_url: 'javascript:alert(1)' } }) });
    await settle();
    const branding = [...document.querySelectorAll('.webchat-branding')].pop();
    expect(branding.querySelector('a')).toBeNull();
    expect(branding.textContent).toBe('Kestrel');
  });
});

describe('dragging the chat button', () => {
  function pointer(el, type, x, y) {
    const ev = new MouseEvent(type, { bubbles: true, clientX: x, clientY: y, button: 0 });
    ev.pointerId = 1;
    el.dispatchEvent(ev);
  }

  test('a visitor can drag the button anywhere, and the drag does not open the chat', async () => {
    loadWidget();
    await settle();
    const toggle = document.querySelector('.webchat-toggle');
    const root = document.querySelector('.webchat-widget');
    // jsdom has no layout: report the button where its inline position puts it
    root.getBoundingClientRect = () => {
      const left = root.style.left ? parseFloat(root.style.left) : 870;
      const top = root.style.top ? parseFloat(root.style.top) : 670;
      return { left, top, right: left + 60, bottom: top + 60, width: 60, height: 60 };
    };
    pointer(toggle, 'pointerdown', 900, 700);
    pointer(toggle, 'pointermove', 600, 500);
    pointer(toggle, 'pointermove', 300, 200);
    pointer(toggle, 'pointerup', 300, 200);
    toggle.click();

    expect(root.style.left).toBe('270px');   // keeps the grab point under the pointer
    expect(root.style.top).toBe('170px');
    expect(root.classList.contains('left')).toBe(true);   // opens towards the middle
    expect(root.classList.contains('top')).toBe(true);
    expect(document.querySelector('.webchat-window').classList.contains('open')).toBe(false);
    const saved = JSON.parse(localStorage.getItem('webchat_pos_kestrel'));
    expect(saved.corner).toBe('bottom-right');
    expect(saved.x).toBeCloseTo(270 / window.innerWidth);
  });

  test('the button cannot be dragged off the screen', async () => {
    loadWidget();
    await settle();
    const toggle = document.querySelector('.webchat-toggle');
    pointer(toggle, 'pointerdown', 900, 700);
    pointer(toggle, 'pointermove', -500, 5000);
    pointer(toggle, 'pointerup', -500, 5000);
    const root = document.querySelector('.webchat-widget');
    expect(root.style.left).toBe('8px');
    expect(parseFloat(root.style.top)).toBe(window.innerHeight - 60 - 8);
  });

  test('a small wobble is still a click', async () => {
    loadWidget();
    await settle();
    const toggle = document.querySelector('.webchat-toggle');
    pointer(toggle, 'pointerdown', 900, 700);
    pointer(toggle, 'pointermove', 902, 701);
    pointer(toggle, 'pointerup', 902, 701);
    toggle.click();
    expect(document.querySelector('.webchat-window').classList.contains('open')).toBe(true);
    expect(document.querySelector('.webchat-widget').style.left).toBe('');
  });

  test('a saved spot is used again, until the owner picks a new corner', async () => {
    localStorage.setItem('webchat_pos_kestrel', JSON.stringify({ x: 0.25, y: 0.25, corner: 'bottom-right' }));
    loadWidget();
    await settle();
    expect(document.querySelector('.webchat-widget').style.left).toBe(Math.round(0.25 * window.innerWidth) + 'px');

    const config = siteConfig();
    config.appearance.position = 'top-left';
    loadWidget({ config });
    await settle();
    const roots = document.querySelectorAll('.webchat-widget');
    expect(roots[roots.length - 1].style.left).toBe('');
  });
});

describe('live chat with a person', () => {
  afterEach(() => jest.useRealTimers());

  test("a slow server does not show the agent's reply more than once", async () => {
    jest.useFakeTimers();
    loadWidget();
    let release;
    const slow = new Promise((r) => { release = r; });
    const reply = { messages: [{ id: 7, role: 'agent', content: 'At the end of November', sender_name: 'Administrator', timestamp: '2026-11-12T09:54:29.535438' }], status: 'active', agent_name: 'Administrator' };
    const base = global.fetch;
    global.fetch = jest.fn((url, opts) => {
      if (url.includes('/handoff/availability')) return json({ available: true });
      if (url.endsWith('/api/handoff')) return json({ handoff_id: 'h1', status: 'pending' });
      // Every poll gets the same reply, and the first one is slow to come back
      if (url.includes('/api/handoff/h1/messages')) return slow.then(() => ({ ok: true, status: 200, json: () => Promise.resolve(reply) }));
      return base(url, opts);
    });
    await jest.advanceTimersByTimeAsync(10);
    document.querySelector('.webchat-handoff-btn').click();
    await jest.advanceTimersByTimeAsync(8000);   // three more poll ticks while the first is still out
    release();
    await jest.advanceTimersByTimeAsync(5000);   // later polls return the same message again
    const agentMessages = [...document.querySelectorAll('.webchat-message.agent')].filter((m) => m.textContent.includes('At the end of November'));
    expect(agentMessages).toHaveLength(1);
  });
});

describe('chat history after a reload', () => {
  test('the conversation is still there when the visitor comes back', async () => {
    loadWidget();
    await settle();
    await openAndAsk('When do you open?');
    expect(document.querySelectorAll('.webchat-message.bot').length).toBeGreaterThan(0);

    loadWidget();               // the visitor reloads or returns later
    await settle();
    const texts = [...document.querySelectorAll('.webchat-message')].map((m) => m.textContent);
    expect(texts).toContain('When do you open?');
    expect(texts.some((t) => t.includes('We open at 9.'))).toBe(true);
    expect(texts.filter((t) => t === 'When do you open?')).toHaveLength(1);
  });

  test("a reply sent while the visitor was away is waiting for them, once, with an unread count", async () => {
    localStorage.setItem('webchat_chat_kestrel', JSON.stringify({
      savedAt: Date.now(),
      items: [
        { role: 'user', text: 'When will the new arrivals restock?', time: '10:53' },
        { role: 'agent', text: 'Let me check for you', name: 'Administrator', time: '10:54' },
      ],
      handoff: { id: 'h9', mode: 'active', agentName: 'Administrator', seen: ['m1'] },
    }));
    loadWidget({ routes: { '/api/handoff/h9/messages': { status: 'active', agent_name: 'Administrator', messages: [
      { id: 'm1', role: 'agent', content: 'Let me check for you', sender_name: 'Administrator', timestamp: '2026-11-12T09:54:00' },
      { id: 'm0', role: 'visitor', content: 'When will the new arrivals restock?', timestamp: '2026-11-12T09:53:00' },
      { id: 'm2', role: 'agent', content: 'At the end of November', sender_name: 'Administrator', timestamp: '2026-11-12T09:58:00' },
    ] } } });
    await settle();

    const agentTexts = [...document.querySelectorAll('.webchat-message.agent')].map((m) => m.textContent);
    expect(agentTexts.filter((t) => t.includes('Let me check for you'))).toHaveLength(1);
    expect(agentTexts.filter((t) => t.includes('At the end of November'))).toHaveLength(1);
    expect(document.querySelector('.webchat-unread').textContent).toBe('1');

    document.querySelector('.webchat-toggle').click();
    expect(document.querySelector('.webchat-unread')).toBeNull();
  });

  test('leaving the page does not end a live chat', async () => {
    loadWidget();
    await settle();
    window.dispatchEvent(new Event('pagehide'));
    expect(global.fetch.mock.calls.some(([url]) => String(url).includes('/abandon'))).toBe(false);
  });
});

describe('review fixes', () => {
  afterEach(() => { jest.useRealTimers(); delete global.WebSocket; });

  test('feedback after a reload rates the right answer, not the first one in the session', async () => {
    loadWidget();
    await settle();
    await openAndAsk('First?');
    await openAndAsk('Second?');
    loadWidget();               // reload: same session, chat restored
    await settle();
    await openAndAsk('Third?');
    const btns = document.querySelectorAll('.webchat-feedback-btn[data-feedback="positive"]');
    btns[btns.length - 1].click();
    await settle();
    const call = global.fetch.mock.calls.find(([url]) => String(url).includes('/api/chat/feedback'));
    expect(new URL(call[0]).searchParams.get('message_index')).toBe('5');
  });

  test('a long agent message that arrives without its text is fetched and shown with its text', async () => {
    const sockets = [];
    global.WebSocket = class { constructor(url) { this.url = url; sockets.push(this); setTimeout(() => this.onopen && this.onopen(), 0); } close() {} };
    loadWidget({ routes: {
      '/handoff/availability': { available: true },
      '/api/handoff/h1/messages': { status: 'active', agent_name: 'Sam', messages: [{ id: 9, role: 'agent', content: 'A very long reply', sender_name: 'Sam', timestamp: '2026-11-12T10:00:00' }] },
    }, chat: { answer: 'ok', sources: [] } });
    const base = global.fetch;
    global.fetch = jest.fn((url, opts) => (String(url).endsWith('/api/handoff') ? json({ handoff_id: 'h1' }) : base(url, opts)));
    await settle();
    document.querySelector('.webchat-handoff-btn').click();
    await settle();
    const ws = sockets[sockets.length - 1];
    ws.onmessage({ data: JSON.stringify({ type: 'message', message: { id: 9, role: 'agent', sender_name: 'Sam', timestamp: '2026-11-12T10:00:00', truncated: true } }) });
    await settle();
    const agent = [...document.querySelectorAll('.webchat-message.agent')].map((m) => m.textContent);
    expect(agent).toEqual(['A very long reply']);
  });

  test('a live chat that no longer exists on the server stops waiting', async () => {
    jest.useFakeTimers();
    localStorage.setItem('webchat_chat_kestrel', JSON.stringify({ savedAt: Date.now(), items: [], handoff: { id: 'gone', mode: 'pending', seen: [] } }));
    loadWidget();
    const base = global.fetch;
    global.fetch = jest.fn((url, opts) => (String(url).includes('/api/handoff/gone/messages')
      ? Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) }) : base(url, opts)));
    await jest.advanceTimersByTimeAsync(3000);   // the next poll finds the chat gone
    expect(document.querySelector('.webchat-header p').textContent).toBe('Here to help');
    expect(document.querySelector('.webchat-handoff-btn').hidden).toBe(false);
  });

  test('clicking "Person" twice quickly asks for one person, not two', async () => {
    loadWidget({ routes: { '/handoff/availability': { available: true } } });
    const base = global.fetch;
    global.fetch = jest.fn((url, opts) => (String(url).endsWith('/api/handoff') ? json({ handoff_id: 'h2' }) : base(url, opts)));
    await settle();
    document.querySelector('.webchat-handoff-btn').click();
    document.querySelector('.webchat-handoff-btn').click();
    await settle();
    expect(global.fetch.mock.calls.filter(([url]) => String(url).endsWith('/api/handoff'))).toHaveLength(1);
  });

  test('the away form does not say "thanks" when the request fails', async () => {
    loadWidget({ routes: { '/handoff/availability': { available: false } } });
    const base = global.fetch;
    global.fetch = jest.fn((url, opts) => (String(url).endsWith('/api/handoff')
      ? Promise.resolve({ ok: false, status: 500, json: () => Promise.resolve({}) }) : base(url, opts)));
    await settle();
    document.querySelector('.webchat-handoff-btn').click();
    await settle();
    const form = document.querySelector('.webchat-offline-form');
    form.querySelector('.webchat-offline-email').value = 'a@b.co';
    form.dispatchEvent(new Event('submit', { cancelable: true }));
    await settle();
    expect(document.querySelector('.webchat-offline-success')).toBeNull();
    expect(form.querySelector('.err').hidden).toBe(false);
  });
});

describe('returning visitors', () => {
  test('the unread count and the history both survive a reload', async () => {
    localStorage.setItem('webchat_chat_kestrel', JSON.stringify({
      savedAt: Date.now(), unread: 2,
      items: [{ role: 'user', text: 'Is there parking?', time: '10:00' }, { role: 'agent', text: 'Yes, six bays', name: 'Amira', time: '10:01' }],
      handoff: null,
    }));
    loadWidget();
    await settle();
    expect(document.querySelector('.webchat-unread').textContent).toBe('2');
    const stored = JSON.parse(localStorage.getItem('webchat_chat_kestrel'));
    expect(stored.items).toHaveLength(2);       // restoring must not wipe the saved history
    expect(stored.unread).toBe(2);
  });

  test('starter prompts are not shown above a conversation already under way', async () => {
    localStorage.setItem('webchat_chat_kestrel', JSON.stringify({
      savedAt: Date.now(), items: [{ role: 'user', text: 'Opening hours?', time: '10:00' }], handoff: null,
    }));
    loadWidget();
    await settle();
    expect(document.querySelectorAll('.webchat-welcome .webchat-suggestion')).toHaveLength(0);
  });
});

describe('allowed websites', () => {
  test('the widget removes itself on a website the owner has not allowed', async () => {
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
    document.body.innerHTML = `<script src="${API}/widget/chatbot.js" data-site-id="kestrel" data-api-url="${API}"></script>`;
    delete window.__webchatWidgetLoaded;
    global.fetch = jest.fn((url) => url.endsWith('/api/sites/kestrel/config')
      ? Promise.resolve({ ok: false, status: 403, json: () => Promise.resolve({ detail: 'This chatbot is not enabled on this website.' }) })
      : json({}));
    // eslint-disable-next-line no-new-func
    new Function(SOURCE)();
    await settle();
    expect(document.querySelector('.webchat-widget')).toBeNull();
    expect(warn.mock.calls.some(([m]) => String(m).includes('not enabled'))).toBe(true);
  });
});

// ------------------------------------------------------------- the answer is shown while it is written

// Every browser has these; jsdom does not
Object.assign(global, { TextEncoder: require('util').TextEncoder, TextDecoder: require('util').TextDecoder });

describe('streamed answers', () => {
  const sse = (event) => new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`);

  // A fake streaming reply whose pieces arrive when the test calls push()
  function streamReply() {
    const waiting = [];
    const ready = [];
    const push = (item) => (waiting.length ? waiting.shift()(item) : ready.push(item));
    const read = () => (ready.length ? Promise.resolve(ready.shift()) : new Promise((r) => waiting.push(r)));
    return {
      push: async (bytes) => { push({ done: false, value: bytes }); await settle(); },
      response: { ok: true, status: 200, headers: { get: () => 'text/event-stream; charset=utf-8' }, body: { getReader: () => ({ read }) } },
    };
  }

  function loadStreaming(stream) {
    loadWidget();
    const before = global.fetch;
    global.fetch = jest.fn((url, opts) => (url.endsWith('/api/chat/stream') ? Promise.resolve(stream.response) : before(url, opts)));
  }

  test('the text grows piece by piece, then gets its sources and feedback buttons', async () => {
    const stream = streamReply();
    loadStreaming(stream);
    await settle();
    await openAndAsk('When do you open?');
    expect(document.querySelector('.webchat-typing-wrapper')).not.toBeNull();

    await stream.push(sse({ delta: 'We open at ' }));
    expect(document.querySelector('.webchat-typing-wrapper')).toBeNull();
    expect(document.querySelector('.webchat-streaming').textContent).toBe('We open at');

    // one event split over two network pieces, with a two-byte character cut in half
    const bytes = sse({ delta: '**nine** – 9h' });
    await stream.push(bytes.slice(0, 20));
    await stream.push(bytes.slice(20));
    expect(document.querySelector('.webchat-streaming strong').textContent).toBe('nine');

    await stream.push(sse({ done: { answer: 'We open at **nine** – 9h', sources: [{ url: 'https://k/hours', title: 'Hours' }], suggest_handoff: false } }));
    expect(document.querySelector('.webchat-streaming')).toBeNull();
    const bot = [...document.querySelectorAll('.webchat-message-wrapper.bot')].pop();
    expect(bot.textContent).toContain('We open at nine – 9h');
    expect(bot.querySelector('a.webchat-source-link').href).toBe('https://k/hours');
    expect(bot.querySelectorAll('.webchat-feedback-btn')).toHaveLength(2);
    expect(document.querySelector('.webchat-send').disabled).toBe(false);
  });

  test('an answer that breaks off leaves a clear message and a working chat', async () => {
    const stream = streamReply();
    loadStreaming(stream);
    await settle();
    await openAndAsk('When do you open?');
    await stream.push(sse({ delta: 'We op' }));
    await stream.push(sse({ error: 'The assistant could not answer. Please try again.' }));
    expect(document.querySelector('.webchat-streaming')).toBeNull();
    expect(document.querySelector('.webchat-messages').textContent).toContain('something went wrong');
    expect(document.querySelector('.webchat-send').disabled).toBe(false);
  });
});
