'use strict';
const byId = id => document.getElementById(id);
const routes = {
  walks: ['Журнал прогулок', 'Серверные записи о старте, посещённых остановках и завершении прогулки.'],
  route: ['Walkie Route', 'Три гипотезы об одиночных прогулках.'],
  together: ['Walkie Together', 'Три гипотезы о совместных прогулках.']
};
const labels = {all:'Все прогулки', in_progress:'В процессе', completed:'Завершены', not_completed:'Не завершены'};
const state = {tab:'walks', page:1, status:'all', cohort:'participants'};
let generation = 0;
const el = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
const button = (text, fn) => {const node=el('button',text);node.type='button';node.onclick=fn;return node;};
const fmt = value => value === null || value === undefined ? '—' : String(value);
function dateTime(value) {
  if (!value) return '—';
  return new Intl.DateTimeFormat('ru-RU',{timeZone:'Europe/Moscow',day:'2-digit',month:'2-digit',year:'2-digit',hour:'2-digit',minute:'2-digit'}).format(new Date(value));
}
function select(label, options, key) {
  const field = el('label',label);
  const control = el('select');
  for (const [value,name] of Object.entries(options)) {
    const option=el('option',name);
    option.value=value; option.selected=state[key]===value; control.append(option);
  }
  control.onchange = () => {state[key]=control.value;state.page=1;refresh();};
  field.append(control);
  return field;
}
function table(columns, rows, cls) {
  const wrap=el('div',undefined,'scroll');
  wrap.tabIndex=0;
  const t=el('table',undefined,cls);
  const header=t.createTHead().insertRow();
  columns.forEach(text=>{const cell=el('th',text);cell.scope='col';header.append(cell);});
  const body=t.createTBody();
  for(const row of rows) {
    const tr=body.insertRow();
    for(const value of row) tr.insertCell().textContent=fmt(value);
  }
  wrap.append(t);
  return wrap;
}
function walks(data) {
  const group=el('div');
  const stats=el('div',undefined,'stats');
  Object.entries(labels).forEach(([key,label])=>{
    const item=el('div',undefined,'stat');
    item.append(el('small',label),el('strong',fmt(data.counts[key])));
    stats.append(item);
  });
  const panel=el('section',undefined,'surface');
  const top=el('div',undefined,'row');
  top.append(el('h2','Прохождения'),el('span','Найдено: '+data.total,'mini'));
  panel.append(top);
  if(data.rows.length) {
    const rows=data.rows.map(r=>[
      r.walk_ref,dateTime(r.started_at),dateTime(r.ended_at),labels[r.status] || r.status,
      fmt(r.visited_stops)+' / '+fmt(r.planned_stops),r.skipped_stops,
      r.duration_s==null?'—':Math.round(r.duration_s/60)+' мин',r.distance_m==null?'—':r.distance_m+' м',
      r.rating,r.internal?'Внутренняя':'Участник'
    ]);
    panel.append(table(['Прогулка','Старт, МСК','Финиш, МСК','Статус','Посещено / план','Пропущено','Время','Дистанция','Оценка','Выборка'],rows,'walk-table'));
  } else panel.append(el('div',data.total?'На этой странице записей уже нет.':'Для выбранных условий записей пока нет.','empty'));
  const pages=Math.max(1,Math.ceil(data.total/data.page_size));
  if(pages>1 || state.page>1) {
    const nav=el('div',undefined,'paging');
    const prev=button('← Назад',()=>{state.page--;refresh();}),next=button('Далее →',()=>{state.page++;refresh();});
    prev.disabled=state.page===1;next.disabled=state.page>=pages;
    nav.append(prev,el('span',state.page+' / '+pages),next);panel.append(nav);
  }
  group.append(stats,panel);
  return group;
}
function research(data) {
  const group=el('div');
  data.cards.forEach(card=>{
    const panel=el('article',undefined,'surface');
    const top=el('div',undefined,'row');
    const lead=el('div');
    lead.append(el('div',card.id.replace(/^I/,'И').replace(/^G/,'Г'),'metric-id'),el('h2',card.title));
    top.append(lead,el('span',card.status,'tag'));
    panel.append(top,el('p',card.question),el('div',card.unit+' · '+card.source,'mini'));
    if(card.rows.length) panel.append(table(card.columns,card.rows,'metric-table'));
    else panel.append(el('div',card.status.includes('Ошибка')?'Показатели недоступны.':'Показатели появятся после подключения наблюдений.','empty'));
    if(card.notes.length) {
      const notes=el('ul',undefined,'notes');
      card.notes.forEach(n=>notes.append(el('li',n)));
      panel.append(notes);
    }
    group.append(panel);
  });
  const help=el('details',undefined,'surface');
  help.append(el('summary', 'Как добавить наблюдения'));
  if(state.tab==='route') {
    help.append(el('p','Запишите в CSV назначения, окно и исход для каждого участника. Ответы после окна и подтверждённые покупки собираются отдельно от событий прогулки. Загрузите файл route_observations.csv в каталог данных консоли и нажмите «Обновить».'));
    const a=el('a','Скачать шаблон CSV','button');a.href='route-template.csv';a.download='route_observations.csv';help.append(a);
  } else help.append(el('p','Поместите выгрузки Together G1.zip, G2.intent.zip, G2.paid.zip и G3.zip в каталог данных together/ и нажмите «Обновить». На экране указан тип выборки каждого файла.'));
  group.append(help);
  return group;
}
async function refresh() {
  const seq=++generation;
  const tab=state.tab;
  const ctl=el('div',undefined,'controls');
  if(tab==='walks') ctl.append(select('Выборка',{participants:'Участники',internal:'Внутренние',all:'Все'},'cohort'),select('Статус',{...labels,all:'Все статусы'},'status'));
  byId('controls').replaceChildren(ctl);
  byId('view').replaceChildren(el('div','Загрузка…','empty'));
  byId('stamp').textContent='';
  const q = tab==='walks'?{page:state.page,status:state.status,cohort:state.cohort}:{};
  try {
    const response=await fetch('api/'+tab+'?'+new URLSearchParams(q),{cache:'no-store'});
    const data=await response.json();
    if(seq!==generation) return;
    if(!response.ok) throw new Error(data.error);
    byId('view').replaceChildren(tab==='walks'?walks(data):research(data));
    byId('stamp').textContent='Обновлено '+dateTime(data.read_at)+' МСК';
  } catch(error) {
    if(seq!==generation) return;
    const alert=el('div',undefined,'surface error');
    alert.setAttribute('role','alert');
    alert.append(el('h2','Не удалось получить данные'),el('p',error.message),button('Повторить',refresh));
    byId('view').replaceChildren(alert);
  }
}
function navigate() {
  const key=window.location.hash.slice(1);
  state.tab=Object.hasOwn(routes,key)?key:'walks';
  const [title,subtitle]=routes[state.tab];
  byId('title').textContent=title;byId('subtitle').textContent=subtitle;document.title=title+' · Walkie';
  document.querySelectorAll('nav a').forEach(a=>{if(a.dataset.nav===state.tab)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');});
  refresh();
}
window.addEventListener('hashchange',navigate);
byId('logout').hidden = !location.pathname.startsWith('/analytics/');
byId('refresh').onclick=refresh;
navigate();
