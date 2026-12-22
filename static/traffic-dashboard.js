(function () {
  'use strict';
  const format = value => Number(value || 0).toLocaleString('en-US');
  const days = ['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'];
  let activeClient = null, generation = 0;
  const panel = () => document.getElementById('trafficPanel');
  const body = () => document.getElementById('trafficBody');
  const el = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  };
  function table(title, headers, rows) {
    const box = el('div', null, 'tablebox');
    box.append(el('h3', title));
    const t = el('table'), head = el('thead'), tr = el('tr');
    headers.forEach(h => tr.append(el('th', h)));
    head.append(tr); t.append(head);
    const data = el('tbody');
    rows.forEach(row => {
      const line = el('tr');
      row.forEach(value => line.append(el('td', value)));
      data.append(line);
    });
    t.append(data); box.append(t);
    return box;
  }
  function render(data) {
    const target = body();
    target.replaceChildren();
    const totals = el('div', null, 'cardgrid');
    for (const [label, value] of [['All-time visits', data.totals.visits], ['All-time page views', data.totals.page_views],
      ['Wednesday visits (30 days)', data.wednesday.visits], ['Wednesday 6 PM–midnight visits', data.wednesday.evening_visits]]) {
      const card = el('div', null, 'card');
      card.append(el('span', label, 'small'), el('strong', format(value)));
      totals.append(card);
    }
    target.append(totals, table('Traffic by period', ['Period','Visits','Page views','Unique browsers'],
      [['Today','today'],['Last 7 days','week'],['Last 30 days','month']].map(([label,key]) => {
        const p = data.periods[key];
        return [label,format(p.visits),format(p.page_views),format(p.unique_visitors)];
      })));
    const daily = el('div');
    daily.append(el('h3','Daily visits · last 30 days'));
    const max = Math.max(1,...data.daily.map(d => Number(d.visits)));
    data.daily.forEach(d => {
      const line = el('div', null, 'traffic-daily-row');
      const label = el('span', d.day.slice(5));
      const track = el('div', null, 'traffic-track'), bar = el('div', null, 'traffic-fill');
      bar.style.width = (100 * Number(d.visits) / max) + '%';
      track.append(bar);
      line.append(label,track,el('strong',format(d.visits)));
      line.setAttribute('aria-label',d.day + ': ' + format(d.visits) + ' visits');
      daily.append(line);
    });
    target.append(daily, table('Most visited sections · last 30 days',['Section','Visits','Page views'],
      data.popular.map(p => [p.page,format(p.visits),format(p.page_views)])),
      table('Traffic by weekday · last 30 days',['Day','Visits','Page views'],
        data.weekdays.map(d => [days[d.n-1],format(d.visits),format(d.page_views)])),
      table('Wednesday league activity · last 30 days',['Metric','Count'],[
        ['Unique browsers',format(data.wednesday.unique_visitors)],
        ['Wednesday page views',format(data.wednesday.page_views)],
        ['6 PM–midnight page views',format(data.wednesday.evening_page_views)]
      ]),
      el('p','Visits count browsing sessions separated by 30 minutes without a recorded page view. Unique browsers are estimates, not people (IDs rotate after 30 days). Dates and Wednesday evening use Eastern time. Counts cover recorded activity only, starting at installation.','small muted'));
  }
  async function refresh() {
    if (!activeClient || !panel() || panel().hidden) return;
    const request = ++generation;
    body().textContent = 'Loading website traffic…';
    try {
      const { data, error } = await activeClient.rpc('league_traffic_summary');
      if (request !== generation || panel().hidden) return;
      if (error || !data?.periods) throw Error('Traffic unavailable');
      render(data);
    } catch {
      if (request === generation && !panel().hidden) body().textContent =
        'Traffic is unavailable. It may not be configured yet, or your moderator session may have expired. Try refreshing.';
    }
  }
  window.UpperDeckTrafficDashboard = {
    update(client, officer) {
      const p = panel();
      if (!p) return;
      const previouslyVisible = !p.hidden;
      p.hidden = !officer;
      activeClient = officer ? client : null;
      if (!officer) { ++generation; body().replaceChildren(); return; }
      if (!previouslyVisible) refresh();
    }
  };
  document.getElementById('trafficRefresh')?.addEventListener('click', refresh);
})();
