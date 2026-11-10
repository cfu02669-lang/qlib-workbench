const assert=require('node:assert/strict');
const charts=require('./chart_interaction.js');
let cases=0;
for(const total of [0,1,3,5,22,49,241,500,5000]){
  for(const start of [-100,0,10,total-1,total+10])for(const count of [1,5,20,241,total+10]){
    const view=charts.windowFor(total,start,count);
    assert(view.start>=0&&view.count>=0&&view.start+view.count<=total);
    if(total){assert(view.count>=Math.min(total,5));assert(view.count<=total)}
    for(const ratio of [-1,0,.2,.5,.99,1,2]){
      const index=charts.nearestIndex(view,total,ratio);
      assert(total?index>=view.start&&index<view.start+view.count:index===-1);
      const next=charts.zoomWindow(view,total,.8,ratio);
      assert(next.start>=0&&next.start+next.count<=total);
      assert(next.count<=view.count);
      const expanded=charts.zoomWindow(view,total,1.25,ratio);
      assert(expanded.count>=view.count&&expanded.start+expanded.count<=total);
      cases++;
    }
    const left=charts.panWindow(view,total,-100000),right=charts.panWindow(view,total,100000);
    assert.equal(left.start,0);assert.equal(right.start,total-view.count);
    assert.equal(left.count,view.count);assert.equal(right.count,view.count);
  }
}
const centered=charts.zoomWindow({start:50,count:100},500,.5,.4);
assert.equal(centered.start,70);assert.equal(centered.count,50);
assert.equal(charts.nearestIndex(centered,500,.4),90);
console.log(`PASS: ${cases} viewport/zoom/pan/selection cases; pointer anchor preserved`);
// Exercise actual chart event handlers, including animation-frame coalescing.
let queue=new Map(),nextFrame=0;
global.requestAnimationFrame=callback=>{const id=++nextFrame;queue.set(id,callback);return id};
global.cancelAnimationFrame=id=>queue.delete(id);
const flush=()=>{const callbacks=[...queue.values()];queue.clear();callbacks.forEach(fn=>fn())};
const noop=()=>{};
const fakeClass={add:noop,remove:noop};
const svg={dataset:{},classList:fakeClass,listeners:{},setAttribute:noop,
  getBoundingClientRect:()=>({left:0,width:900}),focus:noop,setPointerCapture:noop,
  hasPointerCapture:()=>false,releasePointerCapture:noop,
  addEventListener(name,fn){this.listeners[name]=fn},
  querySelectorAll:()=>[{setAttribute:noop}]};
const range={textContent:''},readout={textContent:''};
const buttons=['in','out','left','right','all'].map(action=>({dataset:{chartAction:action}}));
const host={classList:fakeClass,querySelector:selector=>selector==='svg'?svg:selector==='.pt-chart-range'?range:readout,querySelectorAll:()=>buttons};
const rows=Array.from({length:241},(_,i)=>({datetime:'bar-'+String(i).padStart(3,'0'),open:10+i,high:12+i,low:9+i,close:11+i}));
const followed=[];
const controller=charts.mount(host,{key:'event-test',rows,panes:[{type:'candles',candles:rows}],onHover:(row,index)=>followed.push({row,index})});
const pointerAt=index=>({clientX:58+(index+.5)*744/241});
svg.listeners.pointermove(pointerAt(3));svg.listeners.pointermove(pointerAt(17));
assert.equal(followed.length,0);flush();assert.equal(followed.length,1);
assert.equal(followed[0].index,17);assert.equal(svg.dataset.selectedTime,rows[17].datetime);
let prevented=false;
svg.listeners.wheel({...pointerAt(17),deltaY:-120,preventDefault(){prevented=true}});
assert(prevented);assert.equal(controller.getView().count,193);assert.equal(svg.dataset.selectedTime,rows[Number(svg.dataset.selectedIndex)].datetime);
const beforeDrag=controller.getView();
svg.listeners.pointerdown({button:0,clientX:500,pointerId:1});
svg.listeners.pointermove({clientX:350});
svg.listeners.pointerup({clientX:350,pointerId:1});
assert(controller.getView().start>beforeDrag.start);assert.equal(controller.getView().count,beforeDrag.count);
const beforeArrow=Number(svg.dataset.selectedIndex);
svg.listeners.keydown({key:'ArrowRight',preventDefault:noop});
assert.equal(Number(svg.dataset.selectedIndex),beforeArrow+1);
assert.equal(followed.at(-1).row.datetime,svg.dataset.selectedTime);
buttons.find(button=>button.dataset.chartAction==='all').onclick();assert.equal(controller.getView().count,241);
controller.zoom(.1);controller.revealIndex(240,false);assert(controller.getView().start+controller.getView().count>240);assert.equal(Number(svg.dataset.selectedIndex),240);
const beforeLeave=followed.length;svg.listeners.pointermove(pointerAt(5));svg.listeners.pointerleave();flush();assert.equal(followed.length,beforeLeave);
const notifications=followed.length;svg.listeners.pointermove(pointerAt(50));controller.destroy();flush();assert.equal(followed.length,notifications);
console.log('PASS: real pointermove, wheel, drag, keyboard, reset, callback linkage and stale-frame cancellation');
