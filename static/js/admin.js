/* Admin dashboard: tabs, table filters and analytics charts. */
(function () {
  // ---------- Tabs ----------
  const tabs = document.querySelectorAll('#tabs a');
  function show(name) {
    if (!document.getElementById('panel-' + name)) name = 'overview';
    tabs.forEach(t => t.classList.toggle('active', t.dataset.tab === name));
    document.querySelectorAll('.tab-panel').forEach(p => p.classList.toggle('hidden', p.id !== 'panel-' + name));
  }
  tabs.forEach(t => t.addEventListener('click', e => {
    e.preventDefault();
    history.replaceState(null, '', location.pathname + location.search + '#' + t.dataset.tab);
    show(t.dataset.tab);
  }));
  show((location.hash || '#overview').slice(1));

  // ---------- Table search + column filter ----------
  function applyFilter(tableId) {
    const table = document.getElementById(tableId);
    const q = (document.querySelector('[data-filter-table="' + tableId + '"]') || {}).value || '';
    const sel = document.querySelector('[data-filter-col="' + tableId + '"]');
    const col = sel ? sel.dataset.col : null, val = sel ? sel.value : '';
    table.querySelectorAll('tbody tr').forEach(tr => {
      if (tr.querySelector('.empty')) return;
      const okText = !q || tr.textContent.toLowerCase().includes(q.toLowerCase());
      const okCol = !val || tr.dataset[col] === val;
      tr.style.display = okText && okCol ? '' : 'none';
    });
  }
  document.querySelectorAll('[data-filter-table]').forEach(i => i.addEventListener('input', () => applyFilter(i.dataset.filterTable)));
  document.querySelectorAll('[data-filter-col]').forEach(s => s.addEventListener('change', () => applyFilter(s.dataset.filterCol)));

  // ---------- Charts ----------
  const dataEl = document.getElementById('statsData');
  if (!dataEl || typeof Chart === 'undefined') return;
  const stats = JSON.parse(dataEl.textContent);

  const BLUE = '#324ea0', INK2 = '#666666', GRID = '#e7e7e7', AXIS = '#c2c2c2';
  Chart.defaults.font.family = "'Plus Jakarta Sans', system-ui, sans-serif";
  Chart.defaults.color = INK2;
  Chart.defaults.plugins.legend.display = false;   // one series per chart -> no legend
  Chart.defaults.maintainAspectRatio = false;

  const scaleCommon = {
    grid: { color: GRID, drawTicks: false }, border: { color: AXIS }, ticks: { padding: 6 }
  };
  const tooltip = { backgroundColor: '#191919', padding: 10, cornerRadius: 6, displayColors: false };

  function bar(id, labels, values, opts) {
    opts = opts || {};
    const horizontal = !!opts.horizontal;
    const valueAxis = Object.assign({}, scaleCommon, {
      beginAtZero: true, max: opts.max,
      ticks: { padding: 6, precision: 0, callback: v => v + (opts.suffix || '') }
    });
    const catAxis = { grid: { display: false }, border: { color: AXIS }, ticks: { padding: 6, autoSkip: false } };
    new Chart(document.getElementById(id), {
      type: 'bar',
      data: { labels, datasets: [{ data: values, backgroundColor: BLUE, hoverBackgroundColor: '#263d82',
        borderRadius: 4, borderSkipped: 'start', maxBarThickness: 28, categoryPercentage: 0.8, barPercentage: 0.9 }] },
      options: {
        indexAxis: horizontal ? 'y' : 'x',
        scales: horizontal ? { x: valueAxis, y: catAxis } : { x: catAxis, y: valueAxis },
        plugins: { tooltip: Object.assign({}, tooltip, { callbacks: { label: c => ' ' + c.formattedValue + (opts.suffix || '') + (opts.unit || '') } }) },
        interaction: { mode: 'nearest', axis: horizontal ? 'y' : 'x', intersect: false }
      }
    });
  }

  // Exams per day (line)
  new Chart(document.getElementById('chDays'), {
    type: 'line',
    data: { labels: stats.days.map(d => d.label), datasets: [{ data: stats.days.map(d => d.n),
      borderColor: BLUE, backgroundColor: BLUE, borderWidth: 2, tension: 0.25, pointRadius: 3, pointHoverRadius: 5 }] },
    options: {
      scales: { x: { grid: { display: false }, border: { color: AXIS } },
                y: Object.assign({}, scaleCommon, { beginAtZero: true, ticks: { precision: 0, padding: 6 } }) },
      interaction: { mode: 'index', intersect: false },
      plugins: { tooltip: Object.assign({}, tooltip, { callbacks: { label: c => ' ' + c.formattedValue + ' exams' } }) }
    }
  });

  bar('chDist', stats.dist.map(d => d.label), stats.dist.map(d => d.n), { unit: ' exams' });
  bar('chDomainN', stats.domains.map(d => d.name), stats.domains.map(d => d.attempts), { horizontal: true, unit: ' exams' });
  bar('chDomainPct', stats.domains.map(d => d.name), stats.domains.map(d => d.avg_pct), { horizontal: true, suffix: '%', max: 100 });
})();
