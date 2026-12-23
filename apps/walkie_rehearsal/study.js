'use strict';
const area = document.querySelector('#content'), statusText = document.querySelector('#status');
const header = document.querySelector('h1');
let token = location.hash.slice(1);
function item(tag,text) {
  const x = document.createElement(tag); x.textContent = text; area.append(x); return x;
}
function button(label, fn) { item('button',label).onclick = fn; }
let opened = false;
async function update(action='open',value='',extra={}) {
  statusText.textContent='';
  try {
    const response = await fetch('/session',{method:'POST',headers:{'Content-Type':'application/json','X-Session':token},body:JSON.stringify({action,value,...extra})});
    if(!response.ok) throw Error();
    const s = await response.json();
    area.replaceChildren();
    if(s.kind==='solo') {
      header.textContent='План прогулки';
      if(s.arm==='A') {
        item('p','Спланируй прогулку привычным способом. Устанавливать приложение не нужно.');
      } else {
        item('p','В локальном тесте Walkie открой «Тест прогулок» и введи код задания. Не передавай этот код другим.');
        const code=item('input',''); code.value=token; code.readOnly=true;
        code.onclick=()=>code.select();
      }
      item('p','Сохрани ссылку. После выбранного времени расскажи, как прошла прогулка.');
      const link=item('a','Опрос после прогулки');
      link.href='/#'+s.links.survey;
    } else if(s.role==='survey') {
      header.textContent='Как прошла прогулка?';
      if(s.done) return item('p','Спасибо! Ответ сохранён.');
      if(!s.ready) {
        item('p','Опрос откроется после '+new Date(s.end*1000).toLocaleString('ru-RU'));
        return button('Проверить',()=>update('read'));
      }
      item('p','Вы выходили на прогулку в указанное время?');
      const answer=item('select','');
      for(const [code,label] of [['','Выберите ответ'],['yes','Да'],['no','Нет'],['unknown','Не могу ответить']]) answer.add(new Option(label,code));
      const places=item('input',''); places.placeholder='Какие места посетили?'; places.maxLength=250; places.hidden=true;
      answer.onchange=()=>{places.hidden=answer.value!=='yes';};
      item('label','Сколько минут заняло планирование? Можно пропустить.');
      const minutes=item('input',''); minutes.type='number'; minutes.min=0; minutes.max=1440;
      button('Отправить',()=>answer.value && update('survey',answer.value,{minutes:minutes.value,places:places.value}));
    } else {
      header.textContent='Прогулка с друзьями';
      item('p',['Чистые пруды','Замоскворечье'][s.area]+' · '+new Date(s.end*1000).toLocaleString('ru-RU'));
      if(!s.interactive && !opened) return button('Открыть план',()=>{opened=true;update('read');});
      const stops = [['Памятник Грибоедову','Меншикова башня','Чистый пруд','Театр «Современник»','Покровка','Хохловская площадь'],
                      ['Третьяковская галерея','Лаврушинский переулок','Кадашёвская набережная','Михайловский сад','Пятницкая улица','Большая Ордынка']][s.area];
      const route = i => stops.filter((_,index)=>index!==[4,2,1][i]).join(' → ');
      item('p','Подходит ли тебе этот маршрут?');
      item('p',route(0));
      if(!s.done) {
        button('Мне подходит',()=>update('answer','yes'));
        button('Не подходит',()=>update('answer','no'));
      } else item('p','Ответ сохранён');
      if(!s.started) {
        item('p','Голосование за маршрут');
        ['Архитектура','Тихие дворы','Прогулка у воды'].slice(0,s.count).forEach((label,i)=>{
          if(i) item('p',route(i));
          // A retry on the same form keeps its ID. A successful response
          // renders fresh buttons so returning to a previous choice is recorded.
          const event_id = crypto.getRandomValues(new Uint32Array(4)).join('-');
          button((s.vote===i?'✓ ':'')+label,()=>update('vote',String(i),{event_id}));
        });
      } else item('p','Прогулка началась.');
    }
  } catch { statusText.textContent='Не удалось сохранить или открыть данные. Проверьте ссылку и срок ответа.'; }
}
function entry() {
  area.replaceChildren();
  header.textContent='Планы на прогулку';
  item('p','Репетиция исследования. Используй вымышленные ответы. На тестовом сервере сохранятся параметры задания, ответы и время действий.');
  const field=(title,tag)=>{
    const label=item('label',title), control=document.createElement(tag); label.append(control); return control;
  };
  const district=field('Район Москвы','select');
  ['Чистые пруды','Замоскворечье'].forEach((v,i)=>district.add(new Option(v,String(i))));
  const method=field('Где обычно ищешь места?','select');
  for(const [code,label] of [['maps','На карте'],['lists','В подборках'],['other','Иначе']]) method.add(new Option(label,code));
  const motive=field('Цель прогулки','select');
  ['Спокойная прогулка','Новые впечатления','Больше движения'].forEach((v,i)=>motive.add(new Option(v,String(i))));
  const from=field('Начало по местному времени','input'), to=field('Конец','input');
  from.type=to.type='datetime-local';
  const consent=field('Мне исполнилось 18 лет, планирую гулять один в Москве, готового плана нет. Согласен на тестовую запись ответов.','input');
  consent.type='checkbox';
  button('Получить задание',async()=>{
    const start=Math.floor(Date.parse(from.value)/1000),end=Math.floor(Date.parse(to.value)/1000);
    if(!consent.checked || !start || !end || start<Date.now()/1000-60 || end<=start || end>Date.now()/1000+604800) {
      statusText.textContent='Укажи будущий интервал в ближайшие семь дней и подтверди условия.'; return;
    }
    if(!token) token=crypto.randomUUID().replaceAll('-','');
    await update('solo','',{start:String(start),end:String(end),area:district.value,method:method.value,motive:motive.value,consent:'yes'});
  });
}
function load() { token=location.hash.slice(1); opened=false; if(token) update(); else entry(); }
window.addEventListener('hashchange',load);
load();
