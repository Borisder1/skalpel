"""Offline dashboard. All labels and observations are rendered as text."""
import json


def render(state):
    data = json.dumps(state,allow_nan=False).replace('<',r'\u003c')
    return PAGE.replace('DATA20',data)


PAGE = """<!doctype html><html lang="uk"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<title>SKALPEL · 23.0</title>
<style>
*{box-sizing:border-box}body{background:#07141e;color:#e3edf6;font:15px system-ui;margin:auto;max-width:1180px;padding:3vw}
h1{font-size:clamp(26px,4vw,47px);letter-spacing:-.04em;margin:.4em 0}h2{font-size:19px}
b,.pos{color:#60edd1}.neg{color:#ffa07e}small,p,th{color:#a5bed0;font-weight:400}
section,article{background:#102533;border:1px solid #264251;border-radius:16px;padding:18px;margin:12px 0;overflow:auto}
main{display:grid;grid-template-columns:repeat(auto-fit,minmax(158px,1fr));gap:10px}
article b{display:block;font-size:23px;margin-top:8px}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
td,th{padding:10px;text-align:right;white-space:nowrap;border-bottom:1px solid #264251}td:first-child,th:first-child{text-align:left}
select,input{font:inherit;background:#17394b;color:white;border:1px solid #396273;padding:8px;border-radius:8px;max-width:100%}
canvas{width:100%;height:145px}summary{cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere}
.wide,#trades,#variants,#historic,#groups21,#periods21{overflow:auto}td:first-child,th:first-child{position:sticky;left:0;background:#102533}
@media(max-width:670px){main{grid-template-columns:repeat(2,minmax(0,1fr))}article{padding:10px;margin:0}article b{font-size:17px}
input,select{width:100%;margin-bottom:6px}td,th{padding:7px}#trades table,#trades tbody,#trades tr{display:block;width:100%}#trades tr:first-child{display:none}
#trades tr:not(:first-child){display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:4px;padding:12px 0;border-top:1px solid #396273}
#trades td{display:block;text-align:left;white-space:normal;padding:5px;border:0;position:static;font-size:14px}
#trades td:nth-child(2){grid-column:span 2}#trades td:nth-child(1){color:#60edd1;font-weight:bold}
#trades td:before{content:attr(data-label);font-size:11px;color:#a5bed0;display:block;margin-bottom:3px;font-weight:400}}
</style><b>SKALPEL　/　V23.0　 •　 BYBIT DEMO</b><h1>Результати та ризик</h1>
<p id="time"></p><main id="cards"></main>
<section><h2>V23 · Лабораторія стратегій</h2>
<p id="source23"></p><p id="catalog23"></p><div class="wide" id="symbols23"></div>
<p>Сигнал за останньою закритою M15 у сесіях Лондона й Нью-Йорка. Котирування знято під час перевірки. Нові моделі не надсилають ордерів.</p>
<select id="market23" aria-label="Ринок лабораторії"><option>FX</option><option>CRYPTO</option></select>
<select id="instrument23" aria-label="Інструмент лабораторії"></select>
<select id="side23" aria-label="Напрям лабораторії"><option>LONG</option><option>SHORT</option></select>
<p id="choice23"></p><div class="wide" id="models23"></div>
<p>Відбір окремо для кожної пари на перших 50% та наступних 25% історії. Мінімум 10 і 5 входів відповідно, додатний середній результат з подвійними витратами в обох вікнах. Останні 25% відведено для контролю. Рейтинг не враховує результат контролю.</p>
<p>Усі результати в R. Модель витрат 0,075% на сторону без фактичного спреду, funding і глибини книги. Якщо стоп і ціль торкнулися в одній свічці, беремо стоп. DD95 — 95-й процентиль просадки у 500 симуляціях блоками по 4 угоди за наявності 20 контрольних входів. Ризик мінуса — частка таких симуляцій зі збитком.</p></section>
<section><h2>V22 · Перевірка фільтрів M15</h2>
<p>Кожний рядок вимикає одну умову V21 зі збереженням балів і режиму ринку. Неоднозначні свічки виключено. Пропущений вхід дає 0R на кандидата. Значення Δ порівнює середній результат на кандидата з V21.</p>
<select id="arm22" aria-label="Напрям V22"><option>SHORT</option><option>LONG</option></select>
<select id="pair22" aria-label="Пара V22"></select>
<div class="wide" id="ab22"></div><h2>Перевірка на наступному періоді</h2>
<p>Варіант обирається лише за попередніми періодами. Потрібні 10 прийнятих входів і додатний результат на кандидата, інакше модель пропускає період.</p><div class="wide" id="wf22"></div></section>
<section><h2>SHORT Recovery · RANGE_MTF_REV</h2><p id="cut22"></p><div class="wide" id="short22"></div>
<p>Окрема симуляція M1. Після 30 нових результатів доступний перегляд без автоматичного допуску до ордерів.</p></section>
<section><h2>Forex · останні 7 діб</h2><p>Показано завершені інтервали M15. Новини та перевищення спреду можуть збігатися. × показує медіану відношення спреду до порога.</p><div class="wide" id="fx22"></div><p id="api22"></p></section>
<section><h2>Підтверджені угоди · USDT</h2>
<input id="search" placeholder="Пошук пари" aria-label="Пошук пари">
<select id="side" aria-label="Напрям"><option value="">Обидва напрями</option><option>LONG</option><option>SHORT</option></select>
<p id="total"></p><canvas width="1200" height="200" id="chart"></canvas>
<p>Комісії вже враховано у PnL. Накопичений PnL за часом закриття. У графік входять лише записи з відомим часом закриття. MFE та MAE враховують тільки повні хвилини угоди.</p><div id="trades"></div></section>
<section><h2>Якість входу · історія M15</h2>
<p>Кандидати Racer до фінальних фільтрів. Результати модельовані в одиницях ризику R. У колонці «Після» пропущені входи враховано як нуль. Зростання до нуля може означати відсутність угод.</p>
<select id="direction21" aria-label="Напрям симуляції"><option>SHORT</option><option>LONG</option></select>
<div id="historic"></div><p id="coverage21"></p><div id="periods21"></div>
<p>Три послідовні вікна, без угод через межі. Фіксовані правила. Вибірки різних пар можуть перетинатися.</p></section>
<section><h2>Спостереження M1 · майбутній результат</h2>
<select id="market21" aria-label="Ринок"><option value="CRYPTO">Криптовалюти</option><option value="FX">Forex</option></select>
<p id="info21"></p><div id="groups21"></div><p>Підгрупи перетинаються. Сесії визначено за модельованим часом входу з урахуванням місцевого літнього часу. Старим сигналам оцінку V21 не присвоюємо.</p></section>
<section><h2>Racer · історична симуляція M15</h2>
<select id="coin" aria-label="Актив"></select><p id="sample"></p><div id="variants"></div>
<p>Однакові входи, окремі навчальні й контрольні вікна. 7,5 б.п. на сторону, без funding та історичних оцінок AI. Варіанти не виставляють ордерів.</p></section>
<section><h2>Діагностика</h2><div id="details"></div></section>
<script>
const data=DATA20;
const el=id=>document.getElementById(id), get=k=>data[k]?.data||{}, fmt=x=>Number.isFinite(x)?x.toFixed(2):'—';
function add(parent,tag,text){let e=document.createElement(tag);e.textContent=text;parent.append(e);return e}
function grid(id,labels,rows){let host=el(id);host.replaceChildren();let t=add(host,'table',''),h=add(t,'tr','');
labels.forEach(x=>add(h,'th',x));for(let row of rows){let r=add(t,'tr','');row.forEach((x,i)=>{let c=add(r,'td',x??'—');c.dataset.label=labels[i];if(id==='trades'&&i===3)c.className=Number(x)<0?'neg':'pos'})}}
let quality=get('QUALITY194'),risk=get('PORTFOLIO20'),demo=get('DEMO20');
el('time').textContent='Приватний знімок · UTC · '+(data.DEMO20?.utc||'Очікуємо журнал')+' · до 100 останніх закритих угод за часом входу';
for(let [k,v] of [['Сканер, %',fmt(quality.coverage_pct)],['Цикли',quality.cycles],['Позиції',risk.n],['Оцінений ризик, USDT',fmt(risk.known_usdt)],['Стан ризику',risk.status],['Динаміка крипти',demo.drift?.crypto?.status]]){
let a=add(el('cards'),'article',k);add(a,'b',v??'—')}
function update(){
let rows=(demo.trades||[]).filter(r=>r.symbol.includes(el('search').value.toUpperCase())&&r.direction.includes(el('side').value));
grid('trades',['Пара','Вхід UTC','Напрям','PnL','Комісії','Виходи','MFE, R','MAE, R','M1'],rows.map(r=>[r.symbol.split('/')[0],new Date(r.opened_ms).toISOString().slice(0,16).replace('T',' '),r.direction,fmt(r.pnl),fmt(r.fee),r.legs,fmt(r.path?.mfe),fmt(r.path?.mae),r.path?.bars??r.path?.state]));
let a=[0],peak=0,dd=0;rows.filter(r=>r.closed).sort((x,y)=>x.closed-y.closed).forEach(r=>{let v=a[a.length-1]+r.pnl;a.push(v);peak=Math.max(v,peak);dd=Math.max(dd,peak-v)});
el('total').textContent='Угод '+rows.length+'  •  PnL '+(rows.length?fmt(rows.reduce((n,r)=>n+r.pnl,0)):'—')+'  •  На графіку '+(a.length-1)+'  •  Просадка '+(a.length>1?fmt(dd):'—');
let ctx=el('chart').getContext('2d'),hi=Math.max(...a),lo=Math.min(...a),y=v=>180-160*(v-lo)/(hi-lo||1);
ctx.clearRect(0,0,1200,200);ctx.strokeStyle='#53768d';ctx.beginPath();ctx.moveTo(0,y(0));ctx.lineTo(1200,y(0));ctx.stroke();
ctx.beginPath();a.forEach((v,i)=>ctx.lineTo(i*1198/Math.max(1,a.length-1),y(v)));ctx.strokeStyle='#60edd1';ctx.lineWidth=3;ctx.stroke()}
el('search').oninput=el('side').onchange=update;update();
for(let k of Object.keys(data)){if(k.startsWith('RACER20_'))add(el('coin'),'option',k.slice(8));
if(k!=='DEMO20'){let d=add(el('details'),'details','');add(d,'summary',k+' · '+data[k].utc);add(d,'pre',JSON.stringify(get(k),null,2))}}
function compare(){let d=get('RACER20_'+el('coin').value);
el('sample').textContent=d.level?d.level+' · '+d.bars+' свічок · '+d.births+' сигналів ядра':'Очікуємо дані';
grid('variants',['Вихід','Навчання N','Середнє R','Контроль N','Середнє R','Просадка R','Неоднозначні'],Object.entries(d.exits||{}).map(([k,r])=>[k,r.train.n,fmt(r.train.mean_r),r.test.n,fmt(r.test.mean_r),fmt(r.test.sequence_dd_r),r.test.ambiguous]))}
el('coin').onchange=compare;compare();
function history21(){
 let side=el('direction21').value+'/',items=[],parts=[];
 for(let key of Object.keys(data).filter(x=>x.startsWith('ENTRY21_')).sort()){
  let item=get(key),g=item.groups||{},sym=key.slice(8);
  if(!g[side+'baseline']){items.push([sym,0,0]);continue}
  items.push([sym,g[side+'baseline'].n,g[side+'quality']?.n||0,fmt(g[side+'baseline'].mean),fmt(g[side+'filtered']?.mean),fmt(g[side+'delta']?.mean),g[side+'sweep']?.n||0,g[side+'failed']?.n||0]);
  for(let p of item.periods||[])parts.push([sym,new Date(p.start_ms).toISOString().slice(0,10),p.groups[side+'opportunity']?.n||0,fmt(p.groups[side+'opportunity']?.mean),fmt(p.groups[side+'filtered']?.mean)])}
 grid('historic',['Пара','Сигнали','Пройшли','До','Після','Зміна','Повернення','Хибні'],items);
 el('coverage21').textContent='Завершено інструментів '+items.length+' із 6';
 grid('periods21',['Пара','Початок UTC','Сигнали','До','Після'],parts)}
function groups21(){
 let d=get('FORWARD21_'+el('market21').value),counts=d.counts||{};
 el('info21').textContent='Записів '+(d.rows||0)+' · Оцінено V21 '+(counts.scored||0)+' · Без результату '+(counts.unresolved||0)+' · Неоднозначних '+(counts.ambiguous||0);
 grid('groups21',['Група','Оцінено','Плюсових','Середнє R'],Object.entries(d.groups||{}).sort().map(([k,v])=>[k,v.n,v.wins,fmt(v.mean)]))}
el('direction21').onchange=history21;el('market21').onchange=groups21;history21();groups21();
const labels22={v21:'V21',score:'Без порога балів',structure:'Без структури',break:'Без заборони пробою',shock:'Без заборони SHOCK',all:'Усі кандидати',skip:'Пропуск'};
function draw22(){
 let key='ABL22_'+el('pair22').value+'_'+el('arm22').value,d=get(key);
 if(!d.arms){el('ab22').textContent='Очікуємо історію';el('wf22').replaceChildren();return}
 grid('ab22',['Умова','Кандидати','Входи','R / вхід','R / кандидат','Δ R'],Object.entries(d.arms).map(([k,v])=>[labels22[k],v.opportunities,v.n,fmt(v.mean),fmt(v.per_r),fmt(v.delta)]));
 grid('wf22',['Період','Обрано','Навчання','Тест','Входи','R / кандидат','V21'],d.folds.map(f=>[f.period,labels22[f.selected],f.train,f.test.n,f.taken,fmt(f.test.mean),fmt(f.baseline)]))}
for(let k of Object.keys(data).filter(x=>x.startsWith('ABL22_')&&x.endsWith('_SHORT')).sort())add(el('pair22'),'option',k.split('_')[1]);
el('arm22').onchange=el('pair22').onchange=draw22;draw22();
let rec=get('SHORT22'),pc=get('PACER22');
el('cut22').textContent=rec.cutoff_ms?'Початок перевірки UTC · '+new Date(rec.cutoff_ms).toISOString().slice(0,19)+' · '+rec.status:'Очікуємо журнал';
grid('short22',['Вибірка','Закриті','Плюсові','Середнє R'],[['Попередня',rec.previous],['Нова',rec.prospective],['Нова без перекриття 8 год',rec.spaced]].filter(x=>x[1]).map(([k,v])=>[k,v.n,v.wins,fmt(v.mean)]));
grid('fx22',['Пара / сесія','Сканів','Спред відомий','Медіана, піпси','×','Понад поріг','Новини','Основні причини'],Object.entries(get('FX22')).sort().map(([k,v])=>[k,v.n,v.measured,fmt(v.median_pips),fmt(v.median_ratio),v.over,v.news,Object.entries(v.reasons).map(([r,n])=>r+' '+n).join(', ')]));
el('api22').textContent=pc.interval_ms?'Публічні запити Bybit · інтервал '+pc.interval_ms+' мс · спрацювань захисту від запуску '+pc.limits:'';
const catalog=get('CATALOG23'),fxlist=catalog.symbols||[],names23={pullback:'Відкат',reversal:'Повернення',channel:'Пробій'};
const stamp23=x=>x?new Date(x).toISOString().slice(0,16).replace('T',' '):'—';
el('source23').textContent='Приватний знімок · час UTC · оновлюється на воркері. Завантажена копія статична.';
el('catalog23').textContent='Каталог Bybit V5 · '+(catalog.status||'очікування')+' · '+fxlist.length+' FX · '+(data.CATALOG23?.utc||'');
grid('symbols23',['FX','Остання M15 UTC','Сесія','Спред, б.п.','Свічок','Архів','Сигнали'],fxlist.map(sym=>{
 let o=get('FX23_'+sym),a=get('ARCH23_'+sym);
 return [sym,stamp23(o.asof),o.session,fmt(o.spread_bps),a.bars,a.error||(a.complete?'готовий':a.partial?'неповний':'збір'),o.error||(o.signals?Object.entries(o.signals).map(([k,v])=>names23[k]+(v===1?' LONG':' SHORT')).join(', ')||'немає':'очікування')]}));
function draw23(){
 let item=get('LAB23_'+el('instrument23').value);
 if(!item.models){el('choice23').textContent='Недостатньо історії';el('models23').replaceChildren();return}
 el('choice23').textContent=item.bars+' M15 · '+(item.market==='FX'&&item.bars<11000?'скорочена історія · ':'')+'контроль з '+stamp23(item.test_start)+' до '+stamp23(item.end)+' UTC · відбір за обома напрямами · '+(item.ranking.join(', ')||'жодна модель не пройшла');
 grid('models23',['Модель','Навчання R','Перевірка R','Контроль N','Контроль R','Витрати ×2 R','DD','DD95','Ризик мінуса %','Неоднозначні'],Object.entries(item.models).filter(([k])=>k.endsWith('/'+el('side23').value)).map(([k,m])=>[names23[k.split('/')[0]],fmt(m.train.mean),fmt(m.validation.mean),m.test.n,fmt(m.test.mean),fmt(m.test.stress),fmt(m.test.dd),fmt(m.dd95),fmt(m.loss_pct),m.test.ambiguous]))}
function choose23(){
 let menu=el('instrument23');menu.replaceChildren();
 let list=el('market23').value==='FX'?fxlist:Object.keys(data).filter(k=>k.startsWith('LAB23_')&&get(k).market==='CRYPTO').map(k=>k.slice(6)).sort();
 for(let sym of list)add(menu,'option',sym);draw23()}
el('market23').onchange=choose23;el('instrument23').onchange=el('side23').onchange=draw23;choose23();
</script></html>"""
