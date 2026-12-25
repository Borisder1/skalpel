'use strict';
const $=id=>document.getElementById(id), put=(id,t)=>$(id).textContent=t;
const fmt=(x,n=3)=>Number.isFinite(x)?Number(x.toFixed(n)).toString():'—';
const price=x=>fmt(x,Math.abs(x)<.01?10:Math.abs(x)<10?6:4);
const date=x=>new Date(x).toISOString().slice(0,16).replace('T',' ');
const names={reversal:'Повернення',channel:'Пробій',pullback:'Відкат',up:'Зростання',down:'Зниження',thin:'Низький обсяг',shock:'Шок',range:'Діапазон',flat:'Без руху'};
let catalog={},ecb={},tf='1h',view=null,seq=0,timer,fee=null;
function add(node,tag,text){const child=document.createElement(tag);child.textContent=text;node.append(child);return child}
function table(id,labels,rows){
 const host=$(id);host.replaceChildren();
 if(!rows.length){add(host,'p','Поки немає записів');return}
 let t=add(host,'table',''),head=add(t,'tr','');
 labels.forEach(k=>add(head,'th',k));
 for(let vals of rows){let r=add(t,'tr','');vals.forEach(v=>{let cell=add(r,'td',v??'—');if(v==='LONG'||v==='SHORT')cell.className=v==='LONG'?'up':'down'})}
}
async function api(url,body){
 const r=await fetch(url,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{cache:'no-store'});
 if(r.status===401){$('desk').hidden=$('logout').hidden=true;$('login').hidden=false;clearInterval(timer)}
 if(!r.ok)throw Error(String(r.status));
 return r.status===204?null:r.json()
}
function draw(xpos){
 const canvas=$('plot'),w=canvas.clientWidth,h=canvas.clientHeight;if(!w||!h)return;
 const scale=Math.min(2,window.devicePixelRatio||1);canvas.width=w*scale;canvas.height=h*scale;
 const ctx=canvas.getContext('2d');ctx.scale(scale,scale);if(!view)return;
 let count=Math.min(w<520?56:105,view.rows.length),offset=view.rows.length-count,rows=view.rows.slice(offset);
 let low=Math.min(...rows.map(r=>r[3])),high=Math.max(...rows.map(r=>r[2]));
 const padding=(high-low||high*.001)*.1;low-=padding;high+=padding;
 const width=w-80,step=width/count,x=i=>(i+.5)*step,y=v=>12+(high-v)/(high-low)*(h-39);
 function line(a,b,c,d,color){ctx.strokeStyle=color;ctx.beginPath();ctx.moveTo(a,b);ctx.lineTo(c,d);ctx.stroke()}
 ctx.font='11px monospace';ctx.fillStyle='#98afc4';
 for(let i=0;i<6;i++){let v=low+(high-low)*i/5;line(0,y(v),width,y(v),'#23394b');ctx.fillText(price(v),width+5,y(v)+3)}
 for(let i=0;i<count;i+=Math.ceil(count/(w>500?5:3)))ctx.fillText(date(rows[i][0]).slice(5,16),x(i),h-6);
 rows.forEach(([t,o,hi,lo,c],i)=>{
  let color=c>=o?'#59ddbe':'#ff887e';
  if(view.line){if(i)line(x(i-1),y(rows[i-1][4]),x(i),y(c),'#59ddbe');return}
  line(x(i),y(hi),x(i),y(lo),color);ctx.fillStyle=color;
  ctx.fillRect(x(i)-step*.32,y(Math.max(o,c)),Math.max(1,step*.64),Math.max(1,Math.abs(y(o)-y(c))))
 });
 if(!view.line){
  ctx.setLineDash([5,4]);
  for(let level of [view.context.low,view.context.high])if(level>=low&&level<=high)line(0,y(level),width,y(level),'#d0ac68');
  ctx.setLineDash([]);
  for(let m of view.markers){let i=m.i-offset;if(i<0)continue;ctx.fillStyle=m.side===1?'#6affe1':'#ffa499';ctx.fillText(m.side===1?'▲':'▼',x(i)-4,y(rows[i][m.side===1?3:2])+m.side*12)}
 }
 let i=Number.isFinite(xpos)?Math.min(count-1,Math.max(0,Math.floor(xpos/step))):count-1;
 if(Number.isFinite(xpos))line(x(i),5,x(i),h-25,'#819bb4');
 let [t,o,hi,lo,c]=rows[i];put('info',date(t)+(view.line?' · '+price(c):'   O '+price(o)+'   H '+price(hi)+'   L '+price(lo)+'   C '+price(c)))
}
$('plot').onpointermove=e=>draw(e.offsetX);$('plot').onpointerleave=()=>draw();window.onresize=()=>draw();
function metric(k,v){let a=add($('metrics'),'div','');add(a,'span',k);add(a,'b',v)}
function reset(){$('matrix').replaceChildren();view=null;draw();$('metrics').replaceChildren();$('signals').replaceChildren();for(let id of ['info','quote','signal','cost','legend','warn'])put(id,'')}
async function show(){
 const current=++seq,sym=$('symbol').value.trim().toUpperCase(),market=$('market').value;
 reset();put('name',sym);put('status','Завантаження…');
 try{
  if(market==='ECB'){
   if(!Object.hasOwn(ecb,sym))throw Error();
   view={line:true,rows:ecb[sym].map(([t,c])=>[t,c,c,c,c])};
   put('status','ЄЦБ · '+date(view.rows.at(-1)[0]).slice(0,10));put('legend','Денний довідковий крос-курс через EUR. Без торгових сигналів.');
   put('quote',price(view.rows.at(-1)[4]));metric('Днів',view.rows.length);draw();return
  }
  if(catalog[sym]!==market)throw Error();
  const query='?symbol='+encodeURIComponent(sym),d=await api('/api/chart'+query+'&tf='+tf);
  if(current!==seq)return;
  view=d;draw();let f=d.context,last=d.rows.at(-1);
  put('name',sym+' · '+tf);put('quote',price(last[4]));
  put('status','Bybit · закрито '+date(last[0]+d.step)+' UTC');
  put('legend','▲ LONG　▼ SHORT　 ·　 пунктир — межі попередніх 24 свічок');
  metric('Режим',names[f.regime]);metric('ATR 14',price(f.atr));metric('Обсяг / середній',fmt(f.rv,2)+'×');
  const recent=d.markers.filter(m=>m.i===d.rows.length-1);
  put('signal',recent.map(m=>names[m.rule]+' '+(m.side===1?'LONG':'SHORT')).join(' · ')||'На останній закритій свічці сигналу немає');
  table('signals',['Закриття','Модель','Бік','Ціна','Стоп','TP1','TP2','TP3'],d.markers.slice(-12).reverse().map(m=>[date(d.rows[m.i][0]+d.step),names[m.rule],m.side===1?'LONG':'SHORT',price(m.price),price(m.stop),...m.targets.map(price)]));
  try{
   let z=await api('/api/flow'+query);if(current!==seq)return;
   metric('Спред, б.п.',fmt(z.spread));metric('Funding, б.п.',fmt(z.funding));
   metric('Потік покупців − продавців',z.flow?fmt(100*z.flow.delta,1)+'%':'—');
   let rate=market==='CRYPTO'&&fee?.n?fee.bps:5.5;
   put('cost','Спред + дві комісії ≈ '+fmt(z.spread+2*rate,2)+' б.п. '+(market==='CRYPTO'&&fee?.n?'Комісію оцінено з Demo.':'Комісія умовна.')+' Без прослизання та funding. Потік за останні 5 хв, до 100 виконань. Кількість '+(z.flow?.n??0)+'.')
  }catch{if(current===seq)put('cost','Дані про витрати тимчасово недоступні.')}
 }catch{if(current===seq){put('status','Дані недоступні');put('warn','Перевір інструмент або повтори запит пізніше. Незакриті й застарілі свічки відкидаються.')}}
}
async function choose(){
 const m=$('market').value,token=++seq;
 $('mtf').hidden=m==='ECB';$('times').hidden=m==='ECB';$('times').style.display=m==='ECB'?'none':'flex';
 try{
  if(m==='ECB'&&!Object.keys(ecb).length)ecb=await api('/api/ecb');
  if(m!=='ECB'&&!Object.keys(catalog).length)catalog=await api('/api/catalog');
  if(token!==seq)return;
  const list=m==='ECB'?Object.keys(ecb):Object.keys(catalog).filter(k=>catalog[k]===m);
  list.sort();$('pairs').replaceChildren();for(let k of list)add($('pairs'),'option',k).value=k;
  let def={CRYPTO:'BTCUSDT',FX:'EURUSDUSDT',ECB:'EURPLN'}[m];
  $('symbol').value=list.includes(def)?def:list[0]||'';await show()
 }catch{if(token===seq){reset();put('name','Каталог');put('status','Джерело недоступне. Натисни «Оновити».')}}
}
$('mtf').onclick=async()=>{
 if(!view||view.line)return;
 const token=seq,sym=view.symbol,out=[];
 $('mtf').disabled=true;
 try{
  for(const period of ['5m','15m','1h','4h','1d']){
   let row=[period,'—','—','—'];
   try{
    let d=await api('/api/chart?symbol='+encodeURIComponent(sym)+'&tf='+period);
    row=[period,date(d.rows.at(-1)[0]+d.step),names[d.context.regime],Object.entries(d.context.signals).map(([k,v])=>names[k]+(v>0?' LONG':' SHORT')).join(', ')||'немає']
   }catch{}
   if(token!==seq)return;
   out.push(row);table('matrix',['ТФ','Закриття UTC','Режим','Сигнал'],out)
  }
 }finally{$('mtf').disabled=false}
};
function radar(d){
 let mode=$('filter').value;
 let list=Object.entries(d?.items||{});
 put('radarTime',d?'Символів у знімку '+list.length+' · закриття '+date(d.end)+' UTC. Дослідницькі правила, без ордерів.':'Онови через /v24 у Telegram');
 table('radar',['Пара','Режим','Обсяг ×','Модель'],list.filter(([k,v])=>mode==='all'||(mode==='signals'?Object.keys(v.signals).length:Object.values(v.signals).includes(Number(mode)))).map(([k,v])=>[k,names[v.regime],fmt(v.rv),Object.entries(v.signals).map(([a,b])=>names[a]+(b>0?' LONG':' SHORT')).join(', ')||'—']))
}
async function report(){
 const d=await api('/api/report');
 radar(d.screen);$('filter').onchange=()=>radar(d.screen);
 if(!d.utc){$('results').replaceChildren();fee=null;put('summary','Надішли /v24 у приватний чат бота, потім натисни «Перечитати звіт». Після сну сервісу звіт потрібно завантажити знову.');return}
 fee=d.fee;let labs=Object.entries(d.research);
 put('summary',date(d.utc)+' UTC · '+labs.length+' інструментів · '+labs.reduce((s,[k,x])=>s+x.grid,0)+' варіантів · автоматичний допуск до ордерів вимкнено');
 table('results',['Пара','Свічок','Достатньо даних','Відібрано','Переможець','Контроль N','R / вхід','DD95 R','Стан'],labs.map(([k,x])=>[k,x.bars,x.enough,x.passed,x.winner?names[x.winner[0]]+' '+(x.winner[1]===1?'LONG':'SHORT')+' · '+x.winner.slice(2).join('/'):'—',x.test?.n,fmt(x.test?.mean),fmt(x.mc?.dd95),x.status]))
}
async function init(){
 try{await report()}catch{return}
 $('login').hidden=true;$('desk').hidden=$('logout').hidden=false;
 clearInterval(timer);timer=setInterval(()=>{if(!document.hidden&&$('market').value!=='ECB'&&view)show()},90000);
 await choose()
}
for(let t of ['5m','15m','1h','4h','1d']){
 let b=add($('times'),'button',t);b.classList.toggle('active',tf===t);b.onclick=()=>{tf=t;for(let btn of $('times').children)btn.classList.toggle('active',btn===b);show()}
}
$('form').onsubmit=async e=>{e.preventDefault();try{await api('/login',{code:$('code').value});$('code').value='';await init()}catch(e){put('error',e.message==='429'?'Повтори через хвилину.':'Не вдалося увійти. Перевір код.')}};
$('logout').onclick=async()=>{await api('/logout',{});location.reload()};
$('reload').onclick=()=>report().catch(()=>put('summary','Звіт недоступний'));
$('market').onchange=choose;$('show').onclick=show;$('symbol').onkeydown=e=>{if(e.key==='Enter')show()};
$('refresh').onclick=()=>view?show():choose();
init();
