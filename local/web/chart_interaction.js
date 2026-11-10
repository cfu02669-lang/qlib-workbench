/* Local SVG financial charts: one shared time viewport for all panes. */
(function(root){
  'use strict';
  const memory=new Map(),clamp=(x,a,b)=>Math.max(a,Math.min(b,x));
  const valid=x=>typeof x==='number'&&Number.isFinite(x);
  const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fmt=x=>valid(x)?x.toLocaleString('zh-CN',{maximumFractionDigits:4}):'—';
  function windowFor(total,start=0,count=total){
    total=Math.max(0,Math.trunc(total));
    if(!total)return {start:0,count:0};
    count=clamp(Math.round(count),Math.min(5,total),total);
    return {start:clamp(Math.round(start),0,total-count),count};
  }
  function zoomWindow(view,total,factor,ratio=.5){
    if(!total)return windowFor(0);
    ratio=clamp(ratio,0,1);
    const count=clamp(Math.round(view.count*factor),Math.min(5,total),total);
    return windowFor(total,view.start+ratio*view.count-ratio*count,count);
  }
  function panWindow(view,total,delta){return windowFor(total,view.start+Math.round(delta),view.count)}
  function nearestIndex(view,total,ratio){return total?clamp(view.start+Math.floor(clamp(ratio,0,.999999)*view.count),0,total-1):-1}
  function mount(host,options){
    if(host._ptChart)host._ptChart.destroy();
    const rows=options.rows||[],total=rows.length,key=options.key;
    let view=windowFor(total,...(memory.has(key)?[memory.get(key).start,memory.get(key).count]:[0,Math.min(total,500)]));
    let selected=-1,drag=null,frame=0,pending=-1,dead=false,suppressClick=false,layout=[];
    const W=900,L=58,R=98,plotWidth=W-L-R;
    const panes=options.panes||[],height=panes.reduce((sum,p)=>sum+(p.height||130)+26,26)+24;
    host.classList.add('pt-interactive-chart');
    host.innerHTML=`<div class="pt-chart-tools"><button type="button" data-chart-action="in" aria-label="放大K线">＋ 放大</button><button type="button" data-chart-action="out" aria-label="缩小K线">− 缩小</button><button type="button" data-chart-action="left" aria-label="向前平移K线">←</button><button type="button" data-chart-action="right" aria-label="向后平移K线">→</button><button type="button" data-chart-action="all">全部 / 重置</button><span class="pt-chart-range" aria-live="polite"></span></div><div class="pt-chart-readout" aria-live="off">移动鼠标查看K线及引擎记录 · 滚轮缩放，拖动平移，左右键逐根查看</div><svg tabindex="0" role="img" aria-label="${esc(options.label||'可缩放回测K线图')}" viewBox="0 0 ${W} ${height}"></svg>`;
    const svg=host.querySelector('svg'),range=host.querySelector('.pt-chart-range'),readout=host.querySelector('.pt-chart-readout');
    const label=i=>String(rows[i]?.datetime||'').replace('T',' ').slice(0,options.minute?16:10);
    const X=i=>L+(i-view.start+.5)*plotWidth/Math.max(1,view.count);
    function save(){if(key){memory.delete(key);memory.set(key,{...view});if(memory.size>40)memory.delete(memory.keys().next().value)}}
    function draw(){
      if(dead)return;
      save();let content='',top=14;layout=[];
      const end=view.start+view.count,width=Math.max(1,Math.min(15,plotWidth/Math.max(1,view.count)*.68));
      for(const pane of panes){
        const h=pane.height||130,ys=top+23,ye=top+h;
        const series=pane.series||[],candles=pane.candles||[];let values=[];
        if(pane.type==='candles'){
          for(let i=view.start;i<end;i++){const c=candles[i];if(c&&['open','high','low','close'].every(k=>valid(c[k])&&c[k]>0))values.push(c.low,c.high)}
        }else for(const s of series)values.push(...s.values.slice(view.start,end).filter(valid));
        if(pane.type==='bars')values.push(0);
        let lo=values.length?Math.min(...values):0,hi=values.length?Math.max(...values):1;
        if(hi===lo){const pad=Math.max(Math.abs(hi)*.005,.001);lo-=pad;hi+=pad}
        const pad=(hi-lo)*.08;lo-=pad;hi+=pad;
        const Y=v=>ys+(hi-v)/(hi-lo)*(ye-ys);
        layout.push({pane,Y,top,ys,ye});
        content+=`<text x="${L}" y="${top+12}" class="pt-svg-title">${esc(pane.label||'')}</text>`;
        const ticks=h<65?2:3;
        for(let j=0;j<ticks;j++){
          const value=lo+(hi-lo)*j/(ticks-1),y=Y(value);
          content+=`<line x1="${L}" x2="${W-R}" y1="${y}" y2="${y}" class="pt-gridline"/><text x="${W-R+8}" y="${y+4}" class="pt-axis-label">${esc(pane.percent?(value*100).toFixed(2)+'%':fmt(value))}</text>`;
        }
        if(pane.type==='candles'){
          for(let i=view.start;i<end;i++){
            const c=candles[i];if(!c||!['open','high','low','close'].every(k=>valid(c[k])&&c[k]>0))continue;
            const x=X(i),color=c.close>=c.open?'#fa6672':'#27c9bc';
            content+=`<g data-chart-candle="${i}"><line x1="${x}" x2="${x}" y1="${Y(c.high)}" y2="${Y(c.low)}" stroke="${color}"/><rect x="${x-width/2}" width="${width}" y="${Math.min(Y(c.open),Y(c.close))}" height="${Math.max(1,Math.abs(Y(c.open)-Y(c.close)))}" fill="${color}"/></g>`;
          }
        }else if(pane.type==='bars'){
          const s=series[0];if(s)for(let i=view.start;i<end;i++){const v=s.values[i];if(!valid(v))continue;content+=`<rect x="${X(i)-width/2}" width="${width}" y="${Math.min(Y(0),Y(v))}" height="${Math.max(1,Math.abs(Y(v)-Y(0)))}" fill="${v>=0?'#da6572':'#27c9bc'}"/>`}
        }else for(const s of series){
          let path='',joined=false;
          for(let i=view.start;i<end;i++){const v=s.values[i];if(!valid(v)){joined=false;continue}path+=`${joined?'L':'M'}${X(i)},${Y(v)} `;joined=true}
          content+=`<path d="${path}" fill="none" stroke="${s.color||'#f2ca55'}" stroke-width="1.7"/>`;
        }
        for(const m of pane.markers||[]){
          if(m.index<view.start||m.index>=end)continue;
          const value=pane.type==='candles'?candles[m.index]?.[m.side==='buy'?'low':'high']:series[0]?.values[m.index];
          if(!valid(value))continue;
          const x=X(m.index),y=Y(value),buy=m.side==='buy';
          content+=`<circle cx="${x}" cy="${y}" r="4" fill="${buy?'#ff626e':'#20cfa6'}"><title>${esc(label(m.index))} ${buy?'买入':'卖出'}</title></circle>`;
        }
        content+=`<line class="pt-chart-crosshair" x1="0" x2="0" y1="${ys}" y2="${ye}" visibility="hidden"/>`;
        top+=h+26;
      }
      if(total)content+=`<text x="${L}" y="${height-9}" class="pt-axis-label">${esc(label(view.start))}</text><text x="${W-R}" y="${height-9}" text-anchor="end" class="pt-axis-label">${esc(label(end-1))}</text>`;
      svg.innerHTML=content;
      svg.dataset.viewStart=view.start;svg.dataset.viewCount=view.count;svg.dataset.total=total;
      range.textContent=total?`${label(view.start)} — ${label(end-1)} · ${view.count}/${total}根`:'无记录';
      updateCrosshair();
    }
    function updateCrosshair(){
      const visible=selected>=view.start&&selected<view.start+view.count;
      svg.dataset.selectedIndex=selected;svg.dataset.selectedTime=rows[selected]?.datetime||'';
      svg.querySelectorAll('.pt-chart-crosshair').forEach(line=>{line.setAttribute('visibility',visible?'visible':'hidden');if(visible){line.setAttribute('x1',X(selected));line.setAttribute('x2',X(selected))}});
    }
    function selectIndex(index,notify=true){
      if(dead||!total||index<0)return;
      index=clamp(index,0,total-1);const changed=index!==selected;selected=index;updateCrosshair();
      const candle=panes.find(p=>p.type==='candles')?.candles[index];
      const numbers=candle?` · 开 ${fmt(candle.open)} 高 ${fmt(candle.high)} 低 ${fmt(candle.low)} 收 ${fmt(candle.close)}`:'';
      readout.textContent=label(index)+numbers+(options.readout?options.readout(rows[index],index):'');
      if(changed&&notify)options.onHover?.(rows[index],index);
    }
    function ratioAt(event){const box=svg.getBoundingClientRect();return clamp(((event.clientX-box.left)/box.width*W-L)/plotWidth,0,1)}
    function queue(index){pending=index;if(!frame)frame=requestAnimationFrame(()=>{frame=0;selectIndex(pending)})}
    function cancelPending(){if(frame)cancelAnimationFrame(frame);frame=0;pending=-1}
    function setView(next){cancelPending();view=next;draw()}
    function zoom(factor,ratio=.5){setView(zoomWindow(view,total,factor,ratio))}
    function pan(delta){setView(panWindow(view,total,delta))}
    svg.addEventListener('wheel',event=>{
      if(!total||!event.deltaY)return;event.preventDefault();
      const ratio=ratioAt(event);zoom(event.deltaY<0?.8:1.25,ratio);selectIndex(nearestIndex(view,total,ratio));
    },{passive:false});
    svg.addEventListener('pointerdown',event=>{
      if(event.button!==0)return;
      cancelPending();svg.focus({preventScroll:true});drag={x:event.clientX,view:{...view},width:svg.getBoundingClientRect().width*plotWidth/W};
      suppressClick=false;svg.setPointerCapture(event.pointerId);svg.classList.add('pt-dragging');
    });
    svg.addEventListener('pointermove',event=>{
      if(drag){const dx=event.clientX-drag.x;if(Math.abs(dx)>3)suppressClick=true;setView(panWindow(drag.view,total,-dx/drag.width*drag.view.count))}
      else queue(nearestIndex(view,total,ratioAt(event)));
    });
    svg.addEventListener('pointerup',event=>{
      drag=null;svg.classList.remove('pt-dragging');if(svg.hasPointerCapture(event.pointerId))svg.releasePointerCapture(event.pointerId);
      selectIndex(nearestIndex(view,total,ratioAt(event)));
    });
    svg.addEventListener('pointerleave',()=>{if(!drag)cancelPending()});
    svg.addEventListener('pointercancel',()=>{drag=null;svg.classList.remove('pt-dragging')});
    svg.addEventListener('click',()=>{if(!suppressClick&&selected>=0)options.onClick?.(rows[selected],selected);suppressClick=false});
    svg.addEventListener('dblclick',()=>setView(windowFor(total)));
    svg.addEventListener('keydown',event=>{
      if(['+','=','-','0','ArrowLeft','ArrowRight','Home','End'].includes(event.key))event.preventDefault();else return;
      if(event.key==='+'||event.key==='=')zoom(.8);
      else if(event.key==='-')zoom(1.25);
      else if(event.key==='0')setView(windowFor(total));
      else if(event.shiftKey&&(event.key==='ArrowLeft'||event.key==='ArrowRight'))pan((event.key==='ArrowLeft'?-1:1)*Math.max(1,Math.round(view.count*.2)));
      else{
        const index=event.key==='Home'?0:event.key==='End'?total-1:clamp((selected<0?view.start:selected)+(event.key==='ArrowLeft'?-1:1),0,total-1);
        if(index<view.start||index>=view.start+view.count)setView(windowFor(total,index-Math.floor(view.count/2),view.count));
        selectIndex(index);
      }
    });
    host.querySelectorAll('[data-chart-action]').forEach(button=>button.onclick=()=>{
      const action=button.dataset.chartAction;
      if(action==='in')zoom(.8);else if(action==='out')zoom(1.25);else if(action==='all')setView(windowFor(total));else pan((action==='left'?-1:1)*Math.max(1,Math.round(view.count*.25)));
    });
    const controller={selectIndex,revealIndex(index,notify=true){cancelPending();if(index<view.start||index>=view.start+view.count)setView(windowFor(total,index-Math.floor(view.count/2),view.count));selectIndex(index,notify)},zoom,pan,reset:()=>setView(windowFor(total)),getView:()=>({...view}),destroy(){dead=true;if(frame)cancelAnimationFrame(frame);save()}};
    host._ptChart=controller;draw();return controller;
  }
  const api={windowFor,zoomWindow,panWindow,nearestIndex,mount};
  if(typeof module!=='undefined'&&module.exports)module.exports=api;else root.PTChart=api;
})(globalThis);
