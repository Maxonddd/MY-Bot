/*!
 * Smart Website ChatBot - embeddable widget
 * Usage (one line on any website):
 *   <script src="https://YOUR-SERVER/widget.js" data-site-key="pk_..." async></script>
 * Optional attributes: data-lang="he|en", data-api="https://YOUR-SERVER" (default: script origin)
 *
 * The widget renders inside a Shadow DOM, so the host page's CSS cannot break it (and vice versa).
 * Name, avatar, colours, welcome text and the topic menu come from the dashboard (widget-config).
 */
(function () {
  "use strict";
  if (window.__smartChatbotLoaded) return;
  window.__smartChatbotLoaded = true;

  var script = document.currentScript || document.querySelector("script[data-site-key]");
  if (!script) return;
  var SITE_KEY = script.getAttribute("data-site-key");
  var API = (script.getAttribute("data-api") || new URL(script.src).origin).replace(/\/$/, "");
  var LANG_ATTR = script.getAttribute("data-lang");
  var NO_TEASER = script.hasAttribute("data-no-teaser");
  var FRAMED = (function () { try { return window.parent !== window; } catch (e) { return true; } })();
  var STORE_KEY = "scb:" + SITE_KEY;
  var LIVE_POLL_MS = 1500, LIVE_WAIT_LIMIT_MS = 180000, AFTER_AGENT_MS = 120000;

  var T = {
    he: {
      open: "פתיחת צ'אט", close: "סגירה", send: "שליחה", placeholder: "כתבו שאלה...", closedInput: "השיחה הסתיימה. אפשר לפתוח שיחה חדשה",
      sources: "מקורות", noAnswer: "את זה לא מצאתי באתר. אפשר לנסות לשאול אחרת, או לדבר עם נציג.", human: "לדבר עם נציג", submit: "שליחת הפרטים", cancel: "ביטול",
      helpful: "האם עזרתי?", thanks: "תודה על הדירוג!", error: "אירעה תקלה. נסו שוב.",
      waze: "ניווט ב-Waze", transit: "תחבורה ציבורית", required: "יש למלא שם ולפחות טלפון או אימייל",
      hours: "שעות", typing: "מקליד/ה", slow: "רק רגע, כותב/ת תשובה...", note: "הערה (לא חובה)", newchat: "שיחה חדשה",
      up: "התשובה עזרה", down: "התשובה לא עזרה", why: "מה היה חסר? (לא חובה)", fbsend: "שליחה",
      fbthanks: "תודה, זה עוזר לנו להשתפר", menu: "תפריט נושאים", online: "מחובר/ת",
      liveNow: "שיחה עם נציג עכשיו", agentRole: "נציג/ת שירות", rateAgent: "איך היה השירות של {name}?", rateAgentThanks: "תודה! הדירוג נשמר עבור {name}.", liveEnd: "סיום שיחה עם הנציג", agent: "נציג/ה",
      noAgent: "אף נציג/ה לא פנוי/ה כרגע. אפשר להשאיר פרטים ונחזור אליך.", leaveDetails: "השארת פרטים",
      you: "את/ה", more: "למידע נוסף", endShort: "סיום שיחה", liveEndAsk: "לסיים את השיחה?", closedNew: "פתיחת שיחה חדשה", related: "אולי יעניין אותך", resize: "גררו כדי לשנות את הגודל. לחיצה כפולה מחזירה לגודל הרגיל",
      heroTitle: "היי, איך אפשר לעזור?", heroLine: "שאלו אותי כל דבר על האתר, ואם צריך אעביר לנציג אנושי.",
      gateText: "כדי להתחיל, הקלידו בבקשה מספר תעודת זהות.", gateId: "מספר תעודת זהות", gateName: "שם (לא חובה)",
      gateGo: "המשך", gateBad: "מספר תעודת הזהות לא תקין. בדקו את הספרות ונסו שוב.",
      gateNo: "מספר תעודת הזהות הזה לא מופיע ברשימת המורשים לשירות הזה.", gateWait: "יותר מדי ניסיונות. נסו שוב בעוד כמה דקות."
    },
    en: {
      open: "Open chat", close: "Close", send: "Send", placeholder: "Type a question...", closedInput: "This chat has ended. Start a new chat",
      sources: "Sources", noAnswer: "I couldn't find that on the website. Try asking differently, or talk to a representative.", human: "Talk to a representative", submit: "Send details", cancel: "Cancel",
      helpful: "Was this helpful?", thanks: "Thanks for the rating!", error: "Something went wrong. Please try again.",
      waze: "Navigate with Waze", transit: "Public transport", required: "Please enter your name and a phone or email",
      hours: "Hours", typing: "typing", slow: "One moment, writing an answer...", note: "Note (optional)", newchat: "New chat",
      up: "This helped", down: "This did not help", why: "What was missing? (optional)", fbsend: "Send",
      fbthanks: "Thanks, this helps us improve", menu: "Topics menu", online: "Online",
      liveNow: "Chat with an agent now", agentRole: "Service agent", rateAgent: "How was {name}'s service?", rateAgentThanks: "Thank you! Your rating for {name} was saved.", liveEnd: "End chat with the agent", agent: "Agent",
      noAgent: "No agent is free right now. Leave your details and we'll get back to you.", leaveDetails: "Leave details",
      you: "You", more: "More information", endShort: "End chat", liveEndAsk: "End this chat?", closedNew: "Start a new chat", related: "You may also want to know", resize: "Drag to resize. Double-click to reset the size",
      heroTitle: "Hi there, how can we help?", heroLine: "Ask me anything about this site. I can also pass you to a person.",
      gateText: "To start, please type your ID number.", gateId: "ID number", gateName: "Name (optional)",
      gateGo: "Continue", gateBad: "That ID number is not valid. Check the digits and try again.",
      gateNo: "This ID number is not on the list of people allowed to use this service.", gateWait: "Too many tries. Please try again in a few minutes."
    }
  };

  var state = { cfg: null, lang: "he", convId: null, busy: false, history: [], rated: false, open: false,
                live: null, liveAfter: "", liveSince: 0, closed: false, identified: false, pending: "" };

  // ---------- storage (sessionStorage can be unavailable) ----------
  function load() {
    try {
      var s = JSON.parse(sessionStorage.getItem(STORE_KEY) || "null");
      if (s) {
        state.convId = s.convId; state.history = s.history || []; state.rated = !!s.rated;
        state.live = s.live || null; state.liveAfter = s.liveAfter || ""; state.liveSince = s.liveSince || 0;
        state.seen = s.seen || []; state.closed = !!s.closed; state.identified = !!s.identified;
      }
    } catch (e) { /* ignore */ }
  }
  function save() {
    try {
      sessionStorage.setItem(STORE_KEY, JSON.stringify({
        convId: state.convId, history: state.history.slice(-60), rated: state.rated,
        live: state.live, liveAfter: state.liveAfter, liveSince: state.liveSince, seen: state.seen || [],
        closed: state.closed, identified: state.identified
      }));
    } catch (e) { /* ignore */ }
  }

  // ---------- helpers ----------
  function t(k) { return (T[state.lang] || T.en)[k]; }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function safeUrl(u) { return /^(https?:|tel:|mailto:)/i.test(u || "") ? u : "#"; }
  function el(tag, attrs, html) {
    var e = document.createElement(tag);
    for (var k in attrs || {}) { if (attrs[k] != null) e.setAttribute(k, attrs[k]); }
    if (html != null) e.innerHTML = html;
    return e;
  }
  function hhmm(ts) {
    var d = new Date(ts || Date.now());
    return ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2);
  }
  // Minimal, safe formatting: escape first, then bullet lines and [n] citations.
  function format(text) {
    var lines = esc(text).replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>").split(/\n+/);
    var html = "", list = "";  // "", "ul" or "ol"
    lines.forEach(function (line) {
      var b = line.match(/^\s*[-*•]\s+(.*)$/), o = line.match(/^\s*\d+[.)]\s+(.*)$/);
      var kind = b ? "ul" : (o ? "ol" : "");
      if (list && kind !== list) { html += "</" + list + ">"; list = ""; }
      if (kind) { if (!list) { html += "<" + kind + ">"; list = kind; } html += "<li>" + (b || o)[1] + "</li>"; }
      else if (line.trim()) html += "<p>" + line + "</p>";
    });
    if (list) html += "</" + list + ">";
    // Citation markers ([1], [2]...) are for checking the answer, not for reading it: the sources
    // are listed under the answer instead.
    // [1], [1][2] and combined forms such as [1,2] or [1, 3-4]
    html = html.replace(/\s*(\[\s*\d+(?:\s*[,\u060C;\-\u2013]\s*\d+)*\s*\])+/g, "").replace(/\s+([.,:;!?])/g, "$1");
    // what is left of the model's own label around them: "(מקור:)", "(מקורות: ,)", "(Source:)"
    html = html.replace(/\s*[(\uFF08]\s*(?:\u05D4?\u05DE\u05E7\u05D5\u05E8(?:\u05D5\u05EA)?|sources?|references?)\s*[:\uFF1A]?[\s,\u060C;]*[)\uFF09]/gi, "")
               .replace(/\s+([.,:;!?])/g, "$1");
    return ltrRuns(html);
  }
  // Phone numbers, hour ranges and e-mail addresses inside Hebrew text: the browser's bidi rules move
  // "+972" to the other end and split "08:00-16:00" over two lines, reversed. Each one is shown as one
  // left-to-right piece that does not break. Only text between tags is touched (never inside a tag).
  // D = any dash a model or a site may use (hyphen, non-breaking hyphen, en/em dash); S = space or NBSP.
  var D = "\\-\u2010\u2011\u2012\u2013\u2014", S = "[\\s\u00a0]";
  var LTR_RUN = new RegExp([
    "[A-Za-z0-9._%+\\-]+@[A-Za-z0-9\\-]+(?:\\.[A-Za-z0-9\\-]+)+",                         // e-mail
    "\\d{1,2}[:.]\\d{2}" + S + "*[" + D + "]" + S + "*\\d{1,2}[:.]\\d{2}",                 // 08:00-16:00
    // +972 8-854-8111, +972-52-1234567, (+972) 8 854 8111: from the plus to the last digit, one piece
    "\\(?\\+\\d{1,3}\\)?(?:" + S + "?[" + D + "]?" + S + "?\\(?\\d+\\)?)+(?:\\/\\d{1,3})?",
    "(?<![\\d\\/])0\\d{1,2}" + S + "?[" + D + "]?" + S + "?\\d{3}" + S + "?[" + D + "]?" + S +
      "?\\d{3,4}(?:\\/\\d{1,3})?(?!\\d)",                                                  // 08-8548101/3, 052-123-4567
    "(?<!\\d)1" + S + "?[" + D + "]?" + S + "?[78]00" + S + "?[" + D + "]?" + S + "?\\d{2,3}" + S + "?[" + D +
      "]?" + S + "?\\d{3}(?!\\d)",                                                         // 1-800-200-300, 1700...
    "\\*\\d{4}(?!\\d)"                                                                     // *2345
  ].join("|"), "g");
  var LTR_OPEN = '<span dir="ltr" style="unicode-bidi:isolate;white-space:nowrap">';
  var HEB = /[\u0590-\u05FF]/;
  function ltrRuns(html) {
    // In a Hebrew answer an invisible right-to-left mark follows each piece, so the full stop or comma after
    // a number stays at the end of the Hebrew sentence (on its left) and never sticks to the number.
    var after = HEB.test(html) ? "\u200f" : "";
    return html.split(/(<[^>]*>)/).map(function (part) {
      if (part.charAt(0) === "<") return part;
      return part.replace(/[\u200e\u200f]/g, "").replace(LTR_RUN, function (m) {
        var digits = m.replace(/\D/g, "").length;
        if (m.indexOf("+") >= 0 && m.indexOf("@") < 0 && digits < 8) return m;  // "+5" is not a phone number
        return LTR_OPEN + m + "</span>" + after;
      });
    }).join("");
  }

  // ---------- styles ----------
  var CSS = [
    ":host{all:initial}",
    "*{box-sizing:border-box;font-family:'Segoe UI',system-ui,-apple-system,'Noto Sans Hebrew',Arial,sans-serif}",
    "button:focus-visible,textarea:focus-visible,input:focus-visible,a:focus-visible{outline:2px solid var(--c);outline-offset:2px}",
    /* launcher */
    ".launcher{position:fixed;bottom:22px;width:60px;height:60px;border-radius:50%;border:none;cursor:pointer;padding:0;overflow:visible;",
    "background:var(--c);color:#fff;box-shadow:0 0 0 1px rgba(16,24,40,.06),0 0 18px rgba(16,24,40,.22);display:flex;align-items:center;justify-content:center;",
    "z-index:2147483000;transition:transform .2s ease,box-shadow .2s ease}",
    ".launcher{animation:lin .5s cubic-bezier(.34,1.56,.64,1) .3s both}",
    ".launcher:hover{transform:scale(1.08)}.launcher:active{transform:scale(.94)}",
    ".launcher{transition:transform .25s cubic-bezier(.34,1.56,.64,1),box-shadow .2s ease}",
    ".launcher .av{width:100%;height:100%;font-size:30px;border:none;margin:0;box-shadow:inset 0 0 0 2px rgba(255,255,255,.35)}",
    /* the focus ring: a round outline the same distance all around the button, only for the keyboard */
    /* no ring on a click or tap; a keyboard user gets a round one, the same distance all around */
    ".launcher{-webkit-tap-highlight-color:transparent}.launcher:focus,.launcher:active{outline:none}",
    ".launcher.kb:focus-visible{outline:2px solid var(--c);outline-offset:3px}",
    ".launcher .ic{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;border-radius:50%;overflow:hidden;transition:transform .35s cubic-bezier(.16,1,.3,1),opacity .2s ease}",
    ".launcher .i-close{opacity:0;transform:rotate(-90deg) scale(.4)}",
    ".launcher[aria-expanded=true] .i-open{opacity:0;transform:rotate(90deg) scale(.4)}",
    ".launcher[aria-expanded=true] .i-close{opacity:1;transform:none}",
    "@keyframes lin{from{opacity:0;transform:scale(.3)}to{opacity:1;transform:none}}",
    ".badge{position:absolute;top:-4px;inset-inline-end:-4px;min-width:22px;height:22px;padding:0 6px;border-radius:999px;background:#E5484D;color:#fff;font-size:12px;font-weight:700;",
    "display:flex;align-items:center;justify-content:center;border:2px solid #fff;z-index:2;animation:pop .4s cubic-bezier(.34,1.56,.64,1) both}",
    ".badge[hidden]{display:none}",
    "@keyframes pop{from{opacity:0;transform:scale(.2)}to{opacity:1;transform:none}}",
    /* teaser: a short greeting that pops out of the launcher */
    ".teaser{position:fixed;bottom:94px;width:300px;max-width:calc(100vw - 40px);background:#fff;color:#101828;border-radius:18px;padding:14px 16px;cursor:pointer;",
    "box-shadow:0 16px 40px rgba(16,24,40,.18),0 0 0 1px rgba(16,24,40,.05);z-index:2147483000;display:flex;gap:10px;align-items:flex-start;",
    "transform-origin:bottom right;animation:tin .45s cubic-bezier(.16,1,.3,1) both;font-size:14px;line-height:1.5}",
    ".teaser.left{transform-origin:bottom left}",
    ".teaser.out{animation:tout .2s ease both}",
    ".teaser .av{box-shadow:0 0 0 1px #EAECF0}",
    ".teaser b{display:block;font-size:13px;color:#475467;font-weight:600;margin-bottom:2px}",
    ".teaser .x{position:absolute;top:-10px;inset-inline-end:-10px;width:26px;height:26px;border-radius:50%;border:none;background:#fff;color:#475467;cursor:pointer;",
    "box-shadow:0 2px 8px rgba(16,24,40,.18);display:flex;align-items:center;justify-content:center;opacity:0;transition:opacity .15s}",
    ".teaser:hover .x,.teaser .x:focus-visible{opacity:1}",
    "@keyframes tin{from{opacity:0;transform:translateY(14px) scale(.85)}to{opacity:1;transform:none}}",
    "@keyframes tout{to{opacity:0;transform:translateY(8px) scale(.92)}}",
    /* panel */
    ".panel{position:fixed;bottom:96px;width:400px;max-width:calc(100vw - 24px);height:660px;max-height:calc(100vh - 116px);",
    "background:#fff;border-radius:20px;box-shadow:0 24px 64px rgba(16,24,40,.20),0 4px 14px rgba(16,24,40,.08);",
    "display:none;flex-direction:column;overflow:hidden;z-index:2147482999;color:#101828;",
    /* Closed: gone at once (no shrinking toward the button, which showed the panel's dark header behind the
       button while it closed) and not clickable. Opening keeps a short rise from the button. */
    "transform-origin:calc(100% - 30px) calc(100% + 44px);opacity:0;visibility:hidden;pointer-events:none;transition:none}",
    ".panel.left{transform-origin:30px calc(100% + 44px)}",
    ".panel.open{display:flex}",
    ".panel.shown{opacity:1;visibility:visible;pointer-events:auto;animation:pin .32s cubic-bezier(.16,1,.3,1) both}",
    "@keyframes pin{from{opacity:0;transform:translateY(16px) scale(.96)}to{opacity:1;transform:none}}",
    ".right{right:22px}.left{left:22px}",
    /* header: tall welcome while the conversation is fresh, compact after */
    ".head{position:relative;background:var(--c);color:#fff;padding:14px 16px;display:flex;flex-wrap:wrap;align-items:center;column-gap:12px;row-gap:0;flex:none;transition:padding .4s cubic-bezier(.16,1,.3,1)}",
    ".head::after{content:'';position:absolute;inset:0;background:linear-gradient(180deg,rgba(255,255,255,.08),rgba(0,0,0,.06));pointer-events:none}",
    ".head>*{position:relative;z-index:1}",
    ".head .who{flex:1;min-width:0}",
    ".head h2{font-size:16px;margin:0;font-weight:650;display:flex;align-items:center;gap:8px;flex-wrap:wrap;letter-spacing:-.01em}",
    ".head .sub{font-size:12.5px;opacity:.9;display:flex;align-items:center;gap:6px;margin-top:3px}",
    ".dot{width:8px;height:8px;border-radius:50%;background:#4ADE80;box-shadow:0 0 0 3px rgba(74,222,128,.25)}",
    ".beta{font-size:10.5px;font-weight:600;background:rgba(255,255,255,.2);border-radius:999px;padding:2px 8px}",
    ".head button{background:transparent;border:none;color:#fff;cursor:pointer;font-size:14px;min-width:34px;height:34px;padding:0 10px;border-radius:10px;flex:none;display:flex;align-items:center;justify-content:center;gap:6px}",
    ".head button[hidden]{display:none}",
    ".head button:hover{background:rgba(255,255,255,.16)}",
    ".hero{flex-basis:100%;max-height:0;opacity:0;overflow:hidden;margin-top:0;transform:translateY(-6px);transition:max-height .4s cubic-bezier(.16,1,.3,1),opacity .25s ease,margin .4s cubic-bezier(.16,1,.3,1),transform .4s cubic-bezier(.16,1,.3,1)}",
    ".fresh .head{padding:22px 22px 26px}",
    ".head .av{transition:width .4s cubic-bezier(.16,1,.3,1),height .4s cubic-bezier(.16,1,.3,1),font-size .4s cubic-bezier(.16,1,.3,1)}",
    ".fresh .head .av{width:48px;height:48px;font-size:26px}",
    ".fresh .hero{max-height:160px;opacity:1;margin-top:12px;transform:none}",
    ".fresh .hero b{animation:up .5s cubic-bezier(.16,1,.3,1) .12s both}.fresh .hero span{animation:up .5s cubic-bezier(.16,1,.3,1) .2s both}",
    "@keyframes up{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}",
    ".hero b{display:block;font-size:24px;font-weight:700;line-height:1.25;letter-spacing:-.02em}",
    ".hero span{display:block;font-size:14px;opacity:.88;margin-top:6px;line-height:1.5}",
    ".av{flex:none;width:36px;height:36px;border-radius:50%;background:#fff;display:flex;align-items:center;justify-content:center;font-size:20px;overflow:hidden;box-shadow:0 0 0 2px rgba(255,255,255,.35)}",
    ".av img{width:100%;height:100%;object-fit:cover}",
    ".av.small{width:28px;height:28px;font-size:15px;box-shadow:0 0 0 1px #EAECF0}",
    ".av.agent{background:#3E63DD;color:#fff;font-weight:700;font-size:12.5px;letter-spacing:.02em}",
    ".head .av.agent{font-size:15px}",
    ".with-agent .head .sub{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
    ".with-agent .head .sub .dot{display:inline-block;vertical-align:middle;margin-inline-end:6px}",
    ".av.agent img{width:100%;height:100%;object-fit:cover}",
    /* messages */
    ".msgs{flex:1;overflow-y:auto;padding:18px 16px 10px;display:flex;flex-direction:column;gap:6px;background:#fff;scroll-behavior:smooth}",
    ".msgs,.chips{transition:background .4s ease}",
    ".fresh .msgs,.fresh .chips{background:#F9FAFB}",
    ".row{display:flex;gap:8px;align-items:flex-end;max-width:88%;margin-top:6px;animation:in .35s cubic-bezier(.16,1,.3,1) both}",
    ".row.user{animation:none}.row.user .m{animation:upop .32s cubic-bezier(.34,1.56,.64,1) both;transform-origin:bottom right}",
    "[dir=rtl] .row.user .m{transform-origin:bottom left}",
    "@keyframes upop{from{opacity:0;transform:scale(.6) translateY(8px)}to{opacity:1;transform:none}}",
    ".row.bot,.row.agent{align-self:flex-start}.row.user{align-self:flex-end;flex-direction:row-reverse}",
    ".row.bot+.row.bot .av,.row.agent+.row.agent .av{visibility:hidden}",
    ".row.bot+.row.bot,.row.user+.row.user,.row.agent+.row.agent{margin-top:0}",
    ".m{padding:10px 14px;border-radius:18px;font-size:14.5px;line-height:1.6;word-wrap:break-word;min-width:0}",
    ".m p{margin:0 0 6px}.m p:last-child{margin:0}.m ul,.m ol{margin:4px 0;padding-inline-start:20px}.m li{margin:3px 0}",
    ".m b{font-weight:650}",
    ".user .m{background:var(--c);color:#fff;border-end-end-radius:6px}",
    ".bot .m{background:#F2F4F7;border-end-start-radius:6px}",
    ".agent .m{background:#EEF2FF;border-end-start-radius:6px}",
    ".meta{display:flex;gap:6px;align-items:center;font-size:11px;color:#667085;margin-bottom:3px}",
    ".meta b{color:#344054;font-weight:600}",
    ".user .meta{color:rgba(255,255,255,.8)}.user .meta b{color:#fff}",
    ".sys{align-self:center;font-size:12px;color:#475467;background:#F2F4F7;border-radius:999px;padding:5px 14px;text-align:center;max-width:90%;margin:8px 0}",
    ".cite{display:inline-block;min-width:16px;padding:0 4px;margin:0 2px;font-size:11px;border-radius:8px;background:#EAECF0;color:#344054;text-decoration:none;text-align:center}",
    ".fb{margin-top:8px;display:flex;gap:4px;align-items:center;font-size:12px;color:#667085}",
    ".fb button{border:1px solid #EAECF0;background:#fff;border-radius:999px;padding:2px 9px;cursor:pointer;font-size:13px;line-height:1.6;transition:border-color .15s}",
    ".fb button:hover{border-color:var(--c)}",
    ".fb .why{display:flex;gap:4px;width:100%}",
    ".fb .why input{flex:1;min-width:0;border:1px solid #D0D5DD;border-radius:8px;padding:4px 8px;font:inherit;font-size:12px}",
    ".fb .why button{font-size:12px}",
    ".src{margin-top:10px;padding:8px 10px;border-radius:12px;background:#fff;font-size:12.5px;display:grid;gap:4px}",
    ".src>div{font-size:11px;color:#667085;font-weight:600}",
    ".src a,.src span{display:flex;align-items:center;gap:6px;color:#344054;text-decoration:none;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
    ".src a:hover{color:var(--c)}",
    ".src a::before,.src span::before{content:'';flex:none;width:14px;height:14px;background:currentColor;opacity:.55;",
    "-webkit-mask:url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round'%3E%3Cpath d='M10 14a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1 1'/%3E%3Cpath d='M14 10a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1-1'/%3E%3C/svg%3E\") center/contain no-repeat;",
    "mask:url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round'%3E%3Cpath d='M10 14a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1 1'/%3E%3Cpath d='M14 10a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1-1'/%3E%3C/svg%3E\") center/contain no-repeat}",
    /* topics: a card of options */
    ".msgs>*{flex-shrink:0}",  /* in a full window every row keeps its height and the list scrolls (a row squeezed to 0 hid the "new chat" button) */
    ".menu{display:flex;flex-direction:column;align-self:stretch;margin:8px 0 4px;background:#fff;border-radius:16px;box-shadow:0 1px 3px rgba(16,24,40,.08),0 0 0 1px #EAECF0;overflow:hidden;animation:in .25s ease both}",
    ".menu button{background:#fff;border:none;border-top:1px solid #F2F4F7;color:#101828;padding:13px 16px;font-size:14px;font-weight:550;cursor:pointer;",
    "text-align:start;line-height:1.4;display:flex;align-items:center;justify-content:space-between;gap:10px;transition:background .15s}",
    ".menu button:first-child{border-top:none}",
    ".menu button:hover{background:#F9FAFB;color:var(--c)}",
    ".menu button::after{content:'';flex:none;width:16px;height:16px;background:currentColor;opacity:.45;transform:scaleX(var(--flip,1));",
    "-webkit-mask:url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M9 6l6 6-6 6'/%3E%3C/svg%3E\") center/contain no-repeat;",
    "mask:url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M9 6l6 6-6 6'/%3E%3C/svg%3E\") center/contain no-repeat}",
    "[dir=rtl] .menu button::after{--flip:-1}",
    ".links{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}",
    ".links a,.act{display:inline-flex;align-items:center;border:1px solid #D0D5DD;background:#fff;color:#344054;border-radius:999px;padding:7px 13px;font-size:13px;font-weight:550;cursor:pointer;text-decoration:none;transition:border-color .15s,color .15s}",
    ".links a:hover,.act:hover{border-color:var(--c);color:var(--c)}",
    ".act.solid{background:var(--c);border-color:var(--c);color:#fff}",
    ".act{margin-top:10px;margin-inline-end:6px}",
    ".related{margin-top:12px;border-top:1px solid #EAECF0;padding-top:8px;display:flex;flex-direction:column}",
    ".rel-h{font-size:12px;font-weight:600;color:#667085;margin-bottom:2px}",
    ".related button{all:unset;cursor:pointer;font-size:13.5px;color:var(--c);padding:6px 0;border-bottom:1px solid #F2F4F7;line-height:1.4}",
    ".related button:last-child{border-bottom:none}",
    ".related button:hover{text-decoration:underline}",
    ".chips{display:flex;flex-wrap:wrap;gap:6px;padding:0 16px 10px;background:#fff}",
    ".chip{border:1px solid #D0D5DD;background:#fff;color:#344054;border-radius:999px;padding:6px 12px;font-size:13px;cursor:pointer}",
    ".chip:hover{border-color:var(--c);color:var(--c)}",
    /* composer */
    ".foot{padding:10px 14px 14px;background:#fff;flex:none}",
    ".composer{display:flex;align-items:flex-end;gap:8px;border:1px solid #D0D5DD;border-radius:24px;padding:6px 6px 6px 14px;background:#fff;transition:border-color .15s,box-shadow .15s}",
    "[dir=rtl] .composer{padding:6px 14px 6px 6px}",
    ".composer:focus-within{border-color:var(--c);box-shadow:0 0 0 4px color-mix(in srgb,var(--c) 15%,transparent)}",
    ".foot textarea{flex:1;resize:none;border:none;outline:none;background:transparent;padding:8px 0;font-size:14.5px;line-height:1.45;height:38px;max-height:120px;color:#101828}",
    ".foot textarea::placeholder{color:#98A2B3}",
    ".send{flex:none;width:36px;height:36px;border-radius:50%;border:none;background:var(--c);color:#fff;cursor:pointer;display:flex;align-items:center;justify-content:center;transition:opacity .2s ease,transform .3s cubic-bezier(.34,1.56,.64,1)}",
    ".send:hover{transform:scale(1.05)}",
    ".send[disabled]{opacity:.35;cursor:default;transform:scale(.86)}",
    "[dir=rtl] .send svg{transform:scaleX(-1)}",
    ".brandline{text-align:center;font-size:11px;color:#98A2B3;margin-top:8px}",
    /* typing */
    ".typing{display:flex;gap:4px;padding:4px 2px}",
    ".typing span{display:inline-block;width:7px;height:7px;border-radius:50%;background:#98A2B3;animation:b 1.2s infinite}",
    ".slow{font-size:12px;color:#667085;margin-top:6px}",
    ".typing span:nth-child(2){animation-delay:.15s}.typing span:nth-child(3){animation-delay:.3s}",
    "@keyframes b{0%,80%,100%{opacity:.35;transform:translateY(0)}40%{opacity:1;transform:translateY(-3px)}}",
    "@keyframes in{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}",
    ".sys,.rate,.chip,.links a,.act,.src,.card,form.hf{animation:in .35s cubic-bezier(.16,1,.3,1) both}",
    ".menu button{animation:in .4s cubic-bezier(.16,1,.3,1) both}",
    /* forms, cards, rating */
    "form.hf{display:flex;flex-direction:column;gap:8px;margin-top:10px}",
    ".choice{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}.choice .act{margin:0}",
    "form.hf label{font-size:12px;color:#475467;font-weight:550}",
    "form.hf input,form.hf textarea{border:1px solid #D0D5DD;border-radius:10px;padding:9px 11px;font-size:14px;width:100%;background:#fff;font-family:inherit}",
    "form.hf input:focus,form.hf textarea:focus{outline:none;border-color:var(--c);box-shadow:0 0 0 3px color-mix(in srgb,var(--c) 15%,transparent)}",
    "form.hf .btns{display:flex;gap:8px;margin-top:4px}",
    "form.hf button{flex:1;border-radius:10px;padding:10px;font-size:13.5px;font-weight:600;cursor:pointer;border:1px solid var(--c)}",
    "form.hf button[type=submit]{background:var(--c);color:#fff}form.hf button[type=button]{background:#fff;color:var(--c)}",
    ".err{color:#D92D20;font-size:12px}",
    ".card{margin-top:10px;border-radius:14px;padding:12px 14px;background:#fff;font-size:13px;box-shadow:0 0 0 1px #EAECF0}",
    ".card b{font-size:14px}.card div{margin:3px 0}.card a{color:var(--c)}",
    ".rate{display:flex;align-items:center;gap:4px;font-size:13px;color:#475467;align-self:center;background:#fff;border-radius:999px;padding:6px 14px;box-shadow:0 0 0 1px #EAECF0;margin:8px 0}",
    /* stars fill from the first (next to the text, on the right in Hebrew) up to the one pointed at or chosen */
    ".rate .stars{display:inline-flex;gap:2px}",
    ".agent-rate{flex-wrap:wrap;justify-content:center;gap:8px;padding:10px 14px;border-radius:16px}",
    ".agent-rate .rate-q{font-weight:600;color:#344054}",
    ".rate button{background:none;border:none;font-size:22px;line-height:1;cursor:pointer;padding:0 1px;color:#E4E7EC;",
    "-webkit-text-stroke:1px #C9CED6;transition:color .15s ease,-webkit-text-stroke-color .15s ease,transform .15s ease}",
    ".rate button.on{color:#f5b301;-webkit-text-stroke-color:#e0a100}",
    ".rate button:hover,.rate button:focus-visible{transform:scale(1.12)}",
    /* Resizing the open chat on a computer: the top edge, the inner side edge (toward the middle of the
       screen) and the corner between them. Shown only while the chat is wide enough to resize (.rz-on). */
    ".rz{position:absolute;z-index:3;touch-action:none;display:none}",
    ".panel.rz-on .rz{display:block}",
    ".rz-top{top:0;left:18px;right:18px;height:7px;cursor:ns-resize}",
    ".rz-side{top:18px;bottom:0;width:7px;cursor:ew-resize}",
    ".rz-corner{top:0;width:20px;height:20px}",
    ".panel.in-left .rz-side,.panel.in-left .rz-corner{left:0}.panel.in-right .rz-side,.panel.in-right .rz-corner{right:0}",
    ".panel.in-left .rz-corner{cursor:nwse-resize}.panel.in-right .rz-corner{cursor:nesw-resize}",
    /* two short diagonal lines just inside the rounded corner */
    ".rz-corner::before{content:'';position:absolute;top:5px;width:14px;height:14px;opacity:.5;transition:opacity .15s ease}",
    ".panel.in-left .rz-corner::before{left:5px;background:linear-gradient(135deg,transparent 0 33%,#fff 33% 41%,transparent 41% 58%,#fff 58% 66%,transparent 66%)}",
    ".panel.in-right .rz-corner::before{right:5px;background:linear-gradient(225deg,transparent 0 33%,#fff 33% 41%,transparent 41% 58%,#fff 58% 66%,transparent 66%)}",
    ".rz-corner:hover::before,.panel.is-resizing .rz-corner::before{opacity:.95}",
    /* while dragging: no transition anywhere in the chat (each frame shows the size at once) and no text
       selection. Animations are left alone: switching the opening animation off and on would replay it. */
    ".panel.is-resizing,.panel.is-resizing *{transition:none!important;user-select:none!important;-webkit-user-select:none!important}",
    "@media (max-width:480px){.panel{bottom:0;right:0;left:0;width:100vw;max-width:100vw;height:100%;max-height:100%;border-radius:0;transform:translateY(40px);transform-origin:bottom center}.launcher.hide-m{display:none}.teaser{bottom:90px}" +
      /* 16px or more: iPhone does not zoom the page in when the visitor taps the text box */
      ".foot textarea,form.hf input,form.hf textarea,.fb .why input{font-size:16px}}",
    "@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}"
  ].join("");

  var ICON_CHAT = '<span class="ic i-open"><svg width="28" height="28" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 3.5c4.97 0 9 3.36 9 7.5s-4.03 7.5-9 7.5c-.9 0-1.77-.1-2.6-.3L5 20l.9-3.4C4.12 15.24 3 13.22 3 11c0-4.14 4.03-7.5 9-7.5z" fill="#fff"/></svg></span>';
  var ICON_X = '<span class="ic i-close"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M6 9l6 6 6-6" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>';
  var ICON_CLOSE = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg>';
  var ICON_SEND = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M5 12h13M13 6l6 6-6 6" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  var ICON_MENU = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h10" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg>';
  var ICON_NEW = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 5v14M5 12h14" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg>';

  function avatarHtml(small) {
    var a = (state.cfg.avatar || "").trim(), cls = "av" + (small ? " small" : "");
    if (/^(https?:|data:image\/)/i.test(a)) return '<span class="' + cls + '"><img alt="" src="' + esc(a) + '"></span>';
    return '<span class="' + cls + '" aria-hidden="true">' + esc(a || "🤖") + "</span>";
  }

  // ---------- DOM ----------
  var host, root, panel, msgs, input, sendBtn, chips, launcher, subEl, endLiveBtn, menuBtn, newBtn, headAv, headTitle, headMode = "";
  function botTitleHtml() {
    return esc(state.cfg.title) + (state.cfg.beta_label ? '<span class="beta">' + esc(state.cfg.beta_label) + "</span>" : "");
  }
  // An agent's picture, or their initials on a calm colour when they have no picture.
  function initials(name) {
    var w = String(name || "?").trim().split(/\s+/);
    return (w[0] || "?").charAt(0) + (w.length > 1 ? w[w.length - 1].charAt(0) : "");
  }
  function agentAvatar(small) {
    var a = state.agent || {}, cls = "av agent" + (small ? " small" : "");
    if (a.avatar_url) return '<span class="' + cls + '" aria-hidden="true"><img alt="" src="' + esc(API + a.avatar_url) + '"></span>';
    return '<span class="' + cls + '" aria-hidden="true">' + esc(initials(a.name || state.agentName)) + "</span>";
  }

  function build() {
    host = document.createElement("div");
    host.id = "smart-chatbot-root";
    document.body.appendChild(host);
    root = host.attachShadow({ mode: "open" });
    root.appendChild(el("style", null, CSS));
    var side = state.cfg.position === "left" ? "left" : "right";
    host.style.setProperty("--c", state.cfg.primary_color || "#0E7C66");
    var rtl = state.lang === "he";

    launcher = el("button", { "class": "launcher " + side, "aria-label": t("open") + ": " + state.cfg.title, "aria-expanded": "false" },
      launcherHtml());
    panel = el("div", { "class": "panel " + side, role: "dialog", "aria-label": state.cfg.title, dir: rtl ? "rtl" : "ltr", lang: state.lang });

    var head = el("div", { "class": "head" });
    headAv = el("span", null, avatarHtml(false));
    head.appendChild(headAv);
    var who = el("div", { "class": "who" });
    headTitle = el("h2", null, botTitleHtml());
    who.appendChild(headTitle);
    subEl = el("div", { "class": "sub" });
    who.appendChild(subEl);
    head.appendChild(who);
    menuBtn = el("button", { type: "button", "aria-label": t("menu"), title: t("menu") }, ICON_MENU);
    if ((state.cfg.menu || []).length) head.appendChild(menuBtn);
    endLiveBtn = el("button", { type: "button", hidden: "", "aria-label": t("liveEnd"), title: t("liveEnd") }, esc(t("endShort")));
    head.appendChild(endLiveBtn);
    newBtn = el("button", { type: "button", "aria-label": t("newchat"), title: t("newchat") }, ICON_NEW);
    var closeBtn = el("button", { type: "button", "aria-label": t("close") }, ICON_CLOSE);
    head.appendChild(newBtn); head.appendChild(closeBtn);
    head.appendChild(el("div", { "class": "hero" }, "<b>" + esc(t("heroTitle")) + "</b><span>" + esc(state.cfg.subtitle_long || t("heroLine")) + "</span>"));

    msgs = el("div", { "class": "msgs", role: "log", "aria-live": "polite" });
    chips = el("div", { "class": "chips" });
    var foot = el("div", { "class": "foot" });
    var composer = el("div", { "class": "composer" });
    input = el("textarea", { rows: "1", placeholder: t("placeholder"), "aria-label": t("placeholder"), maxlength: "2000" });
    sendBtn = el("button", { type: "button", "class": "send", "aria-label": t("send"), title: t("send") }, ICON_SEND);
    composer.appendChild(input); composer.appendChild(sendBtn); foot.appendChild(composer);
    input.addEventListener("input", function () {
      input.style.height = "38px"; input.style.height = Math.min(120, input.scrollHeight) + "px";
      sendBtn.disabled = state.busy || !input.value.trim();
    });
    sendBtn.disabled = true;
    panel.appendChild(head); panel.appendChild(msgs); panel.appendChild(chips); panel.appendChild(foot);
    addResizeHandles();
    root.appendChild(panel); root.appendChild(launcher);

    launcher.addEventListener("click", function () { unlockAudio(); toggle(!state.open); });
    // The ring shows only to someone using the keyboard (Tab). Some browsers also showed it after a click.
    launcher.addEventListener("keyup", function (e) { if (e.key === "Tab") launcher.classList.add("kb"); });
    launcher.addEventListener("pointerdown", function () { launcher.classList.remove("kb"); });
    launcher.addEventListener("blur", function () { launcher.classList.remove("kb"); });
    setTimeout(showTeaser, 4000);
    closeBtn.addEventListener("click", function () { toggle(false); });
    newBtn.addEventListener("click", resetChat);
    menuBtn.addEventListener("click", function () { renderMenu(true); });
    endLiveBtn.addEventListener("click", endLive);
    sendBtn.addEventListener("click", function () { send(input.value); });
    input.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(input.value); }
    });
    panel.addEventListener("keydown", function (e) { if (e.key === "Escape") toggle(false); });
    updateHeader();
    renderHistory();
    if (state.closed) { state.closed = false; markClosed(); }
    if (state.live === "waiting" || state.live === "live") startPolling();
    watch();
  }

  function updateHeader() {
    var live = state.live === "live" && state.agentName;
    // Like a delivery app: while a person handles the chat, the header shows that person (picture, name, role);
    // when they hand the chat back to the bot, the header is the organisation's again.
    var mode = live ? "agent:" + state.agentName + ":" + ((state.agent || {}).avatar_url || "") : "bot";
    if (mode !== headMode) {
      headMode = mode;
      headAv.innerHTML = live ? agentAvatar(false) : avatarHtml(false);
      headTitle.innerHTML = live ? esc(state.agentName) : botTitleHtml();
      panel.classList.toggle("with-agent", !!live);
    }
    var role = live ? ((state.agent || {}).title || t("agentRole")) + " · " + (state.cfg.site_name || state.cfg.title) : "";
    subEl.innerHTML = '<span class="dot" aria-hidden="true"></span>' + esc(live ? role : (state.cfg.subtitle || t("online")));
    var busyLive = state.live === "waiting" || state.live === "live";
    panel.classList.toggle("fresh", !busyLive && !state.history.some(function (h) { return h.role === "user"; }));
    var open = !!state.convId && !state.closed && state.history.some(function (h) { return h.role === "user"; });
    endLiveBtn.hidden = !open;
    newBtn.hidden = open;  // one of the two: keeps the header roomy
    menuBtn.hidden = busyLive;
  }

  // Only the name of the visitor's time zone (e.g. "Asia/Jerusalem"), so "what time is it?" is answered in their time.
  function visitorTz() {
    try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (e) { return ""; }
  }
  function launcherHtml() {
    return ICON_CHAT + ICON_X +  // the bot's picture is in the header and next to its messages, not on the button
      '<span class="badge" hidden aria-hidden="true"></span>';
  }
  function setBadge(nr) {
    var b = launcher.querySelector(".badge");
    if (!b) return;
    if (!nr) { b.hidden = true; return; }
    b.textContent = nr > 9 ? "9+" : String(nr);
    b.hidden = false; b.style.animation = "none"; void b.offsetWidth; b.style.animation = "";
  }

  // A short greeting next to the launcher, once per visit, like a person saying hi.
  var teaser = null, teaserTimer = null;
  function showTeaser() {
    var key = "scb-teased:" + SITE_KEY;
    try { if (sessionStorage.getItem(key)) return; } catch (e) {}
    if (state.open || state.cfg.teaser === false || NO_TEASER) return;
    if (state.history.some(function (h) { return h.role === "user"; })) return;
    var side = state.cfg.position === "left" ? "left" : "right";
    var text = String(state.cfg.welcome || "").replace(/\s+/g, " ");
    if (text.length > 110) text = text.slice(0, 107).replace(/\s+\S*$/, "") + "...";
    teaser = el("div", { "class": "teaser " + side, role: "button", tabindex: "0", dir: state.lang === "he" ? "rtl" : "ltr" },
      avatarHtml(true) + "<div><b>" + esc(state.cfg.title) + "</b>" + esc(text) + "</div>");
    var x = el("button", { type: "button", "class": "x", "aria-label": t("close") }, ICON_CLOSE.replace('width="18" height="18"', 'width="12" height="12"'));
    teaser.appendChild(x);
    x.addEventListener("click", function (e) { e.stopPropagation(); hideTeaser(); });
    teaser.addEventListener("click", function () { unlockAudio(); toggle(true); });
    teaser.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(true); } });
    root.appendChild(teaser);
    try { sessionStorage.setItem(key, "1"); } catch (e) {}
    teaserTimer = setTimeout(hideTeaser, 15000);
  }
  function hideTeaser() {
    clearTimeout(teaserTimer);
    if (!teaser) return;
    var tz = teaser; teaser = null;
    tz.classList.add("out");
    setTimeout(function () { if (tz.parentNode) tz.parentNode.removeChild(tz); }, 220);
  }

  // ---------- resizing the open chat (computer) ----------
  // Like a window: drag the top edge, the inner side edge or the corner between them. The size is kept for
  // this site (localStorage) and a double-click on the corner brings back the normal size. Never smaller
  // than 300x380 (the text box and the X stay visible) and never past 800px / 90% of the width or 85% of
  // the height of the screen. On a phone (640px or less) the chat fills the screen and has no handles.
  // In the dashboard's test frame the dashboard tells us its window size and side (hostView), and we tell
  // it the size we need, so the frame grows with the chat.
  var SIZE_KEY = "scb-size:" + SITE_KEY, MIN_W = 300, MIN_H = 380, hostView = null, resizing = false;
  // In the dashboard's frame the frame is (chat + FRAME_W) wide and (chat + FRAME_H) high, and the chat keeps
  // its place from the frame's anchored side, so the frame growing a moment later never moves the chat.
  var FRAME_W = 100, FRAME_H = 120, FRAME_GAP = FRAME_W - 22;
  function viewSize() { return hostView || { w: window.innerWidth, h: window.innerHeight }; }
  function narrow() {
    if (FRAMED) return !hostView || hostView.w <= 640;
    return !!(window.matchMedia && window.matchMedia("(max-width:640px)").matches);
  }
  function sizeLimits() {
    var v = viewSize();
    return {
      minW: MIN_W, minH: MIN_H,
      maxW: Math.max(MIN_W, Math.min(800, Math.floor(v.w * 0.9), v.w - 34)),
      maxH: Math.max(MIN_H, Math.min(Math.floor(v.h * 0.85), v.h - 116))
    };
  }
  function clampSize(w, h) {
    var l = sizeLimits();
    return { w: Math.round(Math.min(l.maxW, Math.max(l.minW, w))), h: Math.round(Math.min(l.maxH, Math.max(l.minH, h))) };
  }
  function savedSize() {
    try {
      var s = JSON.parse(localStorage.getItem(SIZE_KEY) || "null");
      return s && s.w > 0 && s.h > 0 ? s : null;
    } catch (e) { return null; }
  }
  // the side of the chat that faces the middle of the screen
  function innerSide() {
    if (FRAMED && hostView && hostView.anchor) return hostView.anchor === "left" ? "right" : "left";
    return panel.classList.contains("left") ? "right" : "left";
  }
  function tellFrameSize(c) {
    if (!FRAMED || !state.open) return;
    try { window.parent.postMessage({ scb: "size", w: c ? c.w : null, h: c ? c.h : null }, "*"); } catch (e) {}
  }
  function framedAnchor() { return FRAMED && hostView && !narrow() ? hostView.anchor : ""; }
  function applySize() {
    if (!panel || resizing) return;  // while dragging, the drag owns the size
    var inner = innerSide(), anchor = framedAnchor();
    panel.style.left = anchor === "left" ? FRAME_GAP + "px" : "";
    panel.style.right = anchor === "left" ? "auto" : anchor === "right" ? FRAME_GAP + "px" : "";
    if (anchor === "right") panel.style.left = "auto";
    panel.classList.toggle("in-left", inner === "left");
    panel.classList.toggle("in-right", inner === "right");
    panel.classList.toggle("rz-on", !narrow());
    var s = narrow() ? null : savedSize();
    if (!s) { setPanelSize(null); tellFrameSize(null); return; }
    var c = clampSize(s.w, s.h);
    setPanelSize(c);
    tellFrameSize(c);
  }
  function setPanelSize(c) {
    panel.style.width = c ? c.w + "px" : "";
    panel.style.height = c ? c.h + "px" : "";
    // in the frame our own 100vw/100vh lag behind the frame for a moment: the limits are ours (clampSize)
    var free = c && FRAMED ? "none" : "";
    panel.style.maxWidth = free; panel.style.maxHeight = free;
  }
  function resetSize() {
    try { localStorage.removeItem(SIZE_KEY); } catch (e) {}
    applySize();
  }
  // No text gets selected while dragging (the selection is not cleared by script: in Chrome that left the
  // handle out of the next click's hit test).
  function noSelect(e) { if (resizing) e.preventDefault(); }
  document.addEventListener("selectstart", noSelect, true);
  var endDrag = null;  // ends the drag in progress (also when the button is let go outside the window)
  window.addEventListener("pointerup", function () { if (endDrag) endDrag(); }, true);
  window.addEventListener("blur", function () { if (endDrag) endDrag(); });
  function startResize(e, kind) {
    if (e.button) return;  // only the main button
    if (endDrag) endDrag();
    e.preventDefault();
    var handle = e.currentTarget, r = panel.getBoundingClientRect(), de = document.documentElement;
    // Screen coordinates: in the dashboard's frame the frame itself grows while we drag. The size is worked
    // out from where the drag started, never from the size a moment ago, and written once per drawn frame.
    var sx = e.screenX, sy = e.screenY, w0 = r.width, h0 = r.height, toRight = innerSide() === "right";
    var last = null, want = null, frame = 0;
    var oldSelect = de.style.userSelect, oldWebkit = de.style.webkitUserSelect, oldCursor = de.style.cursor;
    resizing = true;
    try { handle.setPointerCapture(e.pointerId); } catch (x) {}
    panel.classList.add("is-resizing");
    // the host page too: no selection behind the chat, and the resize cursor wherever the pointer goes
    de.style.userSelect = "none"; de.style.webkitUserSelect = "none";
    de.style.cursor = getComputedStyle(handle).cursor;
    function draw() {
      frame = 0;
      if (!want || (last && want.w === last.w && want.h === last.h)) return;
      last = want;
      setPanelSize(last);
      tellFrameSize(last);
    }
    function move(ev) {
      var w = w0, h = h0;
      if (kind !== "top") w = w0 + (toRight ? ev.screenX - sx : sx - ev.screenX);
      if (kind !== "side") h = h0 + (sy - ev.screenY);
      want = clampSize(w, h);
      if (!frame) frame = requestAnimationFrame(draw);
    }
    function up() {
      if (endDrag !== up) return;  // already ended
      endDrag = null;
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", up);
      handle.removeEventListener("pointercancel", up);
      handle.removeEventListener("lostpointercapture", up);
      if (frame) { cancelAnimationFrame(frame); frame = 0; }
      draw();  // the last position, if it was not drawn yet
      panel.classList.remove("is-resizing");
      de.style.userSelect = oldSelect; de.style.webkitUserSelect = oldWebkit; de.style.cursor = oldCursor;
      if (last) { try { localStorage.setItem(SIZE_KEY, JSON.stringify(last)); } catch (x) {} }
      resizing = false;
    }
    endDrag = up;
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", up);
    handle.addEventListener("pointercancel", up);
    handle.addEventListener("lostpointercapture", up);
  }
  function addResizeHandles() {
    ["top", "side", "corner"].forEach(function (kind) {
      var h = el("div", { "class": "rz rz-" + kind, "aria-hidden": "true", title: t("resize") });
      h.addEventListener("pointerdown", function (e) { startResize(e, kind); });
      if (kind === "corner") h.addEventListener("dblclick", resetSize);
      panel.appendChild(h);
    });
    applySize();
  }
  window.addEventListener("resize", function () { if (state.open) applySize(); });

  // Phone: when the keyboard opens, the browser shrinks the visible area but not the page. The chat is
  // fitted to the visible area, so its header stays on screen and the page does not jump.
  function fitToScreen() {
    if (!panel) return;
    var vv = window.visualViewport, phone = window.matchMedia && window.matchMedia("(max-width:480px)").matches;
    if (!vv || !phone || !state.open) {
      panel.style.top = ""; panel.style.bottom = ""; applySize(); return;
    }
    panel.style.height = vv.height + "px";
    panel.style.top = vv.offsetTop + "px";
    panel.style.bottom = "auto";
  }
  // In the dashboard's test frame: the dashboard closes the chat when the phone's Back is used, and is told
  // when this page goes away, so its frame never stays full screen over the page.
  if (FRAMED) {
    window.addEventListener("message", function (e) {
      if (e.source !== window.parent || !e.data) return;
      if (e.data.scb === "close" && state.open) toggle(false);
      if (e.data.scb === "view" && e.data.w > 0 && e.data.h > 0) {
        hostView = { w: e.data.w, h: e.data.h, anchor: e.data.anchor === "right" ? "right" : "left" };
        if (state.open) applySize();
      }
    });
    window.addEventListener("pagehide", function () {
      try { window.parent.postMessage({ scb: "toggle", open: false }, "*"); } catch (e) {}
    });
  }
  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", fitToScreen);
    window.visualViewport.addEventListener("scroll", fitToScreen);
  }

  function toggle(open) {
    hideTeaser();
    // once the visitor opened the chat, the greeting is not shown later (it popped up behind the button
    // right after the chat was closed, when the visitor opened it in the first seconds)
    if (open) { try { sessionStorage.setItem("scb-teased:" + SITE_KEY, "1"); } catch (e) {} }
    // In the dashboard's test frame: tell it to grow or shrink, so the frame never covers the page.
    if (FRAMED) { try { window.parent.postMessage({ scb: "toggle", open: !!open }, "*"); } catch (e) {} }
    state.open = open;
    if (open) {
      panel.classList.add("open");
      requestAnimationFrame(function () { requestAnimationFrame(function () { panel.classList.add("shown"); }); });
    } else {
      panel.classList.remove("shown");
      setTimeout(function () { if (!state.open) panel.classList.remove("open"); }, 220);
    }
    launcher.setAttribute("aria-expanded", String(open));
    launcher.classList.toggle("hide-m", open);  // on a phone the chat fills the screen and has its own X
    fitToScreen();
    if (open) { unread = 0; setBadge(0); launcher.setAttribute("aria-label", t("open") + ": " + state.cfg.title); }
    if (open && state.convId && !pollTimer) pollLive();
    watch();  // check more often while the chat is open
    if (open) setTimeout(function () { input.focus(); }, 50);
  }

  function resetChat() {
    stopPolling();
    if (state.convId && !state.closed)  // the old conversation moves to "closed chats" in the dashboard
      post("/api/v1/chat/close", { site_key: SITE_KEY, conversation_id: state.convId }).catch(function () {});
    state.closed = false; state.identified = false;  // a new conversation of an organisation bot: identify again
    state.convId = null; state.history = []; state.rated = false; state.live = null; state.liveAfter = ""; state.seen = []; save();
    lockInput(false);
    msgs.innerHTML = ""; updateHeader(); renderHistory();
  }

  function scroll() { msgs.scrollTop = msgs.scrollHeight; }

  // A message row: avatar + bubble (+ name and time when enabled).
  function bubble(role, html, opts) {
    opts = opts || {};
    if (role === "system") {
      var s = el("div", { "class": "sys", role: "status" }, html);
      msgs.appendChild(s); scroll(); return s;
    }
    var row = el("div", { "class": "row " + role });
    if (role === "bot") row.appendChild(el("span", null, avatarHtml(true)));
    if (role === "agent") row.appendChild(el("span", null, agentAvatar(true)));
    var b = el("div", { "class": "m", dir: "auto" });
    if (state.cfg.show_times && !opts.noMeta) {
      var name = role === "user" ? t("you") : role === "agent" ? (opts.name || t("agent")) : state.cfg.title;
      b.appendChild(el("div", { "class": "meta" }, "<b>" + esc(name) + "</b><span>" + hhmm(opts.ts) + "</span>"));
    }
    var body = el("div", { "class": "body" }, html);
    b.appendChild(body);
    row.appendChild(b);
    msgs.appendChild(row); scroll();
    b.body = body;
    return b;
  }
  function remember(entry) { entry.ts = entry.ts || Date.now(); state.history.push(entry); save(); return entry; }

  // ---------- organisation bots: an ID number before the chat opens ----------
  function gated() { return !!state.cfg.access && state.cfg.access !== "open" && !state.identified; }
  function identifyForm() {
    if (msgs.querySelector("form.idf")) return;
    var b = bubble("bot", esc(t("gateText")));
    var f = el("form", { "class": "hf idf", novalidate: "" }), stamp = Date.now();
    f.appendChild(el("label", { "for": "g-id-" + stamp }, esc(t("gateId"))));
    var idIn = el("input", { id: "g-id-" + stamp, name: "id_number", type: "text", inputmode: "numeric",
                             autocomplete: "off", maxlength: "12", dir: "ltr" });
    f.appendChild(idIn);
    var nameIn = null;
    if (state.cfg.access === "identify") {
      f.appendChild(el("label", { "for": "g-nm-" + stamp }, esc(t("gateName"))));
      nameIn = el("input", { id: "g-nm-" + stamp, name: "name", type: "text", autocomplete: "name", maxlength: "64" });
      f.appendChild(nameIn);
    }
    var err = el("div", { "class": "err", role: "alert" });
    var btns = el("div", { "class": "btns" }), go = el("button", { type: "submit" }, esc(t("gateGo")));
    btns.appendChild(go); f.appendChild(err); f.appendChild(btns);
    b.appendChild(f); scroll();
    input.disabled = true; sendBtn.disabled = true;
    setTimeout(function () { idIn.focus(); }, 50);
    f.addEventListener("submit", function (e) {
      e.preventDefault();
      var id = idIn.value.replace(/\D/g, "");
      if (id.length < 5) { err.textContent = t("gateBad"); idIn.focus(); return; }
      go.disabled = true; err.textContent = "";
      fetch(API + "/api/v1/access/identify", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ site_key: SITE_KEY, id_number: id, name: nameIn ? nameIn.value.trim() : "",
                               conversation_id: state.convId, page_url: location.href }) })
        .then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (j) {
            if (r.ok) return j;
            var code = (j && j.detail && j.detail.error) || "";
            throw new Error(r.status === 429 ? t("gateWait") : code === "not_allowed" ? t("gateNo") : code === "invalid_id" ? t("gateBad") : t("error"));
          });
        })
        .then(function (j) {
          state.identified = true; if (j.conversation_id) state.convId = j.conversation_id; save();
          (b.closest(".row") || b).remove();
          input.disabled = false; sendBtn.disabled = !input.value.trim();
          var pending = state.pending; state.pending = "";
          if (pending) send(pending);
          else { renderMenu(false); renderChips(); input.focus(); }
        })
        .catch(function (x) { err.textContent = x.message; go.disabled = false; idIn.select(); });
    });
  }

  function renderHistory() {
    if (!state.history.length) {
      remember({ role: "bot", text: state.cfg.welcome, welcome: true });
      bubble("bot", format(state.cfg.welcome));
      if (gated()) { identifyForm(); return; }
      renderMenu(false);
      renderChips();
      return;
    }
    state.history.forEach(function (h) {
      if (h.role === "rateAgent") { rateAgent({ name: h.name, avatar_url: h.avatar_url }, true); return; }
      var b = bubble(h.role, h.role === "user" || h.role === "system" ? esc(h.text) : format(h.text, h.sources), { ts: h.ts, name: h.name });
      if (h.role === "system") return;
      if (h.sources && h.sources.length) addSources(b, h.sources);
      if (h.buttons && h.buttons.length) addLinks(b, h.buttons);
      if (h.card) addCard(b, h.card);
      if (h.mid && !h.vote) addThumbs(b, h);
    });
    if (gated()) { identifyForm(); return; }
    if (!state.history.some(function (h) { return h.role === "user"; })) renderMenu(false);
  }

  // ---------- topic menu ----------
  function renderMenu(again) {
    var items = state.cfg.menu || [];
    if (!items.length) return;
    if (again || state.cfg.menu_prompt) bubble("bot", format(state.cfg.menu_prompt || t("menu")), { noMeta: !again });
    var box = el("div", { "class": "menu" + (state.lang === "he" ? "" : " ltr"), role: "group", "aria-label": t("menu") });
    items.forEach(function (it, i) {
      var b = el("button", { type: "button" }, esc(it.label));
      b.style.animationDelay = (120 + i * 50) + "ms";
      b.addEventListener("click", function () { box.remove(); chooseMenu(it); });
      box.appendChild(b);
    });
    msgs.appendChild(box); scroll();
  }

  function chooseMenu(it) {
    if (it.action === "ask") { send(it.question || it.label); return; }
    if (state.busy) return;
    state.busy = true;
    bubble("user", esc(it.label)); remember({ role: "user", text: it.label });
    post("/api/v1/menu", { site_key: SITE_KEY, item_id: it.id, conversation_id: state.convId, page_url: location.href })
      .then(function (r) {
        state.convId = r.conversation_id; save();
        (r.messages || []).forEach(handleEvent);
        if (r.live_offer) handleEvent(r.live_offer);
        if (r.handoff_choice) handleEvent(r.handoff_choice);
        if (r.handoff_form) handleEvent(r.handoff_form);
      })
      .catch(function () { bubble("bot", esc(t("error"))); })
      .then(function () { state.busy = false; });
  }

  function renderChips() {
    chips.innerHTML = "";
    if ((state.cfg.menu || []).length) return;  // the menu replaces the suggestion chips
    (state.cfg.suggestions || []).forEach(function (s) {
      var c = el("button", { "class": "chip", type: "button" }, esc(s));
      c.addEventListener("click", function () { send(s); });
      chips.appendChild(c);
    });
  }

  // ---------- message parts ----------
  function addSources(b, sources) {
    var seen = {}, html = "", count = 0;
    sources.forEach(function (s) {
      var key = (s.url || "").split("#")[0];
      if (seen[key] || count >= 3) return; seen[key] = 1; count++;
      html += /^https?:/i.test(s.url)
        ? '<a href="' + esc(safeUrl(s.url)) + '" target="_blank" rel="noopener">' + esc(s.title) + "</a>"
        : "<span>" + esc(s.title) + "</span>";  // knowledge-base document: not a public page
    });
    b.appendChild(el("div", { "class": "src" }, "<div>" + esc(t("sources")) + "</div>" + html));
  }

  function addLinks(b, buttons) {
    var box = el("div", { "class": "links" });
    buttons.forEach(function (x) {
      box.appendChild(el("a", { href: safeUrl(x.url), target: "_blank", rel: "noopener" }, esc(x.label || t("more"))));
    });
    b.appendChild(box);
  }

  function addCard(b, c) {
    var h = "<b>" + esc(c.name) + "</b>";
    if (c.role) h += "<div>" + esc(c.role) + " · " + esc(c.department) + "</div>";
    if (c.phone) h += '<div>☎ <a href="' + esc(safeUrl(c.links.call || "")) + '">' + esc(c.phone) + "</a></div>";
    if (c.email) h += '<div>✉ <a href="' + esc(safeUrl(c.links.mail || "")) + '">' + esc(c.email) + "</a></div>";
    if (c.hours) h += "<div>" + esc(t("hours")) + ": " + esc(c.hours) + "</div>";
    if (c.address) h += "<div>" + esc(c.address) + "</div>";
    var links = "";
    if (c.links && c.links.waze) links += '<a href="' + esc(safeUrl(c.links.waze)) + '" target="_blank" rel="noopener">' + esc(t("waze")) + "</a>";
    if (c.links && c.links.transit) links += '<a href="' + esc(safeUrl(c.links.transit)) + '" target="_blank" rel="noopener">' + esc(t("transit")) + "</a>";
    if (links) h += '<div class="links">' + links + "</div>";
    b.appendChild(el("div", { "class": "card" }, h));
  }

  // Buttons with what the visitor may have meant: a click asks it.
  function addSuggestions(b, list) {
    var box = el("div", { "class": "links" });
    list.slice(0, 4).forEach(function (q) {
      var btn = el("button", { "class": "act", type: "button" }, esc(q));
      btn.addEventListener("click", function () { if (!state.busy) send(q); });
      box.appendChild(btn);
    });
    b.appendChild(box);
  }
  // "Maybe this interests you": questions the bot knows it can answer, next to the answer.
  function addRelated(b, list) {
    var box = el("div", { "class": "related" }, "<div class=\"rel-h\">" + esc(t("related")) + "</div>");
    list.slice(0, 3).forEach(function (q) {
      var btn = el("button", { type: "button" }, esc(q));
      btn.addEventListener("click", function () { if (!state.busy) send(q); });
      box.appendChild(btn);
    });
    b.appendChild(box);
  }
  function addHumanButton(b) {
    if (!state.cfg.handoff_enabled) return;
    var btn = el("button", { "class": "act", type: "button" }, esc(t("human")));
    btn.addEventListener("click", function () {
      btn.disabled = true;
      post("/api/v1/handoff/request", { site_key: SITE_KEY, conversation_id: state.convId })
        .then(function (r) { (r.events || []).forEach(handleEvent); })
        .catch(function () { bubble("bot", esc(t("error"))); });
    });
    b.appendChild(btn);
  }

  // 👍 / 👎 under an answer; after 👎 an optional "what was missing?" field.
  function addThumbs(b, h) {
    var row = el("div", { "class": "fb" });
    function vote(helpful) {
      h.vote = helpful ? "up" : "down"; save();
      post("/api/v1/feedback/message", { site_key: SITE_KEY, conversation_id: state.convId, message_id: h.mid, helpful: helpful })
        .catch(function () {});
      if (helpful) { row.innerHTML = esc(t("fbthanks")); return; }
      row.innerHTML = "";
      var f = el("form", { "class": "why" });
      var inp = el("input", { type: "text", maxlength: "300", "aria-label": t("why"), placeholder: t("why") });
      f.appendChild(inp);
      f.appendChild(el("button", { type: "submit" }, esc(t("fbsend"))));
      f.addEventListener("submit", function (e) {
        e.preventDefault();
        var reason = inp.value.trim();
        if (reason) post("/api/v1/feedback/message", { site_key: SITE_KEY, conversation_id: state.convId,
          message_id: h.mid, helpful: false, reason: reason }).catch(function () {});
        row.innerHTML = esc(t("fbthanks"));
      });
      row.appendChild(f); inp.focus();
    }
    [[true, "👍", "up"], [false, "👎", "down"]].forEach(function (o) {
      var btn = el("button", { type: "button", "aria-label": t(o[2]), title: t(o[2]) }, o[1]);
      btn.addEventListener("click", function () { vote(o[0]); });
      row.appendChild(btn);
    });
    b.appendChild(row);
  }

  // Five stars that fill from the first (next to the text) up to the one pointed at or chosen.
  function starRow(label, onPick) {
    var group = el("span", { "class": "stars", role: "radiogroup", "aria-label": label }), stars = [], picked = 0;
    function fill(upTo) { stars.forEach(function (b, i) { b.classList.toggle("on", i < upTo); }); }
    for (var i = 1; i <= 5; i++) {
      (function (n) {
        var s = el("button", { type: "button", role: "radio", "aria-checked": "false", "aria-label": n + "/5" }, "★");
        s.addEventListener("mouseenter", function () { if (!picked) fill(n); });
        s.addEventListener("focus", function () { if (!picked) fill(n); });
        s.addEventListener("click", function () {
          if (picked) return;
          picked = n; fill(n);
          stars.forEach(function (b, i) { b.disabled = true; b.setAttribute("aria-checked", String(i === n - 1)); });
          onPick(n);
        });
        stars.push(s); group.appendChild(s);
      })(i);
    }
    group.addEventListener("mouseleave", function () { if (!picked) fill(0); });
    group.addEventListener("focusout", function (e) { if (!picked && !group.contains(e.relatedTarget)) fill(0); });
    return group;
  }

  // Stars for the BOT ("did I help?"): the conversation's rating. A person's work is rated apart (rateAgent).
  function addRating() {
    if (state.rated || msgs.querySelector(".rate.bot-rate")) return;
    var row = el("div", { "class": "rate bot-rate" }, esc(t("helpful")) + " ");
    row.appendChild(starRow(t("helpful"), function (n) {
      state.rated = true; save();
      post("/api/v1/feedback", { site_key: SITE_KEY, conversation_id: state.convId, rating: n }).catch(function () {});
      setTimeout(function () { row.innerHTML = esc(t("thanks")); }, 450);  // the chosen stars stay a moment
    }));
    msgs.appendChild(row); scroll();
  }

  // Stars for the PERSON who handled the chat, right when they end it or hand it back to the bot.
  function rateAgent(a, fromHistory) {
    if (!a || !a.name) return;
    state.agentRated = state.agentRated || {};
    var key = (state.convId || "") + ":" + a.name;
    if (state.agentRated[key]) return;
    if (!fromHistory) {
      if (state.history.some(function (h) { return h.role === "rateAgent" && h.key === key; })) return;
      remember({ role: "rateAgent", key: key, name: a.name, avatar_url: a.avatar_url || null });
    }
    var card = el("div", { "class": "rate agent-rate" });
    var keep = state.agent; state.agent = a;
    card.appendChild(el("span", null, agentAvatar(true)));
    state.agent = keep;
    var txt = el("span", { "class": "rate-q" }, esc(t("rateAgent").replace("{name}", a.name)));
    card.appendChild(txt);
    card.appendChild(starRow(t("rateAgent").replace("{name}", a.name), function (n) {
      state.agentRated[key] = n; save();
      post("/api/v1/feedback/agent", { site_key: SITE_KEY, conversation_id: state.convId, agent: a.name, rating: n }).catch(function () {});
      setTimeout(function () { card.innerHTML = esc(t("rateAgentThanks").replace("{name}", a.name)); }, 450);
    }));
    msgs.appendChild(card); scroll();
  }

  function handoffForm(ev) {
    var b = bubble("bot", format(ev.text));
    var f = el("form", { "class": "hf", novalidate: "" });
    (ev.fields || []).forEach(function (fd) {
      var id = "f-" + fd.name + "-" + Date.now();
      f.appendChild(el("label", { "for": id }, esc(fd.label)));
      var type = fd.name === "email" ? "email" : fd.name === "phone" ? "tel" : "text";
      f.appendChild(el("input", { id: id, name: fd.name, type: type,
        autocomplete: { name: "name", phone: "tel", email: "email" }[fd.name] || "off" }));
    });
    var nid = "f-note-" + Date.now();
    f.appendChild(el("label", { "for": nid }, esc(t("note"))));
    f.appendChild(el("textarea", { id: nid, name: "note", rows: "2" }));
    var err = el("div", { "class": "err", role: "alert" });
    var btns = el("div", { "class": "btns" });
    btns.appendChild(el("button", { type: "submit" }, esc(t("submit"))));
    var cancel = el("button", { type: "button" }, esc(t("cancel")));
    btns.appendChild(cancel);
    f.appendChild(err); f.appendChild(btns);
    b.appendChild(f); scroll();

    cancel.addEventListener("click", function () {
      post("/api/v1/handoff/cancel", { site_key: SITE_KEY, conversation_id: state.convId }).catch(function () {});
      f.remove();
    });
    f.addEventListener("submit", function (e) {
      e.preventDefault();
      var data = {};
      Array.prototype.forEach.call(f.elements, function (x) { if (x.name) data[x.name] = x.value.trim(); });
      if (!data.name || (ev.one_of && ev.one_of.length && !ev.one_of.some(function (k) { return data[k]; }))) {
        err.textContent = t("required"); return;
      }
      Array.prototype.forEach.call(f.querySelectorAll("button"), function (x) { x.disabled = true; });
      post("/api/v1/handoff/submit", { site_key: SITE_KEY, conversation_id: state.convId, contact: data })
        .then(function (r) {
          f.remove();
          var nb = bubble("bot", format(r.text));
          if (r.contact_card) addCard(nb, r.contact_card);
          remember({ role: "bot", text: r.text, card: r.contact_card });
          addRating();
        })
        .catch(function (e2) {
          Array.prototype.forEach.call(f.querySelectorAll("button"), function (x) { x.disabled = false; });
          err.textContent = (e2 && e2.message) || t("error");
        });
    });
    return b;
  }

  // ---------- live chat with an agent ----------
  var pollTimer = null;

  // An agent is online: ONE bubble with a real choice, and nothing more until the visitor picks.
  function handoffChoice(ev) {
    var b = bubble("bot", format(ev.text));
    var row = el("div", { "class": "choice" });
    var live = el("button", { "class": "act solid", type: "button" }, esc(ev.live_label || t("liveNow")));
    var form = el("button", { "class": "act", type: "button" }, esc(ev.form_label || t("leaveDetails")));
    function done() { live.disabled = true; form.disabled = true; }
    live.addEventListener("click", function () {
      done();
      post("/api/v1/live/request", { site_key: SITE_KEY, conversation_id: state.convId })
        .then(function (r) {
          state.live = "waiting"; state.liveSince = Date.now(); save();
          showLive(r.message); updateHeader(); startPolling();
        })
        .catch(function () { bubble("bot", esc(t("noAgent"))); requestForm(); });  // nobody took it after all
    });
    form.addEventListener("click", function () { done(); requestForm(); });
    row.appendChild(live); row.appendChild(form);
    b.appendChild(row); scroll();
    remember({ role: "bot", text: ev.text });
  }
  function requestForm() {
    post("/api/v1/handoff/form", { site_key: SITE_KEY, conversation_id: state.convId })
      .then(function (r) { (r.events || []).forEach(handleEvent); })
      .catch(function () { bubble("bot", esc(t("error"))); });
  }

  function liveOffer(ev) {
    var b = bubble("bot", format(ev.text));
    var btn = el("button", { "class": "act solid", type: "button" }, esc(t("liveNow")));
    btn.addEventListener("click", function () {
      btn.disabled = true;
      post("/api/v1/live/request", { site_key: SITE_KEY, conversation_id: state.convId })
        .then(function (r) {
          Array.prototype.forEach.call(msgs.querySelectorAll("form.hf"), function (f) { f.remove(); });
          state.live = "waiting"; state.liveSince = Date.now(); save();
          showLive(r.message); updateHeader(); startPolling();
        })
        .catch(function () { btn.remove(); bubble("bot", esc(t("noAgent"))); });
    });
    b.appendChild(btn);
    remember({ role: "bot", text: ev.text });
  }

  function showLive(m) {
    if (!m) return;
    state.seen = state.seen || [];
    if (state.seen.indexOf(m.id) >= 0) return;  // already shown
    state.seen.push(m.id); if (state.seen.length > 200) state.seen.shift();
    if (m.role === "agent") markUnread();
    if (m.created_at && m.created_at > state.liveAfter) state.liveAfter = m.created_at;
    var ts = m.created_at ? Date.parse(m.created_at) : Date.now();
    if (m.role !== "system") chime();
    if (m.role === "agent") {
      bubble("agent", format(m.text), { name: state.agentName, ts: ts });
      remember({ role: "agent", text: m.text, name: state.agentName, ts: ts });
    } else if (m.role === "assistant") {
      bubble("bot", format(m.text), { ts: ts });
      remember({ role: "bot", text: m.text, ts: ts });
    } else {
      bubble("system", esc(m.text));
      remember({ role: "system", text: m.text, ts: ts });
      // the person handed the chat back or closed it: their own stars, apart from the bot's
      if ((m.kind === "live_end" || m.kind === "closed") && state.lastAgent) {
        rateAgent(state.lastAgent);  // right under the message, before the "new chat" button
      }
      if (m.kind === "closed" && !state.closed) markClosed();  // locked at once, with the rating card above
    }
  }

  function startPolling() {
    stopPolling();
    pollTimer = setInterval(pollLive, LIVE_POLL_MS);
    pollLive();
  }
  function stopPolling() { if (pollTimer) clearInterval(pollTimer); pollTimer = null; }

  // An agent can also join a conversation from the dashboard on their own initiative, so while a
  // conversation exists the widget checks now and then (fast polling starts once a person joins).
  var watchTimer = null, unread = 0;
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden && state.convId && !pollTimer) pollLive();
  });
  function watch() {
    clearTimeout(watchTimer);
    watchTimer = setTimeout(function () {
      if (state.convId && !state.closed && !pollTimer && !document.hidden) pollLive();
      watch();
    }, state.open ? 5000 : 15000);
  }
  function markUnread() {
    if (state.open) return;
    unread++;
    launcher.setAttribute("aria-label", t("open") + " (" + unread + ")");
    setBadge(unread);
  }

  var polling = false;  // one request at a time, so a message is never fetched (and shown) twice
  function pollLive() {
    if (!state.convId) return stopPolling();
    if (polling) return;
    polling = true;
    fetch(API + "/api/v1/live/poll?site_key=" + encodeURIComponent(SITE_KEY) + "&conversation_id=" +
      encodeURIComponent(state.convId) + "&after=" + encodeURIComponent(state.liveAfter || ""))
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (r) {
        if (!r) return;
        state.agentName = r.agent || state.agentName;
        state.agent = r.state === "live" ? (r.agent_profile || state.agent) : null;
        if (r.agent_profile) state.lastAgent = r.agent_profile;  // whom to rate when they end the chat
        (r.messages || []).forEach(showLive);
        if (r.closed && !state.closed) { markClosed(); return; }
        var was = state.live;
        state.live = r.state === "waiting" || r.state === "live" ? r.state : null;
        save(); updateHeader();
        if (!state.live) {
          // The agent handed the chat back to the bot: they may still close it in a moment. Polling stays quick for a
          // while, so "closed" (and the rating card) shows within seconds, not at the next slow check.
          if (r.state === "ended" && !r.closed) {
            state.endedAt = state.endedAt || Date.now();
            if (Date.now() - state.endedAt < AFTER_AGENT_MS) { if (!pollTimer) startPolling(); return; }
          }
          stopPolling(); return;
        }
        state.endedAt = 0;
        if (!pollTimer) startPolling();  // an agent joined on their own initiative
        if (state.live === "waiting" && was === "waiting" && Date.now() - state.liveSince > LIVE_WAIT_LIMIT_MS) {
          state.liveSince = Date.now() + 10 * LIVE_WAIT_LIMIT_MS; save();  // offer the form only once
          var b = bubble("bot", esc(t("noAgent")));
          var btn = el("button", { "class": "act", type: "button" }, esc(t("leaveDetails")));
          btn.addEventListener("click", function () {
            btn.disabled = true;
            post("/api/v1/live/end", { site_key: SITE_KEY, conversation_id: state.convId })
              .then(function () { return post("/api/v1/handoff/form", { site_key: SITE_KEY, conversation_id: state.convId }); })
              .then(function (x) { stopPolling(); state.live = null; save(); updateHeader();
                (x.events || []).forEach(handleEvent); })
              .catch(function () { bubble("bot", esc(t("error"))); });
          });
          b.appendChild(btn);
        }
      })
      .catch(function () { /* network hiccup: next poll */ })
      .then(function () { polling = false; });
  }

  function endLive() {  // "end chat": closes the conversation, with or without an agent in it
    if (!window.confirm(t("liveEndAsk"))) return;
    post("/api/v1/chat/close", { site_key: SITE_KEY, conversation_id: state.convId })
      .then(function () { pollLive(); })
      .catch(function () {});
  }

  // A closed conversation takes no more messages: only "start a new chat" continues.
  function lockInput(locked) {
    input.disabled = locked; sendBtn.disabled = locked || !input.value.trim();
    input.placeholder = locked ? t("closedInput") : t("placeholder");
    chips.innerHTML = locked ? "" : chips.innerHTML;
  }
  function markClosed() {
    stopPolling();
    state.closed = true; state.live = null; save(); updateHeader();
    lockInput(true);
    var row = el("div", { "class": "menu" });
    var btn = el("button", { "class": "act", type: "button" }, esc(t("closedNew")));
    btn.addEventListener("click", function () { resetChat(); input.focus(); });
    row.appendChild(btn); msgs.appendChild(row);
    if (!state.rated && state.history.some(function (h) { return h.role === "bot" && h.sources && h.sources.length; })) addRating();
    scroll();
    // the button must be in view, not just below the last message
    setTimeout(function () { try { row.scrollIntoView({ block: "end", behavior: "smooth" }); } catch (e) { scroll(); } }, 60);
  }

  // ---------- sound: a soft two-note chime, made in the browser (no file to download) ----------
  var audioCtx = null;
  function unlockAudio() {  // browsers allow sound only after the visitor clicked or typed
    try {
      var AC = window.AudioContext || window.webkitAudioContext;
      if (!audioCtx && AC) audioCtx = new AC();
      if (audioCtx && audioCtx.state === "suspended") audioCtx.resume();
    } catch (e) { /* no sound */ }
  }
  function chime() {
    if (!audioCtx || (state.cfg && state.cfg.sound === false)) return;
    try {
      var t0 = audioCtx.currentTime;
      [[880, 0], [1318.5, 0.1]].forEach(function (n) {
        var o = audioCtx.createOscillator(), g = audioCtx.createGain();
        o.type = "sine"; o.frequency.value = n[0];
        g.gain.setValueAtTime(0.0001, t0 + n[1]);
        g.gain.exponentialRampToValueAtTime(0.045, t0 + n[1] + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, t0 + n[1] + 0.4);
        o.connect(g); g.connect(audioCtx.destination);
        o.start(t0 + n[1]); o.stop(t0 + n[1] + 0.45);
      });
    } catch (e) { /* no sound */ }
  }

  // ---------- network ----------
  function post(path, body) {
    return fetch(API + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok) {
            var d = j && j.detail;
            throw new Error(typeof d === "string" ? d : (d && d.missing ? t("required") : t("error")));
          }
          return j;
        });
      });
  }

  var current = null; // the bot bubble being streamed

  function handleEvent(ev) {
    switch (ev.type) {
      case "meta":
        state.convId = ev.conversation_id; save(); updateHeader(); break;
      case "token":
        if (!current) current = { b: bubble("bot", ""), text: "" };
        current.text += ev.text;
        current.b.body.innerHTML = format(current.text);
        scroll(); break;
      case "final":
        var b = current ? current.b : bubble("bot", "");
        // never an empty bubble with only "Sources:" (the server checks this too)
        var shown = format(ev.text || "", ev.sources);
        if (!String(ev.text || "").replace(/\[[\d,\s\-]+\]|[\s*_#>:\-]+/g, "")) {
          ev.text = t("noAnswer"); ev.sources = []; shown = esc(ev.text);
        }
        b.body.innerHTML = shown;
        if (ev.sources && ev.sources.length) addSources(b, ev.sources);
        if (ev.buttons && ev.buttons.length) addLinks(b, ev.buttons);
        if (ev.suggest && ev.suggest.length) addSuggestions(b, ev.suggest);
        if (ev.related && ev.related.length) addRelated(b, ev.related);
        if (ev.handoff_offer) addHumanButton(b);
        var entry = remember({ role: "bot", text: ev.text, sources: ev.sources, buttons: ev.buttons,
                               mid: ev.kind === "answer" ? ev.message_id : null });
        if (entry.mid) addThumbs(b, entry);
        if (ev.show_menu) renderMenu(false);
        current = null;
        chime();
        if (ev.kind === "answer" && state.history.filter(function (h) { return h.role === "bot" && h.sources && h.sources.length; }).length >= 2) addRating();
        if (ev.closed) markClosed();  // "סיים את השיחה" in words: the same as the "end chat" button
        scroll(); break;
      case "reset":  // "שיחה חדשה" in words: the server closed this chat; a clean window (and the ID again if needed)
        state.closed = true; resetChat(); setTimeout(function () { if (!input.disabled) input.focus(); }, 50); break;
      case "message":
        bubble("bot", format(ev.text));
        remember({ role: "bot", text: ev.text }); break;
      case "live_offer":
        liveOffer(ev); break;
      case "handoff_choice":
        handoffChoice(ev); break;
      case "handoff_form":
        handoffForm(ev); break;
      case "identify_required":  // an organisation bot that needs the ID first (e.g. the conversation ended)
        state.identified = false; save();
        var lastUser = state.history.filter(function (h) { return h.role === "user"; }).pop();
        state.pending = lastUser ? lastUser.text : "";
        if (lastUser) { state.history.splice(state.history.lastIndexOf(lastUser), 1); save(); }
        Array.prototype.forEach.call(msgs.querySelectorAll(".row.user"), function (r, i, all) { if (i === all.length - 1) r.remove(); });
        identifyForm(); break;
      case "live_ack":  // a person handles this conversation: their reply arrives by polling
        if (!state.live) { state.live = "live"; save(); updateHeader(); }
        startPolling(); break;
    }
  }

  function send(text) {
    text = (text || "").trim();
    if (!text || state.busy) return;
    unlockAudio();
    if (state.closed) return;  // the chat ended: "start a new chat" first
    if (gated()) { state.pending = text; input.value = ""; identifyForm(); return; }
    state.busy = true; sendBtn.disabled = true; input.value = ""; chips.innerHTML = "";
    Array.prototype.forEach.call(msgs.querySelectorAll(".menu"), function (m) { m.remove(); });
    bubble("user", esc(text));
    remember({ role: "user", text: text });
    updateHeader();
    var typing = state.live === "live" ? null : bubble("bot", '<span class="typing" aria-label="' + esc(t("typing")) + '"><span></span><span></span><span></span></span>', { noMeta: true });
    // A local model can take a while (first question after start, or during a scan): say so.
    var slow = typing && setTimeout(function () {
      if (typing && typing.parentNode) typing.insertAdjacentHTML("beforeend", '<div class="slow">' + esc(t("slow")) + "</div>");
    }, 12000);
    function dropTyping() { clearTimeout(slow); if (typing && typing.parentNode) (typing.closest(".row") || typing).remove(); }
    current = null;
    var got = false, rid = newRequestId();

    function onEvent(ev) {
      if (ev.type !== "meta") dropTyping();
      if (ev.type !== "meta" && ev.type !== "token" && ev.type !== "done") got = true;
      handleEvent(ev);
    }
    // The answer over one connection (Server-Sent Events). Lines starting with ":" are the server's
    // "still thinking" pings: they only keep the connection open on the way (a phone, a tunnel).
    function stream() {
      return fetch(API + "/api/v1/chat/stream", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ site_key: SITE_KEY, message: text, conversation_id: state.convId, page_url: location.href,
                               tz: visitorTz(), request_id: rid })
      }).then(function (resp) {
        if (!resp.ok || !resp.body) throw new Error("HTTP " + resp.status);
        var reader = resp.body.getReader(), dec = new TextDecoder(), buf = "";
        function pump() {
          return reader.read().then(function (r) {
            if (r.done) return;
            buf += dec.decode(r.value, { stream: true });
            var parts = buf.split("\n\n"); buf = parts.pop();
            parts.forEach(function (p) {
              var line = p.split("\n").filter(function (l) { return l.indexOf("data:") === 0; })[0];
              if (!line) return;
              var ev; try { ev = JSON.parse(line.slice(5)); } catch (e) { return; }
              onEvent(ev);
            });
            return pump();
          });
        }
        return pump().then(function () { if (!got) throw new Error("no reply"); });
      });
    }
    // The connection was cut (common on phones and through tunnels): the server still writes and saves the
    // answer. Ask for it every 2 seconds, up to a minute; a message that never reached the server is sent
    // once more (same id, so it is never answered twice). Only then "something went wrong".
    function recover() {
      var until = Date.now() + 60000, resent = false;
      return new Promise(function (resolve, reject) {
        function later() { if (Date.now() > until) reject(new Error("timeout")); else setTimeout(ask, 2000); }
        function ask() {
          fetch(API + "/api/v1/chat/result?site_key=" + encodeURIComponent(SITE_KEY) + "&request_id=" + rid)
            .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
            .then(function (j) {
              if (j.status === "done") {
                (j.events || []).forEach(function (ev) { if (ev.type !== "done") onEvent(ev); });
                if (got) resolve(); else reject(new Error("no reply"));
              } else if (j.status === "unknown" && !resent) {
                resent = true;
                stream().then(resolve, later);
              } else later();
            })
            .catch(later);
        }
        ask();
      });
    }

    stream().catch(function () {
      if (got) return;  // the answer was already shown
      return recover();
    }).catch(function () {
      bubble("bot", esc(t("error")));
    }).then(function () {
      dropTyping();
      state.busy = false; sendBtn.disabled = !input.value.trim(); input.focus();
      if (state.live) pollLive();
    });
  }

  function newRequestId() {
    try { if (window.crypto && crypto.randomUUID) return crypto.randomUUID().replace(/-/g, ""); } catch (e) {}
    return Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
  }

  // ---------- boot ----------
  function boot() {
    load();
    var lang = LANG_ATTR || (document.documentElement.lang || "").slice(0, 2);
    fetch(API + "/api/v1/widget-config?key=" + encodeURIComponent(SITE_KEY) + (lang ? "&lang=" + lang : ""))
      .then(function (r) { if (!r.ok) throw new Error("config " + r.status); return r.json(); })
      .then(function (cfg) { state.cfg = cfg; state.lang = cfg.language === "en" ? "en" : "he"; build(); })
      .catch(function (e) { if (window.console) console.warn("[smart-chatbot] disabled:", e.message); });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot); else boot();
})();
