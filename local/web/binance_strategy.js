/* One code contract for local research and online Demo. No credentials in drafts. */
let bnStrategyTemplates=[];
async function bnLoadTemplates(){
 if(!bnStrategyTemplates.length)bnStrategyTemplates=(await api('/api/binance/strategy-templates',{})).templates;
 return bnStrategyTemplates;
}
function bnCodeRestore(key){try{return JSON.parse(localStorage.getItem(key)||'null')}catch(e){return null}}
function bnCodePersist(key,value){try{localStorage.setItem(key,JSON.stringify(value))}catch(e){}}
function bnCodePanel(prefix,v){
 const source=v.strategy_code??bnStrategyTemplates.find(t=>t.id==='ai_grid')?.code??'';
 return `<section class="wide"><h3>自由代码策略</h3><div class="toolbar"><label>载入示例 <select id="${prefix}-template">${bnStrategyTemplates.map(t=>`<option value="${esc(t.id)}">${esc(t.title)}</option>`).join('')}</select></label><button type="button" id="${prefix}-load-code" class="secondary">替换为所选示例</button><button type="button" id="${prefix}-download-code" class="secondary">下载策略代码</button></div>
 <label for="${prefix}-code">Python策略 · on_bar(context, state)</label><textarea id="${prefix}-code" name="strategy_code" spellcheck="false" wrap="off" style="width:100%;min-height:380px;font:13px/1.6 Consolas,monospace;tab-size:4">${esc(source)}</textarea>
 <label for="history_bars">提供给策略的历史窗口 / 完整K线根数</label><input id="history_bars" name="history_bars" type="number" min="32" max="1000" value="${esc(v.history_bars||256)}">
 <p>代码和表单自动保存到本浏览器；每次运行另存不可修改的策略快照。只运行你理解的代码。</p>
 <details><summary>策略接口与可用功能</summary><p>返回 {target, state, reason, metrics}。target 为最大名义敞口的比例：1做多、-1做空、0清仓、None维持现有数量。策略不能突破引擎预算。state须为可保存的JSON字典，恢复会话会继续使用它。</p><p>context包含bars（已完成OHLCV）、equity、wallet、position_qty、max_notional、fee_rate、slippage_bps。本地在下一根开盘撮合；在线在完成K线后按市价提交。</p><p>支持赋值、if、for、函数、切片、列表推导及限定NumPy计算：array/diff/log/exp/sqrt/mean/std/maximum/clip/rint/eye/linalg.solve。循环最多1000项，矩阵求解最大16维。仅允许import numpy as np；不支持文件、网络、任意依赖包或原生BaseStrategy类。AI示例为滚动岭回归，不是已认证盈利模型。</p></details></section>`;
}
function bnCodeBind(prefix,capture){
 $(`#${prefix}-load-code`).onclick=()=>{const t=bnStrategyTemplates.find(t=>t.id===$(`#${prefix}-template`).value);if(t){$(`#${prefix}-code`).value=t.code;capture()}};
 $(`#${prefix}-download-code`).onclick=()=>{const blob=new Blob([$(`#${prefix}-code`).value],{type:'text/x-python;charset=utf-8'}),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='binance_strategy.py';a.click();URL.revokeObjectURL(url)};
 $(`#${prefix}-code`).onkeydown=e=>{if(e.key==='Tab'){e.preventDefault();const editor=e.target;editor.setRangeText('    ',editor.selectionStart,editor.selectionEnd,'end');capture()}};
}
