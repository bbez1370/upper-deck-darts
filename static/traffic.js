/* First-party league traffic. Only anonymous random IDs and page categories. */
(function () {
  'use strict';
  const KEY = 'upper-deck-traffic-v1';
  const OPT = 'upper-deck-traffic-opt-out';
  const IDLE = 30 * 60 * 1000;
  const ROTATE = 30 * 24 * 60 * 60 * 1000;
  const pages = Object.freeze({
    home: 'Home', standings: 'Standings', players: 'Player Stats',
    playerprofile: 'Player Profiles', teamprofile: 'Team Profiles',
    schedule: 'Schedule & Results', analytics: 'Analytics Center',
    community: 'Community', leagueinfo: 'League Info'
  });
  const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  function pageFor(path, active) {
    if (/^\/profiles(?:\.html)?\/?$/.test(path)) return 'Player Profiles';
    if (/^\/register(?:\.html)?\/?$/.test(path)) return 'Registration';
    return Object.prototype.hasOwnProperty.call(pages, active) ? pages[active] :
      path === '/league-info' ? 'League Info' : 'Home';
  }
  function nextIdentity(previous, now, uuid) {
    const valid = previous && uuidPattern.test(previous.visitor_id) &&
      uuidPattern.test(previous.visit_id) && Number.isFinite(previous.created) &&
      Number.isFinite(previous.last) && previous.created <= previous.last && previous.last <= now;
    if (!valid || now - previous.created >= ROTATE) {
      return { visitor_id: uuid(), visit_id: uuid(), created: now, last: now };
    }
    return { ...previous, visit_id: now - previous.last >= IDLE ? uuid() : previous.visit_id, last: now };
  }
  function privacyDisabled(nav, optedOut) {
    return !!optedOut || nav.globalPrivacyControl === true || nav.doNotTrack === '1' ||
      nav.doNotTrack === 'yes' || nav.webdriver === true ||
      /bot|crawler|spider|headless|preview/i.test(nav.userAgent || '');
  }
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { pageFor, nextIdentity, privacyDisabled, IDLE, ROTATE };
  }
  if (typeof window === 'undefined') return;
  const endpoint = 'https://nnlfzmdranazqujklkrm.supabase.co/rest/v1/';
  const headers = { apikey: 'sb_publishable_U3i_JSjunfsbtXEx8Wsuzw_LTQ9PPhb' };
  const count = document.getElementById('trafficVisits');
  const toggle = document.getElementById('trafficOptOut');
  let lastPage = null, memory = null, optedOut = false, countRequest = 0;
  const storage = {
    get(key) { try { return localStorage.getItem(key); } catch { return null; } },
    set(key, value) { try { localStorage.setItem(key, value); } catch { /* private browsing */ } },
    remove(key) { try { localStorage.removeItem(key); } catch {} }
  };
  const disabled = () => privacyDisabled(navigator, optedOut || storage.get(OPT) === '1');
  async function refreshCount() {
    if (!count) return;
    const request = ++countRequest;
    try {
      const response = await fetch(endpoint + 'league_traffic_totals?select=visits&singleton=eq.true', {
        headers, cache: 'no-store', credentials: 'omit', referrerPolicy: 'no-referrer'
      });
      if (!response.ok) throw Error('counter unavailable');
      const rows = await response.json();
      const total = Number(rows[0]?.visits);
      if (!Number.isSafeInteger(total) || total < 0 || !rows.length) throw Error('invalid counter');
      if (request === countRequest) count.textContent = total.toLocaleString('en-US');
    } catch {
      if (request === countRequest) count.textContent = 'Unavailable';
    }
  }
  async function recordView() {
    if (document.visibilityState === 'hidden' || disabled() || !window.crypto?.randomUUID) return;
    const page = pageFor(location.pathname, document.querySelector('section.active')?.id);
    if (lastPage === page) return;
    lastPage = page;
    let prior = memory;
    try { prior = JSON.parse(storage.get(KEY)) || prior; } catch {}
    memory = nextIdentity(prior, Date.now(), () => crypto.randomUUID());
    storage.set(KEY, JSON.stringify(memory));
    try {
      const response = await fetch(endpoint + 'league_traffic_page_views', {
        method: 'POST', headers: { ...headers, 'Content-Type': 'application/json', Prefer: 'return=minimal' },
        credentials: 'omit', keepalive: true, referrerPolicy: 'no-referrer',
        body: JSON.stringify({ event_id: crypto.randomUUID(), visitor_id: memory.visitor_id,
          visit_id: memory.visit_id, page })
      });
      if (!response.ok) throw Error('tracking unavailable');
      await refreshCount();
    } catch { /* Traffic must never block league content. No retry inflation. */ }
  }
  function renderToggle() {
    if (!toggle) return;
    const signal = privacyDisabled(navigator, false);
    toggle.disabled = signal;
    toggle.textContent = signal ? 'Tracking disabled by browser' :
      disabled() ? 'Enable anonymous traffic tracking' : 'Opt out of anonymous traffic tracking';
    toggle.setAttribute('aria-pressed', String(disabled()));
  }
  toggle?.addEventListener('click', () => {
    optedOut = !disabled();
    if (optedOut) {
      storage.set(OPT, '1'); storage.remove(KEY); memory = null;
    } else {
      storage.remove(OPT); lastPage = null; recordView();
    }
    renderToggle();
  });
  window.addEventListener('storage', event => {
    if (event.key === OPT) {
      optedOut = storage.get(OPT) === '1';
      if (optedOut) memory = null;
      renderToggle();
    }
  });
  // Track real visible section transitions, not background/API polls or re-renders.
  const sections = document.querySelectorAll('main.shell > section');
  const observer = new MutationObserver(recordView);
  sections.forEach(section => observer.observe(section, { attributes: true, attributeFilter: ['class'] }));
  document.addEventListener('visibilitychange', recordView);
  renderToggle();
  refreshCount();
  recordView();
})();
