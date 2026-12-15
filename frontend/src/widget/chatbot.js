/**
 * WebChat embeddable widget — source for build.js.
 * Edit here, then run: npm run build
 *
 * Embed:
 *   <script src="https://YOUR-HOST/widget/chatbot.js" data-site-id="SITE_ID" data-api-url="https://YOUR-HOST"></script>
 *
 * Talks to the public API only:
 *   GET  /api/sites/{site}/config                 appearance, behaviour, lead capture, quick prompts
 *   POST /api/chat                                answer + sources (+ handoff suggestion)
 *   POST /api/chat/feedback                       thumbs up / down on an answer
 *   POST /api/leads                               visitor name / email
 *   GET  /api/sites/{site}/handoff/availability   business hours
 *   POST /api/handoff, /api/handoff/{id}/messages, /api/handoff/{id}/abandon, GET /api/handoff/{id}/messages
 *   GET  /api/widget/{site}/triggers, POST /api/widget/{site}/triggers/event
 */
(function () {
  "use strict";

  /* The dashboard embeds this script for its preview; never run there. */
  try {
    if (document.body && document.body.hasAttribute("data-webchat-dashboard")) return;
  } catch (e) {}
  if (window.__webchatWidgetLoaded) return;
  window.__webchatWidgetLoaded = true;

  /* ------------------------------------------------------------------ setup */

  const embedFallback = window.__webchatEmbed && typeof window.__webchatEmbed === "object" ? window.__webchatEmbed : null;
  const scriptEl =
    document.currentScript ||
    (function () {
      const scripts = document.getElementsByTagName("script");
      for (let i = scripts.length - 1; i >= 0; i--) {
        if (/\/chatbot(\.min)?\.js(\?|$)/i.test(scripts[i].src || "")) return scripts[i];
      }
      return null;
    })();
  const data = (scriptEl && scriptEl.dataset) || {};

  function defaultApiUrl() {
    try {
      if (window.location && window.location.protocol !== "file:") return window.location.origin;
    } catch (e) {}
    return "http://localhost:8000";
  }

  const config = {
    siteId: data.siteId || (embedFallback && embedFallback.siteId) || "default",
    apiUrl: String(data.apiUrl || (embedFallback && embedFallback.apiUrl) || defaultApiUrl()).replace(/\/$/, ""),
    position: data.position || "bottom-right",
    // "page" fills the browser window (hosted chat link); "widget" is the floating button
    display: data.display === "page" ? "page" : "widget",
    primaryColor: data.color || data.primaryColor || "#0a0a0a",
    title: data.title || "Ask us anything",
    welcomeMessage: data.welcome || "Hi, how can I help you today?",
    showSources: true,
    hideBranding: false,
    brandingText: null,
    brandingUrl: null,
    quickPrompts: null,
  };

  const store = {
    get(area, key) {
      try { return window[area].getItem(key); } catch (e) { return null; }
    },
    set(area, key, value) {
      try { window[area].setItem(key, value); } catch (e) {}
    },
  };

  const SESSION_KEY = "webchat_session_" + config.siteId;
  // One id per visitor and browser (kept in localStorage), so a visitor who leaves
  // and comes back is still the same chat. Older versions kept it per tab.
  function newSessionId() {
    return "widget-" + (window.crypto && crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(36).slice(2) + Date.now().toString(36));
  }
  let sessionId = store.get("localStorage", SESSION_KEY) || store.get("sessionStorage", SESSION_KEY) || newSessionId();
  store.set("localStorage", SESSION_KEY, sessionId);
  // Start a fresh server session when there is no saved chat to continue, so the
  // feedback message index (state.savedMessages) matches the server's positions
  function resetSession() {
    sessionId = newSessionId();
    store.set("localStorage", SESSION_KEY, sessionId);
  }
  const CHAT_KEY = "webchat_chat_" + config.siteId;
  const CHAT_KEEP = 60;                       // messages kept per visitor
  const ANSWER_WAIT_MS = 75000;               // longer than the server waits for the AI (60 s)
  const CHAT_TTL = 7 * 24 * 60 * 60 * 1000;   // forget a chat after a week
  const chatLog = { items: [], restoring: false, time: null };

  const state = {
    open: false,
    busy: false,
    savedMessages: 0,        // messages stored for this session (feedback uses the index)
    userMessages: 0,
    transcript: [],          // [{role, content}] for handoff context
    unread: 0,               // team replies received while the chat was closed
    handoff: { mode: "ai", id: null, agentName: null, since: null, timer: null, polling: false, seen: new Set(),
               ws: null, wsOpen: false, wsRetry: 0, wsTimer: null, lastPoll: 0, needFull: false, connecting: false },
  };

  /* ---------------------------------------------------------------- helpers */

  function api(path) { return config.apiUrl + path; }

  function esc(text) {
    const d = document.createElement("div");
    d.textContent = text == null ? "" : String(text);
    return d.innerHTML;
  }

  /** Escaped text with paragraphs, line breaks and "- " bullet lists. */
  // The AI marks key words as **bold**; everything is escaped first, so only <strong> is added
  function inline(text) { return esc(text).replace(/\*\*(?=\S)(.+?)\*\*/g, "<strong>$1</strong>"); }

  function formatAnswer(text) {
    const blocks = String(text || "").trim().split(/\n{2,}/);
    return blocks.map((block) => {
      const lines = block.split("\n");
      if (lines.every((l) => /^\s*([-*•]|\d+\.)\s+/.test(l))) {
        return "<ul>" + lines.map((l) => "<li>" + inline(l.replace(/^\s*([-*•]|\d+\.)\s+/, "")) + "</li>").join("") + "</ul>";
      }
      return "<p>" + lines.map(inline).join("<br>") + "</p>";
    }).join("");
  }

  function timeNow() {
    return new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function el(tag, cls, html) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (html != null) n.innerHTML = html;
    return n;
  }

  const ICONS = {
    bot: '<svg viewBox="0 0 32 32" fill="none" aria-hidden="true"><path class="fd-bot-line" d="M16 6.2V3.6" stroke-width="1.8" stroke-linecap="round"/><circle class="fd-bot-fill" cx="16" cy="2.8" r="1.6"/><path class="fd-bot-bubble" d="M16 6.5c-6.9 0-12 4.5-12 10.2 0 3 1.4 5.6 3.7 7.5L6.6 29l5.6-2.8c1.2.4 2.5.6 3.8.6 6.9 0 12-4.5 12-10.1S22.9 6.5 16 6.5z"/><circle class="fd-bot-eye" cx="11.6" cy="15.8" r="2"/><circle class="fd-bot-eye" cx="20.4" cy="15.8" r="2"/><path class="fd-bot-smile" d="M12.8 20.3c1.8 1.4 4.6 1.4 6.4 0" stroke-width="1.8" stroke-linecap="round"/></svg>',
    bell: '<svg viewBox="0 0 32 32" fill="none" aria-hidden="true"><path d="M6 23h20M8 23a8 8 0 0 1 16 0" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/><circle cx="16" cy="12.5" r="1.9" fill="currentColor"/></svg>',
    close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>',
    send: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg>',
    person: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="8" r="3.5"/><path d="M5 20c0-3.9 3.1-7 7-7s7 3.1 7 7"/></svg>',
    up: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 11v9H4v-9zM7 11l4-8a2 2 0 0 1 2 2v4h6a2 2 0 0 1 2 2.3l-1.2 7A2 2 0 0 1 17.8 20H7"/></svg>',
    down: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 13V4h3v9zM17 13l-4 8a2 2 0 0 1-2-2v-4H5a2 2 0 0 1-2-2.3l1.2-7A2 2 0 0 1 6.2 4H17"/></svg>',
  };

  /* ---------------------------------------------------------------- styles */

  function injectStyles() {
    if (document.getElementById("webchat-styles")) return;
    const style = el("style");
    style.id = "webchat-styles";
    style.textContent = `
.webchat-widget{--fd-primary:#0a0a0a;--fd-brass:#ff4f00;--fd-ivory:#fafaf9;--fd-paper:#ffffff;--fd-ink:#0a0a0a;--fd-ink-2:#404040;--fd-ink-3:#737373;--fd-line:rgba(10,10,10,.09);
  position:fixed;z-index:2147483000;bottom:calc(20px + env(safe-area-inset-bottom,0px));right:20px;font:14px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--fd-ink);-webkit-font-smoothing:antialiased}
.webchat-widget.left{right:auto;left:20px}
.webchat-widget *,.webchat-widget *::before,.webchat-widget *::after{box-sizing:border-box}
.webchat-widget button{font:inherit;cursor:pointer}
.webchat-widget :focus-visible{outline:2px solid var(--fd-brass);outline-offset:2px}
.webchat-toggle{width:60px;height:60px;border-radius:50%;border:0;background:var(--fd-primary);color:var(--fd-brass);display:grid;place-items:center;box-shadow:0 10px 24px -8px rgba(0,0,0,.45),inset 0 0 0 1px rgba(255,255,255,.12);transition:transform .2s ease}
.webchat-toggle:hover{transform:translateY(-2px)}
.webchat-toggle svg{width:32px;height:32px}
.webchat-toggle{position:relative;touch-action:none;-webkit-user-select:none;user-select:none}
.webchat-toggle .fd-bot-bubble{fill:#fff}
.webchat-toggle .fd-bot-eye{fill:var(--fd-primary)}
.webchat-toggle .fd-bot-smile{stroke:var(--fd-primary)}
.webchat-toggle .fd-bot-line{stroke:#fff}
.webchat-toggle .fd-bot-fill{fill:var(--fd-brass)}
.webchat-toggle::after{content:"";position:absolute;top:4px;right:4px;width:12px;height:12px;border-radius:50%;background:#2fbf71;box-shadow:0 0 0 2px var(--fd-primary)}
.webchat-toggle.open::after{display:none}
.webchat-unread{position:absolute;top:-4px;left:-4px;min-width:20px;height:20px;padding:0 5px;border-radius:10px;background:#e5484d;color:#fff;font:600 11px/20px system-ui,sans-serif;text-align:center;box-shadow:0 0 0 2px #fff}
.webchat-widget.dragging .webchat-toggle{cursor:grabbing;transform:scale(1.06);transition:none}
.webchat-widget.dragging .webchat-window{visibility:hidden}
.webchat-header-icon .fd-bot-bubble{fill:var(--fd-brass)}
.webchat-header-icon .fd-bot-eye{fill:var(--fd-primary)}
.webchat-header-icon .fd-bot-smile{stroke:var(--fd-primary)}
.webchat-header-icon .fd-bot-line{stroke:var(--fd-brass)}
.webchat-header-icon .fd-bot-fill{fill:var(--fd-brass)}
.webchat-toggle .webchat-icon-close{display:none}
.webchat-toggle.open .webchat-icon-chat{display:none}
.webchat-toggle.open .webchat-icon-close{display:block;width:24px;height:24px}
.webchat-toggle.ring svg{animation:webchat-ring .6s ease-in-out}
@keyframes webchat-ring{20%{transform:rotate(-12deg)}40%{transform:rotate(10deg)}60%{transform:rotate(-6deg)}80%{transform:rotate(3deg)}}
.webchat-window{position:absolute;bottom:76px;right:0;width:380px;height:min(600px,calc(100vh - 120px));display:flex;flex-direction:column;background:var(--fd-paper);border-radius:18px;overflow:hidden;box-shadow:0 30px 60px -20px rgba(0,0,0,.45),0 0 0 1px var(--fd-line);opacity:0;transform:translateY(12px) scale(.98);pointer-events:none;transition:opacity .2s ease,transform .2s ease}
.webchat-widget.left .webchat-window{right:auto;left:0}
.webchat-window.open{opacity:1;transform:none;pointer-events:auto}
.webchat-header{display:flex;align-items:center;gap:12px;padding:16px 16px 14px;background:var(--fd-primary);color:var(--fd-ivory)}
.webchat-header-icon{width:38px;height:38px;border-radius:50%;display:grid;place-items:center;background:rgba(255,255,255,.08);color:var(--fd-brass);flex:none}
.webchat-header-icon svg{width:22px;height:22px}
.webchat-header-text{flex:1;min-width:0}
.webchat-header h3{margin:0;font:600 17px/1.2 Georgia,"Times New Roman",serif;color:inherit}
.webchat-header p{margin:2px 0 0;font-size:12px;opacity:.8;display:flex;align-items:center;gap:6px}
.webchat-header p::before{content:"";width:6px;height:6px;border-radius:50%;background:#7fd3a5}
.webchat-header.handoff-mode p::before{background:var(--fd-brass)}
.webchat-header-actions{display:flex;gap:6px;align-items:center}
.webchat-handoff-btn{display:inline-flex;align-items:center;gap:6px;border:1px solid rgba(247,242,228,.35);background:transparent;color:var(--fd-ivory);border-radius:999px;padding:5px 10px;font-size:12px}
.webchat-handoff-btn svg{width:14px;height:14px}
.webchat-handoff-btn:hover{background:rgba(255,255,255,.08)}
.webchat-widget [hidden]{display:none!important}
.webchat-header-close{width:32px;height:32px;border:0;border-radius:8px;background:transparent;color:var(--fd-ivory);display:grid;place-items:center}
.webchat-header-close svg{width:18px;height:18px}
.webchat-messages{flex:1;overflow-y:auto;padding:16px;display:flex;flex-direction:column;gap:12px;background:var(--fd-paper)}
.webchat-welcome{background:var(--fd-ivory);border-radius:12px;padding:16px;display:grid;gap:10px}
.webchat-welcome p{margin:0;font:400 16px/1.45 Georgia,"Times New Roman",serif}
.webchat-welcome-suggestions{display:flex;flex-wrap:wrap;gap:8px}
.webchat-suggestion{border:1px solid var(--fd-line);background:var(--fd-paper);color:var(--fd-ink);border-radius:999px;padding:6px 12px;font-size:13px;text-align:left}
.webchat-suggestion:hover{border-color:var(--fd-primary);color:var(--fd-primary)}
.webchat-message-wrapper{display:flex;flex-direction:column;gap:4px;max-width:88%}
.webchat-message-wrapper.user{align-self:flex-end;align-items:flex-end}
.webchat-message{padding:10px 13px;border-radius:14px;word-wrap:break-word;overflow-wrap:anywhere}
.webchat-message p{margin:0}.webchat-message p+p,.webchat-message ul{margin-top:8px}
.webchat-message ul{margin-bottom:0;padding-left:18px}
.webchat-message.user{background:var(--fd-primary);color:#fff;border-bottom-right-radius:4px}
.webchat-message.bot{background:var(--fd-ivory);border-bottom-left-radius:4px}
.webchat-message.agent{background:#e8efe9;border-left:3px solid var(--fd-primary)}
.webchat-live-agent-label{font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--fd-ink-3)}
.webchat-message-time{font-size:11px;color:var(--fd-ink-3)}
.webchat-sources{display:flex;flex-wrap:wrap;gap:6px}
.webchat-sources-label{width:100%;font-size:11px;color:var(--fd-ink-3)}
.webchat-source-link{display:inline-flex;align-items:center;gap:6px;max-width:100%;font-size:12px;color:var(--fd-ink);text-decoration:none;background:var(--fd-paper);border:1px solid var(--fd-line);border-radius:999px;padding:3px 10px 3px 4px}
a.webchat-source-link:hover{border-color:var(--fd-brass)}
.webchat-source-link b{display:inline-grid;place-items:center;min-width:18px;height:18px;border-radius:50%;background:var(--fd-brass);color:var(--fd-ink);font-size:10.5px;font-weight:700}
.webchat-source-link span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.webchat-feedback{display:flex;gap:4px;align-items:center}
.webchat-feedback-btn{width:26px;height:26px;border-radius:6px;border:0;background:transparent;color:var(--fd-ink-3);display:grid;place-items:center}
.webchat-feedback-btn svg{width:14px;height:14px}
.webchat-feedback-btn:hover{background:var(--fd-ivory);color:var(--fd-ink)}
.webchat-feedback-thanks{font-size:11px;color:var(--fd-ink-3)}
.webchat-typing{display:flex;gap:4px;padding:12px 14px;background:var(--fd-ivory);border-radius:14px;width:max-content}
.webchat-typing i{width:6px;height:6px;border-radius:50%;background:var(--fd-ink-3);animation:webchat-blink 1s infinite}
.webchat-typing i:nth-child(2){animation-delay:.15s}.webchat-typing i:nth-child(3){animation-delay:.3s}
@keyframes webchat-blink{0%,60%,100%{opacity:.25}30%{opacity:1}}
.webchat-system-message{align-self:center;text-align:center;font-size:12px;color:var(--fd-ink-3);background:var(--fd-ivory);border-radius:999px;padding:4px 12px}
.webchat-card{border:1px solid var(--fd-line);background:var(--fd-paper);border-radius:12px;padding:14px;display:grid;gap:10px}
.webchat-card p{margin:0}
.webchat-card .row{display:flex;gap:8px;flex-wrap:wrap}
.webchat-card input[type=text],.webchat-card input[type=email]{flex:1 1 140px;min-width:0;height:38px;border:1px solid var(--fd-line);border-radius:10px;padding:0 12px;font:inherit;color:var(--fd-ink);background:#fff}
.webchat-card .hp{position:absolute;left:-9999px;width:1px;height:1px;opacity:0}
.webchat-btn{height:38px;border:0;border-radius:10px;padding:0 14px;background:var(--fd-primary);color:#fff;font-weight:600}
.webchat-btn.ghost{background:transparent;color:var(--fd-ink-2);border:1px solid var(--fd-line)}
.webchat-card .err{color:#a1281a;font-size:12px}
.webchat-handoff-suggestion-buttons{display:flex;gap:8px}
.webchat-input-form{display:flex;gap:8px;padding:12px;border-top:1px solid var(--fd-line);background:#fff}
.webchat-input{flex:1;min-width:0;height:42px;border:1px solid var(--fd-line);border-radius:12px;padding:0 14px;font:inherit;color:var(--fd-ink);background:#fff}
.webchat-input:focus{outline:none;border-color:var(--fd-primary)}
.webchat-send{width:42px;height:42px;border:0;border-radius:12px;background:var(--fd-primary);color:#fff;display:grid;place-items:center;flex:none}
.webchat-send:disabled,.webchat-input:disabled{opacity:.5;cursor:not-allowed}
.webchat-send svg{width:18px;height:18px}
.webchat-branding{display:block;text-align:center;font-size:11px;color:var(--fd-ink-3);padding:0 12px 10px;background:#fff;text-decoration:none}
.webchat-branding a{color:inherit}
.webchat-widget.top{bottom:auto;top:calc(20px + env(safe-area-inset-top,0px))}
.webchat-widget.top .webchat-window{bottom:auto;top:76px;transform:translateY(-12px) scale(.98)}
.webchat-widget.top .webchat-window.open{transform:none}
@media (max-width:640px){
  .webchat-widget,.webchat-widget.left{right:12px;left:auto;bottom:calc(12px + env(safe-area-inset-bottom,0px))}
  .webchat-widget.left{left:12px;right:auto}
  .webchat-window{position:fixed;left:8px;right:8px;width:auto;bottom:calc(80px + env(safe-area-inset-bottom,0px));height:calc(100vh - 110px - env(safe-area-inset-bottom,0px));height:calc(100dvh - 110px - env(safe-area-inset-bottom,0px))}
  .webchat-widget.top{bottom:auto;top:calc(12px + env(safe-area-inset-top,0px))}
  .webchat-widget.top .webchat-window{bottom:auto;top:calc(80px + env(safe-area-inset-top,0px))}
}
.webchat-widget.page{position:fixed;inset:0;display:flex;justify-content:center;padding:0}
.webchat-widget.page .webchat-window{position:relative;inset:auto;width:100%;max-width:760px;height:100%;border-radius:0;opacity:1;transform:none;pointer-events:auto}
.webchat-widget.page .webchat-toggle,.webchat-widget.page .webchat-header-close{display:none}
@media (min-width:800px){.webchat-widget.page{padding:32px 24px}.webchat-widget.page .webchat-window{border-radius:18px}}
@media (prefers-reduced-motion:reduce){.webchat-widget *{animation:none!important;transition:none!important}}
`;
    document.head.appendChild(style);
  }

  /* -------------------------------------------------------------------- UI */

  let root, toggleBtn, windowEl, headerEl, statusEl, titleEl, messagesEl, formEl, inputEl, sendBtn, handoffBtn, brandingEl, welcomeEl;

  function buildUI() {
    root = el("div", "webchat-widget" + (config.display === "page" ? " page" : ""));
    root.setAttribute("data-webchat-widget", "");
    root.innerHTML = `
      <div class="webchat-window" role="dialog" aria-label="Chat" aria-hidden="true">
        <div class="webchat-header">
          <div class="webchat-header-icon">${ICONS.bot}</div>
          <div class="webchat-header-text"><h3></h3><p>Here to help</p></div>
          <div class="webchat-header-actions">
            <button type="button" class="webchat-handoff-btn" title="Talk to a person">${ICONS.person}<span>Person</span></button>
            <button type="button" class="webchat-header-close" aria-label="Close chat">${ICONS.close}</button>
          </div>
        </div>
        <div class="webchat-messages" aria-live="polite"></div>
        <form class="webchat-input-form" autocomplete="off">
          <label class="hp" style="position:absolute;left:-9999px" for="webchat-input-${config.siteId}">Message</label>
          <input class="webchat-input" id="webchat-input-${config.siteId}" type="text" maxlength="4000" placeholder="Ask a question">
          <button type="submit" class="webchat-send" aria-label="Send">${ICONS.send}</button>
        </form>
        <div class="webchat-branding"></div>
      </div>
      <button type="button" class="webchat-toggle" aria-label="Open chat" aria-expanded="false">
        <span class="webchat-icon-chat">${ICONS.bot}</span><span class="webchat-icon-close">${ICONS.close}</span>
      </button>`;
    document.body.appendChild(root);

    toggleBtn = root.querySelector(".webchat-toggle");
    windowEl = root.querySelector(".webchat-window");
    headerEl = root.querySelector(".webchat-header");
    titleEl = root.querySelector(".webchat-header h3");
    statusEl = root.querySelector(".webchat-header p");
    messagesEl = root.querySelector(".webchat-messages");
    formEl = root.querySelector(".webchat-input-form");
    inputEl = root.querySelector(".webchat-input");
    sendBtn = root.querySelector(".webchat-send");
    handoffBtn = root.querySelector(".webchat-handoff-btn");
    brandingEl = root.querySelector(".webchat-branding");

    toggleBtn.addEventListener("click", (e) => {
      if (drag.justMoved) { drag.justMoved = false; e.preventDefault(); return; }
      setOpen(!state.open);
    });
    if (config.display !== "page") enableDragging();
    root.querySelector(".webchat-header-close").addEventListener("click", () => setOpen(false));
    handoffBtn.addEventListener("click", () => startHandoff("user_request"));
    formEl.addEventListener("submit", (e) => {
      e.preventDefault();
      send(inputEl.value);
    });
    applyAppearance();
    renderWelcome();
  }

  /* ------------------------------------------------------------ dragging */

  // Visitors can drag the chat button anywhere on the page. The spot is kept per
  // site (as a share of the window size) until the owner picks another corner.
  const POS_KEY = "webchat_pos_" + config.siteId;
  const drag = { active: false, moved: false, justMoved: false, startX: 0, startY: 0, offX: 0, offY: 0, saved: null };

  function readSavedSpot() {
    try {
      const v = JSON.parse(store.get("localStorage", POS_KEY) || "null");
      if (v && typeof v.x === "number" && typeof v.y === "number") return v;
    } catch (e) {}
    return null;
  }

  function placeAt(left, top) {
    const size = toggleBtn.offsetWidth || 60;
    const maxX = Math.max(8, window.innerWidth - size - 8);
    const maxY = Math.max(8, window.innerHeight - size - 8);
    left = Math.min(Math.max(8, left), maxX);
    top = Math.min(Math.max(8, top), maxY);
    root.style.left = left + "px";
    root.style.top = top + "px";
    root.style.right = "auto";
    root.style.bottom = "auto";
    // Open the chat towards the middle of the screen
    root.classList.toggle("left", left + size / 2 < window.innerWidth / 2);
    root.classList.toggle("top", top + size / 2 < window.innerHeight / 2);
    fitWindow();
  }

  function clearCustomSpot() {
    root.style.left = root.style.top = root.style.right = root.style.bottom = "";
    if (windowEl) windowEl.style.height = "";
  }

  // Keep the open chat inside the screen when the button sits away from a corner
  function fitWindow() {
    if (!windowEl) return;
    if (window.innerWidth <= 640 || !root.style.top) { windowEl.style.height = ""; return; }
    const r = root.getBoundingClientRect();
    const space = root.classList.contains("top") ? window.innerHeight - r.top - 76 - 12 : r.top - 16 - 12;
    windowEl.style.height = Math.max(260, Math.min(600, space)) + "px";
  }

  function applySavedSpot() {
    const spot = readSavedSpot();
    if (spot && spot.corner === config.position) {
      placeAt(spot.x * window.innerWidth, spot.y * window.innerHeight);
    } else {
      clearCustomSpot();
    }
  }

  function enableDragging() {
    toggleBtn.title = "Drag to move";
    toggleBtn.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      const r = root.getBoundingClientRect();
      drag.active = true; drag.moved = false;
      drag.startX = e.clientX; drag.startY = e.clientY;
      drag.offX = e.clientX - r.left; drag.offY = e.clientY - r.top;
      try { toggleBtn.setPointerCapture(e.pointerId); } catch (err) {}
    });
    toggleBtn.addEventListener("pointermove", (e) => {
      if (!drag.active) return;
      if (!drag.moved && Math.hypot(e.clientX - drag.startX, e.clientY - drag.startY) < 6) return;
      if (!drag.moved) { drag.moved = true; root.classList.add("dragging"); }
      placeAt(e.clientX - drag.offX, e.clientY - drag.offY);
    });
    const end = () => {
      if (!drag.active) return;
      drag.active = false;
      root.classList.remove("dragging");
      if (drag.moved) {
        drag.justMoved = true;
        setTimeout(() => { drag.justMoved = false; }, 400);
        const r = root.getBoundingClientRect();
        store.set("localStorage", POS_KEY, JSON.stringify({
          x: r.left / window.innerWidth, y: r.top / window.innerHeight, corner: config.position,
        }));
      }
    };
    toggleBtn.addEventListener("pointerup", end);
    toggleBtn.addEventListener("pointercancel", end);
    window.addEventListener("resize", () => {
      if (root.style.top) applySavedSpot();
    });
  }

  function applyAppearance() {
    root.style.setProperty("--fd-primary", config.primaryColor);
    const corner = config.display === "page" ? "" : String(config.position || "");
    root.classList.toggle("left", corner.endsWith("left"));
    root.classList.toggle("top", corner.startsWith("top"));
    if (config.display !== "page") applySavedSpot();
    titleEl.textContent = config.title;
    if (welcomeEl) welcomeEl.querySelector("p").textContent = config.welcomeMessage;
    if (config.hideBranding) {
      brandingEl.hidden = true;
    } else if (config.brandingText) {
      brandingEl.hidden = false;
      // Built with DOM APIs: the owner's URL must never reach an attribute as raw HTML,
      // and only http(s) links are allowed (no javascript: on the hosted chat page)
      brandingEl.textContent = "";
      const url = String(config.brandingUrl || "");
      if (/^https?:\/\//i.test(url)) {
        const a = document.createElement("a");
        a.href = url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = config.brandingText;
        brandingEl.appendChild(a);
      } else {
        brandingEl.textContent = config.brandingText;
      }
    } else {
      brandingEl.hidden = false;
      brandingEl.innerHTML = 'Answers by <a href="https://github.com/bilalledgergeeks/WebChat" target="_blank" rel="noopener noreferrer">WebChat</a>';
    }
  }

  function quickPrompts() {
    const qp = config.quickPrompts;
    if (qp && qp.enabled === false) return [];
    const list = (qp && Array.isArray(qp.prompts) ? qp.prompts : [])
      .map((p) => (typeof p === "string" ? p : p && p.text))
      .filter(Boolean);
    return list.slice(0, (qp && qp.max_display) || 4);
  }

  function renderWelcome() {
    if (welcomeEl) welcomeEl.remove();
    welcomeEl = el("div", "webchat-welcome", `<p></p><div class="webchat-welcome-suggestions"></div>`);
    welcomeEl.querySelector("p").textContent = config.welcomeMessage;
    // Starter prompts belong to an empty chat, not above a conversation already under way
    if (!chatLog.items.some((it) => it.role === "user" || it.role === "agent")) {
      renderSuggestions(welcomeEl.querySelector(".webchat-welcome-suggestions"));
    }
    messagesEl.prepend(welcomeEl);
  }

  function renderSuggestions(container) {
    container.innerHTML = "";
    quickPrompts().forEach((text) => {
      const b = el("button", "webchat-suggestion");
      b.type = "button";
      b.textContent = text;
      b.addEventListener("click", () => send(text));
      container.appendChild(b);
    });
  }

  function setOpen(open) {
    state.open = open;
    if (open && state.unread) setUnread(0);
    if (open && config.display !== "page") fitWindow();
    windowEl.classList.toggle("open", open);
    windowEl.setAttribute("aria-hidden", String(!open));
    toggleBtn.classList.toggle("open", open);
    toggleBtn.setAttribute("aria-expanded", String(open));
    toggleBtn.setAttribute("aria-label", open ? "Close chat" : "Open chat");
    if (open) {
      setTimeout(() => inputEl.focus(), 150);
    }
  }

  function scrollDown() { messagesEl.scrollTop = messagesEl.scrollHeight; }

  function stamp() { return chatLog.time || timeNow(); }

  function record(item) {
    if (chatLog.restoring) return;
    chatLog.items.push({ ...item, time: timeNow() });
    if (chatLog.items.length > CHAT_KEEP) chatLog.items = chatLog.items.slice(-CHAT_KEEP);
    saveChat();
  }

  function saveChat() {
    const h = state.handoff;
    store.set("localStorage", CHAT_KEY, JSON.stringify({
      savedAt: Date.now(),
      items: chatLog.items,
      savedMessages: state.savedMessages,
      unread: state.unread,
      handoff: h.id ? { id: h.id, mode: h.mode, agentName: h.agentName, seen: [...h.seen].slice(-200) } : null,
    }));
  }

  function addUserMessage(text) {
    record({ role: "user", text });
    const w = el("div", "webchat-message-wrapper user");
    w.appendChild(el("div", "webchat-message user", esc(text)));
    w.appendChild(el("div", "webchat-message-time", stamp()));
    messagesEl.appendChild(w);
    state.transcript.push({ role: "user", content: text });
    scrollDown();
  }

  function addBotMessage(text, sources, messageIndex) {
    record({ role: "bot", text, sources: (sources || []).slice(0, 3).map((x) => ({ title: x && x.title, url: x && x.url })) });
    const w = el("div", "webchat-message-wrapper bot");
    w.appendChild(el("div", "webchat-message bot", formatAnswer(text)));
    const shown = config.showSources ? (sources || []).filter((s) => s && s.title && !String(s.url || "").startsWith("qa://")) : [];
    if (shown.length) {
      const box = el("div", "webchat-sources");
      box.appendChild(el("div", "webchat-sources-label", "From"));
      shown.slice(0, 3).forEach((s, i) => {
        const url = String(s.url || "");
        const isLink = /^https?:\/\//i.test(url);
        const chip = el(isLink ? "a" : "span", "webchat-source-link", `<b>${i + 1}</b><span>${esc(s.title)}</span>`);
        if (isLink) { chip.href = url; chip.target = "_blank"; chip.rel = "noopener noreferrer"; }
        box.appendChild(chip);
      });
      w.appendChild(box);
    }
    const meta = el("div", "webchat-feedback");
    meta.appendChild(el("span", "webchat-message-time", stamp()));
    if (typeof messageIndex === "number") {
      ["positive", "negative"].forEach((kind) => {
        const b = el("button", "webchat-feedback-btn", kind === "positive" ? ICONS.up : ICONS.down);
        b.type = "button";
        b.dataset.feedback = kind;
        b.setAttribute("aria-label", kind === "positive" ? "Helpful" : "Not helpful");
        b.addEventListener("click", () => sendFeedback(messageIndex, kind, meta));
        meta.appendChild(b);
      });
    }
    w.appendChild(meta);
    messagesEl.appendChild(w);
    state.transcript.push({ role: "assistant", content: text });
    scrollDown();
    return w;
  }

  function addAgentMessage(text, name) {
    record({ role: "agent", text, name });
    const w = el("div", "webchat-message-wrapper bot agent");
    w.appendChild(el("div", "webchat-live-agent-label", esc(name || "Team member")));
    w.appendChild(el("div", "webchat-message bot agent", formatAnswer(text)));
    w.appendChild(el("div", "webchat-message-time", stamp()));
    messagesEl.appendChild(w);
    scrollDown();
    if (!chatLog.restoring && !state.open) setUnread(state.unread + 1);
  }
  function addSystemMessage(text) {
    record({ role: "system", text });
    messagesEl.appendChild(el("div", "webchat-system-message", `<span>${esc(text)}</span>`));
    scrollDown();
  }

  // A red count on the chat button for team replies that arrived while it was closed
  function setUnread(n) {
    const changed = state.unread !== n;
    state.unread = n;
    if (changed && !chatLog.restoring) saveChat();
    let badge = toggleBtn.querySelector(".webchat-unread");
    if (!n) { if (badge) badge.remove(); return; }
    if (!badge) { badge = el("span", "webchat-unread"); toggleBtn.appendChild(badge); }
    badge.textContent = n > 9 ? "9+" : String(n);
    toggleBtn.setAttribute("aria-label", `Open chat, ${n} new ${n === 1 ? "reply" : "replies"}`);
  }

  // Replay the saved chat after a reload, then pick up a live chat where it left off
  function restoreChat() {
    let saved = null;
    try { saved = JSON.parse(store.get("localStorage", CHAT_KEY) || "null"); } catch (e) {}
    if (!saved || !Array.isArray(saved.items)) { resetSession(); return; }
    if (Date.now() - (saved.savedAt || 0) > CHAT_TTL) { store.set("localStorage", CHAT_KEY, ""); resetSession(); return; }
    if (typeof saved.savedMessages === "number") state.savedMessages = saved.savedMessages;
    chatLog.items = saved.items.slice(-CHAT_KEEP);
    chatLog.restoring = true;
    try {
      chatLog.items.forEach((it) => {
        chatLog.time = it.time || null;
        if (it.role === "user") addUserMessage(it.text);
        else if (it.role === "bot") addBotMessage(it.text, it.sources);
        else if (it.role === "agent") addAgentMessage(it.text, it.name);
        else if (it.role === "system") addSystemMessage(it.text);
      });
    } finally {
      chatLog.time = null;
      chatLog.restoring = false;
    }
    if (saved.unread > 0) setUnread(saved.unread); // after the history is back, so saving keeps it
    const sh = saved.handoff;
    if (sh && sh.id) {
      const h = state.handoff;
      h.id = sh.id;
      h.mode = sh.mode === "active" ? "active" : "pending";
      h.agentName = sh.agentName || null;
      h.seen = new Set(sh.seen || []);
      h.since = null; // fetch the whole chat once: replies sent while the visitor was away
      setHeaderStatus();
      startHandoffUpdates();
    }
  }

  function showTyping(on) {
    let t = messagesEl.querySelector(".webchat-typing-wrapper");
    if (on && !t) {
      t = el("div", "webchat-typing-wrapper", '<div class="webchat-typing"><i></i><i></i><i></i></div>');
      messagesEl.appendChild(t);
      scrollDown();
    } else if (!on && t) {
      t.remove();
    }
  }

  function setBusy(busy) {
    state.busy = busy;
    inputEl.disabled = busy;
    sendBtn.disabled = busy;
  }

  /* ------------------------------------------------------------------ chat */

  // Give up when nothing has arrived for a while, so the visitor is never left with endless dots
  function answerTimer() {
    const abort = new AbortController();
    let timer = null;
    const again = () => { clearTimeout(timer); timer = setTimeout(() => abort.abort(), ANSWER_WAIT_MS); };
    again();
    return { signal: abort.signal, again, stop: () => clearTimeout(timer) };
  }

  // Show the answer while it is written; returns the finished answer with its sources
  async function readAnswer(reader, wait) {
    const decoder = new TextDecoder();
    let buffer = "", text = "", bubble = null;
    for (;;) {
      const { done, value } = await reader.read();
      wait.again();
      buffer += done ? "" : decoder.decode(value, { stream: true });
      const events = buffer.split("\n\n");
      buffer = events.pop();
      for (const raw of events) {
        if (!raw.startsWith("data: ")) continue;
        const event = JSON.parse(raw.slice(6));
        if (event.error) throw new Error(event.error);
        if (event.delta) {
          text += event.delta;
          if (!bubble) {
            showTyping(false);
            const w = el("div", "webchat-message-wrapper bot webchat-streaming");
            bubble = el("div", "webchat-message bot");
            w.appendChild(bubble);
            messagesEl.appendChild(w);
          }
          bubble.innerHTML = formatAnswer(text);
          scrollDown();
        }
        if (event.done) {
          if (bubble) bubble.parentNode.remove(); // addBotMessage shows it again, with sources and feedback
          return event.done;
        }
      }
      if (done) throw new Error("The answer stopped");
    }
  }

  async function send(raw) {
    const text = String(raw || "").trim();
    if (!text || state.busy) return;
    inputEl.value = "";
    if (welcomeEl) welcomeEl.querySelector(".webchat-welcome-suggestions").innerHTML = "";
    addUserMessage(text);
    state.userMessages += 1;


    if (state.handoff.mode === "pending" || state.handoff.mode === "active") {
      await handoffSend(text);
      return;
    }

    setBusy(true);
    showTyping(true);
    const wait = answerTimer();
    try {
      const res = await fetch(api("/api/chat/stream"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text, session_id: sessionId, site_id: config.siteId }),
        signal: wait.signal,
      });
      const streaming = res.ok && res.body && /event-stream/.test((res.headers && res.headers.get("content-type")) || "");
      const data = streaming ? await readAnswer(res.body.getReader(), wait) : await res.json().catch(() => ({}));
      showTyping(false);
      if (res.status === 403) { const e = new Error(data.detail); e.blocked = true; throw e; }
      if (res.status === 429 && data.detail && data.detail.code === "ai_daily_limit") { showDailyLimit(data.detail.message); return; }
      if (!res.ok) throw new Error(data.detail || "Request failed");
      state.savedMessages += 2;
      addBotMessage(data.answer || "Sorry, I could not find an answer.", data.sources, state.savedMessages - 1);
      if (data.suggest_handoff) suggestHandoff();
      if (config.quickPrompts && config.quickPrompts.show_after_response) {
        const box = el("div", "webchat-welcome-suggestions");
        renderSuggestions(box);
        if (box.children.length) { messagesEl.appendChild(box); scrollDown(); }
      }
    } catch (err) {
      showTyping(false);
      const unfinished = messagesEl.querySelector(".webchat-streaming");
      if (unfinished) unfinished.remove();
      addSystemMessage(err && err.blocked ? "This chat is not available on this website." : "Sorry, something went wrong. Please try again in a moment.");
    } finally {
      wait.stop();
      setBusy(false);
      inputEl.focus();
    }
  }

  async function sendFeedback(index, kind, container) {
    container.querySelectorAll(".webchat-feedback-btn").forEach((b) => b.remove());
    container.appendChild(el("span", "webchat-feedback-thanks", "Thanks for the feedback"));
    try {
      const q = new URLSearchParams({ session_id: sessionId, message_index: String(index), feedback: kind });
      await fetch(api("/api/chat/feedback?" + q.toString()), { method: "POST" });
    } catch (e) {}
  }

  /* --------------------------------------------------------------- handoff */

  function setHeaderStatus() {
    const h = state.handoff;
    headerEl.classList.toggle("handoff-mode", h.mode === "pending" || h.mode === "active");
    statusEl.textContent =
      h.mode === "active" ? "Chatting with " + (h.agentName || "the team") :
      h.mode === "pending" ? "Waiting for a team member" : "Here to help";
    handoffBtn.hidden = h.mode === "pending" || h.mode === "active";
  }

  // Today's AI answers are used up: say so, and offer a person instead (the chat to the team still works)
  function showDailyLimit(message) {
    const card = el("div", "webchat-card webchat-handoff-suggestion webchat-daily-limit",
      `<p>${esc(message || "The assistant has answered all the questions it can for today.")}</p>
       <div class="webchat-handoff-suggestion-buttons">
         <button type="button" class="webchat-btn webchat-handoff-yes">Talk to a person</button>
       </div>`);
    card.querySelector(".webchat-handoff-yes").addEventListener("click", () => { card.remove(); startHandoff("ai_daily_limit"); });
    messagesEl.appendChild(card);
    scrollDown();
  }

  function suggestHandoff() {
    if (state.handoff.mode !== "ai") return;
    const card = el("div", "webchat-card webchat-handoff-suggestion",
      `<p>Would you like to talk to a person?</p>
       <div class="webchat-handoff-suggestion-buttons">
         <button type="button" class="webchat-btn webchat-handoff-yes">Talk to a person</button>
         <button type="button" class="webchat-btn ghost webchat-handoff-no">No, thanks</button>
       </div>`);
    card.querySelector(".webchat-handoff-yes").addEventListener("click", () => { card.remove(); startHandoff("ai_suggested"); });
    card.querySelector(".webchat-handoff-no").addEventListener("click", () => card.remove());
    messagesEl.appendChild(card);
    scrollDown();
  }

  async function availability() {
    try {
      const r = await fetch(api("/api/sites/" + encodeURIComponent(config.siteId) + "/handoff/availability"));
      if (r.ok) return await r.json();
    } catch (e) {}
    return { available: true };
  }

  async function startHandoff(reason) {
    if (state.handoff.mode !== "ai") return;
    if (!state.open) setOpen(true);
    connectHandoff(reason);
  }

  async function connectHandoff(reason) {
    // A second click while the first request is out must not open a second chat
    if (state.handoff.connecting || state.handoff.mode !== "ai") return;
    state.handoff.connecting = true;
    try {
      await requestHandoff(reason);
    } finally {
      state.handoff.connecting = false;
    }
  }

  async function requestHandoff(reason) {
    const a = await availability();
    if (!a.available) { showOfflineForm(a); return; }
    try {
      const r = await fetch(api("/api/handoff"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sessionId, site_id: config.siteId, reason, ai_conversation: state.transcript.slice(-10), website: "" }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error();
      state.handoff.id = d.handoff_id;
      state.handoff.mode = "pending";
      setHeaderStatus();
      toggleBtn.classList.remove("ring"); void toggleBtn.offsetWidth; toggleBtn.classList.add("ring");
      addSystemMessage("Connecting you to the team. Someone will be with you shortly.");
      saveChat();
      startHandoffUpdates();
    } catch (e) {
      addSystemMessage("Sorry, we could not reach the team. Please try again later.");
    }
  }

  function showOfflineForm(a) {
    const card = el("form", "webchat-card webchat-offline-form",
      `<p>${esc(a.offline_message || "The team is away right now. Leave your email and we will get back to you.")}</p>
       ${a.next_available ? `<p class="webchat-message-time">Back ${esc(a.next_available)}</p>` : ""}
       <div class="row webchat-offline-email-form">
         <input class="webchat-offline-email" type="email" autocomplete="email" placeholder="you@example.com" aria-label="Email" required>
         <button type="submit" class="webchat-btn webchat-offline-submit">Send</button>
       </div>
       <div class="err" hidden></div>`);
    card.addEventListener("submit", async (e) => {
      e.preventDefault();
      const email = card.querySelector(".webchat-offline-email").value.trim();
      const errEl = card.querySelector(".err");
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) { errEl.textContent = "Please enter a valid email."; errEl.hidden = false; return; }
      try {
        const r = await fetch(api("/api/handoff"), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ session_id: sessionId, site_id: config.siteId, reason: "user_request", visitor_email: email, ai_conversation: state.transcript.slice(-10), website: "" }),
        });
        if (!r.ok) throw new Error("offline request failed");
        card.replaceWith(el("div", "webchat-system-message webchat-offline-success", "<span>Thanks, the team will email you</span>"));
      } catch (err) {
        errEl.textContent = "Could not send. Please try again.";
        errEl.hidden = false;
      }
    });
    messagesEl.appendChild(card);
    scrollDown();
  }

  async function poll() {
    const h = state.handoff;
    // One request at a time: a slow reply must not let the next poll fetch the same messages
    if (!h.id || h.polling) return;
    h.polling = true;
    h.lastPoll = Date.now();
    const pollingId = h.id;
    try {
      let url = api("/api/handoff/" + encodeURIComponent(h.id) + "/messages");
      if (h.since && !h.needFull) url += "?since=" + encodeURIComponent(h.since);
      h.needFull = false;
      const r = await fetch(url);
      if (r.status === 404) {
        // The chat no longer exists on the server: stop waiting for it
        if (h.id === pollingId) endHandoff("This chat has ended. You are back with the assistant.");
        return;
      }
      if (!r.ok) return;
      const d = await r.json();
      if (h.id !== pollingId) return; // the chat ended while this request was out
      applyHandoffUpdate(d);
    } catch (e) {
    } finally {
      h.polling = false;
    }
  }

  function startHandoffUpdates() {
    const h = state.handoff;
    clearInterval(h.timer);
    openSocket();
    poll();
    // Polling is the backup: every 2.5 s without a live socket, every 15 s with one
    h.timer = setInterval(() => {
      if (!h.wsOpen || h.needFull || Date.now() - h.lastPoll > 15000) poll();
    }, 2500);
  }

  // Shared by polling and the live socket: messages are shown once, in order of arrival
  function applyHandoffUpdate(d) {
    const h = state.handoff;
    if (!h.id) return;
    if (d.status === "active" && h.mode !== "active") {
      h.mode = "active";
      h.agentName = d.agent_name;
      setHeaderStatus();
      addSystemMessage((d.agent_name || "A team member") + " joined the chat");
    }
    (d.messages || []).forEach((m) => {
      const key = m.id != null ? String(m.id) : m.timestamp + "|" + m.content;
      if (h.seen.has(key)) return; // each message is shown once
      h.seen.add(key);
      if (m.role === "agent") addAgentMessage(m.content, m.sender_name);
      if (m.timestamp && (!h.since || String(m.timestamp) > String(h.since))) h.since = m.timestamp;
    });
    if (d.status === "resolved" || d.status === "abandoned") {
      endHandoff(d.status === "resolved" ? "The team marked this chat as resolved. You can keep asking me questions." : "You are back with the assistant.");
      return;
    }
    saveChat();
  }

  // Live updates over a WebSocket; replies arrive the moment the agent sends them
  function openSocket() {
    const h = state.handoff;
    if (!h.id || typeof WebSocket === "undefined") return;
    const id = h.id;
    let ws;
    try {
      const base = config.apiUrl.replace(/^http/i, "ws");
      ws = new WebSocket(base + "/ws/handoff/" + encodeURIComponent(id) + "?session=" + encodeURIComponent(sessionId));
    } catch (e) { return; }
    h.ws = ws;
    ws.onopen = () => { if (h.id === id) { h.wsOpen = true; h.wsRetry = 0; } };
    ws.onmessage = (ev) => {
      if (h.id !== id) return;
      let d;
      try { d = JSON.parse(ev.data); } catch (e) { return; }
      if (d.type === "message" && d.message && d.message.truncated) {
        // Long messages arrive without their text: fetch the whole chat (shown once via h.seen)
        h.needFull = true;
        poll();
      } else if (d.type === "message" && d.message) applyHandoffUpdate({ messages: [d.message] });
      else if (d.type === "status" || d.type === "hello") applyHandoffUpdate({ status: d.status, agent_name: d.agent_name });
    };
    ws.onclose = (ev) => {
      if (h.ws === ws) { h.ws = null; h.wsOpen = false; }
      // Reconnect while the chat is still live (not after a refusal such as an unknown chat)
      if (h.id === id && ev.code < 4400 && h.wsRetry < 8) {
        const wait = Math.min(15000, 1000 * Math.pow(2, h.wsRetry++));
        h.wsTimer = setTimeout(() => { if (h.id === id && !h.ws) openSocket(); }, wait);
      }
    };
  }

  function closeSocket() {
    const h = state.handoff;
    clearTimeout(h.wsTimer);
    const ws = h.ws;
    h.ws = null; h.wsOpen = false; h.wsRetry = 0;
    if (ws) { try { ws.close(1000); } catch (e) {} }
  }

  async function handoffSend(text) {
    try {
      const r = await fetch(api("/api/handoff/" + encodeURIComponent(state.handoff.id) + "/messages"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content: text, sender_name: "Visitor" }),
      });
      if (!r.ok) throw new Error();
    } catch (e) {
      addSystemMessage("Your message could not be sent. Please try again.");
    }
  }

  function endHandoff(message) {
    const h = state.handoff;
    clearInterval(h.timer);
    closeSocket();
    h.mode = "ai"; h.id = null; h.agentName = null; h.since = null; h.timer = null; h.seen = new Set();
    setHeaderStatus();
    addSystemMessage(message);
    saveChat();
  }



  /* ------------------------------------------------------------ site config */

  async function loadSiteConfig() {
    try {
      const r = await fetch(api("/api/sites/" + encodeURIComponent(config.siteId) + "/config"));
      if (r.status === 403) {
        // The site owner allows this chatbot only on their own websites
        console.warn("WebChat: this chatbot is not enabled on " + window.location.hostname + ". Add it under Websites in the dashboard.");
        if (root) root.remove();
        return false;
      }
      if (!r.ok) return true;
      const c = await r.json();
      const a = c.appearance || {};
      config.primaryColor = a.primary_color || config.primaryColor;
      config.title = a.chat_title || config.title;
      config.welcomeMessage = a.welcome_message || config.welcomeMessage;
      config.position = a.position || config.position;
      config.hideBranding = a.hide_branding === true;
      config.brandingText = a.custom_branding_text || null;
      config.brandingUrl = a.custom_branding_url || null;
      if (c.behavior) config.showSources = c.behavior.show_sources !== false;
      config.quickPrompts = c.quick_prompts || null;
      applyAppearance();
      renderWelcome();
    } catch (e) {
      console.warn("WebChat: could not load site settings, using defaults");
    }
    return true;
  }

  /* ------------------------------------------------------------------ start */

  function start() {
    injectStyles();
    buildUI();
    restoreChat();
    if (config.display === "page") {
      setOpen(true);
      loadSiteConfig();
    } else {
      loadSiteConfig();
    }
    window.WebChat = { open: () => setOpen(true), close: () => setOpen(false) };
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
