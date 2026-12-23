'use strict';

const tabs = ['project', 'route', 'together'];
const node = id => document.getElementById(id);
node('logout').hidden = !location.pathname.startsWith('/analytics/');
const notices = {empty: 'Нет наблюдений', disabled: 'Фаза не запущена'};
const intervalCharts = ['В-06', 'И1-2', 'И2-3', 'И3-3', 'Г1-3', 'Г3-4'];
const primaryCharts = ['В-04', 'И1-1', 'И2-1', 'И3-2', 'Г1-2', 'Г3-3'];
const chartPriority = id => primaryCharts.includes(id) ? 0 : intervalCharts.includes(id) ? 1 : 2;
let requestVersion = 0;
let displayedTab;
const selector = node('sample');
selector.value = new URLSearchParams(location.search).get('sample') === 'field' ? 'field' : 'pilot';
selector.onchange = () => {
  const url = new URL(location.href);
  url.searchParams.set('sample', selector.value);
  history.replaceState(null, '', url);
  displayedTab = undefined;
  navigate();
};
const number = new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 3});
function renderMetric(item) {
  const row = element('div');
  row.className = 'metric';
  const label = element('span', item.label);
  const fraction = item.total > 0;
  const text = fraction
    ? item.value + '/' + item.total + ' · ' + number.format(100 * item.value / item.total) + ' %'
    : number.format(item.value) + ' ' + item.unit;
  row.append(label, element('strong', text));
  if (fraction) {
    const bar = element('progress');
    bar.max = item.total;
    bar.value = item.value;
    bar.setAttribute('aria-label', item.label);
    row.append(bar);
  }
  return row;
}

function element(tag, text) {
  const item = document.createElement(tag);
  if (text) item.textContent = text;
  return item;
}

function renderBlock(block, charts) {
  const section = element('section');
  if (block.id !== 'overview') {
    section.id = 'block-' + block.id;
    section.append(element('h2', block.title));
  }
  const grid = element('div');
  grid.className = 'grid';
  const ordered = charts.filter(item => item.metric_id === block.id)
    .sort((a, b) => chartPriority(a.chart_id) - chartPriority(b.chart_id));
  for (const chart of ordered) {
    const figure = element('figure');
    if (primaryCharts.includes(chart.chart_id)) figure.className = 'major';
    if (intervalCharts.includes(chart.chart_id)) figure.className = 'interval';
    figure.setAttribute('aria-label', chart.title + '. ' + chart.analysis_unit);
    const caption = element('figcaption');
    caption.append(element('h3', chart.title));
    const message = element('div', notices[chart.state] || 'Недостаточно данных для расчёта');
    message.className = 'empty';
    figure.append(caption);
    if (chart.state === 'demo' || chart.state === 'pilot') figure.append(...chart.series.map(renderMetric));
    else figure.append(message);
    grid.append(figure);
  }
  section.append(grid);
  return section;
}

async function refresh(tab) {
  const version = ++requestVersion;
  if (displayedTab !== tab) {
    for (const id of ['charts', 'sections', 'basis', 'stamp']) node(id).replaceChildren();
  }
  node('run').textContent = selector.value === 'pilot' ? 'Первый тест · 207 записей' : 'Исследование';
  node('notice').textContent = 'Загрузка…';
  try {
    const response = await fetch('analytics/dashboard?' + new URLSearchParams({tab, sample: selector.value}), {cache: 'no-store'});
    if (!response.ok) throw new Error('dashboard unavailable');
    const data = await response.json();
    if (version !== requestVersion) return;
    const blocks = [{id: 'overview'}, ...data.blocks];
    node('charts').replaceChildren(...blocks.map(block => renderBlock(block, data.charts)));
    node('sections').replaceChildren(...data.blocks.map(block => {
      const shortcut = element('button', block.title);
      shortcut.type = 'button';
      shortcut.onclick = () => node('block-' + block.id).scrollIntoView();
      return shortcut;
    }));
    node('basis').textContent = data.cohort_basis;
    node('run').textContent = data.sample_kind === 'qa' ? 'QA · пример расчёта' : data.sample_kind === 'pilot' ? 'Первый тест · 207 записей · 1 ноября — 18 декабря 2026' : 'Спецификация ' + data.metric_version + ' · Фаза набора не запущена';
    const timestamp = new Intl.DateTimeFormat('ru-RU', {
      dateStyle: 'short', timeStyle: 'short', timeZone: data.timezone
    }).format(new Date(data.generated_at));
    node('stamp').textContent = 'Обновлено ' + timestamp + ' МСК';
    node('notice').textContent = '';
    displayedTab = tab;
  } catch {
    if (version === requestVersion) node('notice').textContent = 'Не удалось загрузить данные. Нажмите «Обновить».';
  }
}

function navigate() {
  const hash = window.location.hash.slice(1);
  const tab = tabs.includes(hash) ? hash : 'project';
  for (const name of tabs) {
    if (name === tab) node(name).setAttribute('aria-current', 'page');
    else node(name).removeAttribute('aria-current');
  }
  node('refresh').onclick = () => refresh(tab);
  refresh(tab);
}

window.addEventListener('hashchange', navigate);
navigate();
