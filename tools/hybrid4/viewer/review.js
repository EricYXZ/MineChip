'use strict';
const $ = id => document.getElementById(id);
const db = JSON.parse($('data').textContent);
const escapeText = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const missing = '无数据';
const fmt = (v, digits=0) => v == null ? missing : v.toLocaleString('en-US',{minimumFractionDigits:digits,maximumFractionDigits:digits});
const pct = v => v == null ? missing : fmt(v*100,2)+'%';
const options = items => items.map(([value,label]) => '<option value="'+escapeText(value)+'">'+escapeText(label)+'</option>').join('');
const tx = v => '<span class="small">'+escapeText(v)+'</span>';
const modeNames = {finished:'成品与 Weave 3',reference:'裸片与 Weave 3',packaging:'成品与裸片',meter:'成品与裸片'};
const viewNames = {oblique:'斜向正交',plan:'俯视',elevation:'正视',side:'右视'};
const kinds = {input:'输入',output:'输出',clock:'时钟',run:'运行'};
const compass = {north:'北',south:'南',east:'东',west:'西'};
const results = {PASS:'通过',CLOSED:'双轮闭合',PROVED:'证明通过',REDESIGN:'重设计',FAIL:'失败',FAILED:'未完成',REJECT:'淘汰',INVALID:'作废',DEFER:'暂缓',SCREENED:'局部通过',MEASURED:'已测量',REPLAYED:'已重放',HISTORY:'历史记录',ANALYSIS:'分析',CUT_PROVED:'逻辑割已证'};
const gates = {same_core:'同芯核',repeatable:'活动可复现',skew_free:'零时钟偏斜',same_clock:'板钟不变',gt_per_s_not_slower:'封装 GT/s 不下降',package_verified:'封装完整性',all_pairs_faster:'相邻四对全胜',gain_above_observed_jitter:'增益高于同板波动',fewer_blocks:'功能方块减少',fewer_calls:'邻居调用减少',period_nonincreasing:'时钟周期不增',chunk_target:'区块上限',block_target:'方块上限',volume_target:'体积上限',period_target:'周期上限',calls_target:'调用上限',hz_target:'最低频率',forwarding_target:'实物转发占比',balanced:'跨层均衡与离群'};
const stageNames = {'alu-8':'M1 · 8 位 ALU','alu-32':'M1 · 32 位 ALU',ram:'M2 · RAM','rf-prior':'M2 · 早期双读 RF',rf:'M2 · 双读 RF',rom:'M2 · 热刷写 ROM',bridge:'M3 · 同步桥'};
const state = {page:'measures',board:0,mode:'',view:'oblique',logs:'all',search:'',filter:'all',order:'name',ascending:true};
const current = () => db.boards[state.board];
const trial = () => current().trials[state.mode];
const cpuBatch = r => (r.current?'本期':'历史')+' · '+r.kit+'/'+r.name;
const names = () => ['packaging','meter'].includes(state.mode) ? ['Weave 4 裸片','Weave 4 成品'] : ['Weave 3',state.mode==='finished'?'Weave 4 成品':'Weave 4 裸片'];
function badge(v) {
  const color = ['REJECT','REDESIGN','FAIL','FAILED'].includes(v) ? 'negative' : ['PASS','CLOSED','PROVED'].includes(v) ? 'positive' : '';
  return '<span class="state '+color+'" title="'+escapeText(v)+'">'+escapeText(results[v]||v)+'</span>';
}
function delta(a,b,higher=true) {
  if(a==null||b==null||!a) return tx('不适用');
  const v=b/a-1, zero=Math.abs(v)<0.00005;
  const color=zero?'small':(v>0)===higher?'plus':'minus';
  return '<span class="'+color+'">'+(zero?'0.00%':(v>0?'+':'−')+pct(Math.abs(v)))+'</span>';
}
function table(headers, rows, text=[]) {
  const cell=(item,j,tag)=>'<'+tag+(text.includes(j)?' class="text"':'')+'>'+item+'</'+tag+'>';
  return '<div class="scroller" tabindex="0"><table><thead><tr>'+headers.map((v,i)=>cell(v,i,'th')).join('')+'</tr></thead><tbody>'+
    rows.map(row=>'<tr>'+row.map((v,i)=>cell(v,i,'td')).join('')+'</tr>').join('')+'</tbody></table></div>';
}
function article(title,content,aside='',wide=true) {
  return '<article class="'+(wide?'wide':'half')+'"><div class="cap"><h2>'+title+'</h2>'+aside+'</div>'+content+'</article>';
}
function caption(text) {return '<p class="footnote">'+text+'</p>'}
function metric(label,value,unit,desc,primary=false) {
  return '<div class="stat"><small>'+label+'</small><strong class="'+(primary?'primary':'')+'">'+value+' '+tx(unit)+'</strong><small>'+desc+'</small></div>';
}
const groups = clean => trial().attempts.filter(g=>!clean||g.valid);
function throughput(r) {return r.ticks*1e9/r.elapsed_ns}
function chart() {
  const selected=groups(true).flatMap(g=>g.rows);
  const values=selected.map(throughput);
  const max=Math.max(...values), p=10**Math.floor(Math.log10(max/4)), step=([1,2,2.5,5,10].find(x=>x*4*p>max)||10)*p;
  const end=4*step;
  const first=66, right=490, base=164, top=18;
  let svg='<svg class="chart" role="img" aria-label="有效的两组各四次实机 GT/s" viewBox="0 0 500 206">';
  for(let i=0;i<=4;i++) {
    const y=base-(base-top)*i/4;
    svg+='<path class="grid" d="M'+first+' '+y+'H'+right+'"/><text x="57" y="'+(y+4)+'" text-anchor="end">'+fmt(i*step)+'</text>';
  }
  selected.forEach((r,i)=>{
    const x=first+26+i*52+(i>3?8:0), h=(base-top)*values[i]/end;
    const hue=r.board==='B'?'#1d5fbf':'#8a8a8a';
    svg+='<rect x="'+(x-14)+'" y="'+(base-h)+'" width="28" height="'+h+'" fill="'+hue+'"><title>'+escapeText(r.take)+' · '+fmt(values[i],2)+' GT/s</title></rect>';
    svg+='<text x="'+x+'" y="181" text-anchor="middle">'+r.board+'</text>';
  });
  svg+='<text x="170" y="202" text-anchor="middle">ABBA</text><text x="386" y="202" text-anchor="middle">BAAB</text></svg>';
  const [a,b]=names();
  return svg+'<p class="legend"><span><i style="background:#8a8a8a"></i>A　'+a+'</span><span><i style="background:#1d5fbf"></i>B　'+b+'</span></p>';
}
function plate(small=false) {
  const record=current(), selected=record.views[state.view]||record.views.oblique;
  if(!selected) return '';
  const view=small?'oblique':state.view;
  const labels=['Weave 3','Weave 4 裸片','Weave 4 成品'];
  const cap=record.plates.map((d,i)=>'<div>'+labels[i]+'<small>'+fmt(d.blocks)+' 块</small></div>').join('');
  const switcher=small?'<button data-show="geometry">查看三视图</button>':'<select id="angle" aria-label="视图方向">'+options(Object.entries(viewNames))+'</select>';
  return article('实物投影','<button class="plate" data-enlarge="'+view+'" title="原始尺寸"><img src="'+record.views[view]+'" alt="同尺度的 Weave 3、Weave 4 裸片与开放封装"></button><div class="captions">'+cap+'</div>'+(!small?caption('所有实物使用相同相机尺度，每格 '+fmt(record.scale,3)+' 像素。图像来自双轮验收后的世界。'):''),switcher,!small);
}
function firmware() {
  const board=current(), pair=board.rom;
  if(!pair)return;
  let shape='package', edge=0, address=pair.package.trace[0][2];
  const switcher='<select id="romBoard" aria-label="存档形态">'+options([['package','开放封装'],['bare','裸片']])+'</select>';
  const slider='<div class="trace-seek"><button id="traceBack">上一拍</button>'+
    '<input type="range" id="traceEdge" min="0" max="39" value="0" step="1" aria-label="盲测采样序号">'+
    '<button id="traceNext">下一拍</button></div>';
  const files=board.product&&db.shipped?'guides/'+encodeURIComponent(board.product.file.slice(0,-4))+
    '/rom/'+encodeURIComponent(board.kit)+'/'+encodeURIComponent(board.name)+'/':'';
  const exportButton=files?'<a class="action" href="'+files+'contacts.csv" download>保存坐标表</a>':'';
  $('rom').innerHTML=article('40 拍盲测','<div id="traceHead" aria-live="polite"></div>'+slider+
    '<div id="traceRead"></div>'+caption('记录来自 Java 盲观察。取指字为采样时刻端口读到的值，执行阶段可能正在处理另一条指令。灯位按原始采集顺序显示。'),switcher)
    +article('程序存储区','<div id="romCoverage"></div><div id="romMap" aria-label="按地址选择"></div>'+
    caption('每格是一个字地址，右下角为 40 拍中的读取次数。下划线标记刷写过的字。选择地址可查看物料，时间轴仍保留当前采样。'))
    +article('可刷写接点','<div id="romWord"></div><div id="romSites"></div>'+
    caption('坐标来自签核世界。高、低参考共同编码四位强度。施工包保留原始程序，实际刷写还要按协议更新接收器，坐标表仅供核对。'),exportButton);
  function word(){
    const m=pair[shape];
    const chosen=m.sites.filter(row=>row[0]===address);
    const rows=chosen.map(([,bit,role,x,y,z,a,b])=>[
      role==='binary'?fmt(bit):fmt(bit+3)+'–'+fmt(bit),
      {hi:'高参考',lo:'低参考',binary:'二值'}[role],
      '<code>'+[x,y,z].join(', ')+'</code>',escapeText(a),escapeText(b),
      a===b?tx('保持'):'<span class="modified">已改写</span>'
    ]);
    $('romWord').innerHTML='<p>地址 '+fmt(address)+'　<code>'+escapeText(m.before[address])+' → '+escapeText(m.after[address])+'</code></p>';
    $('romSites').innerHTML=table(['位','用途','X, Y, Z','原始方块','刷写后','变化'],rows,[1,2,3,4]);
    $('romMap').querySelectorAll('button').forEach(el=>el.setAttribute('aria-pressed',String(Number(el.dataset.addr)===address)));
  }
  function read(){
    const m=pair[shape], [,gt,addr,opcode,lamps,flips]=m.trace[edge];
    address=addr;
    $('traceBack').disabled=edge===0;$('traceNext').disabled=edge===39;
    $('traceEdge').value=edge;
    $('traceHead').innerHTML='<div class="trace-label"><strong>第 '+(edge+1)+' / 40 拍</strong><span>采样 GT '+fmt(gt)+'</span></div>';
    $('traceRead').innerHTML='<div class="trace-values"><div>'+tx('字地址')+'<b>'+addr+'</b></div>'+
      '<div>'+tx('取指字')+'<b><code>'+escapeText(opcode)+'</code></b></div>'+
      '<div>'+tx('相邻样本的 Q 变化')+'<b>'+(flips==null?'首个样本':fmt(flips)+' 位')+'</b></div>'+
      '<div>'+tx('输出灯')+'<b><code>'+escapeText(lamps)+'</code></b></div></div>';
    word();
  }
  function map(){
    const m=pair[shape], visits=Array(m.depth).fill(0);
    for(const sample of m.trace)visits[sample[2]]++;
    $('romCoverage').innerHTML='<p>'+m.depth+' 字 × '+m.width+' 位，改写 '+fmt(m.words)+' 字、'+fmt(m.bits)+' 位、'+
      fmt(m.edits)+' 个物理接点。盲测实际读到 '+fmt(visits.filter(Boolean).length)+' 个地址。</p>';
    $('romMap').innerHTML=visits.map((v,i)=>'<button data-addr="'+i+'" class="'+
      (m.before[i]===m.after[i]?'':'was-edited')+'" aria-label="地址 '+i+'，读取 '+v+' 次">'+i+'<small>'+v+'</small></button>').join('');
    read();
  }
  $('romBoard').onchange=e=>{shape=e.target.value;map()};
  $('traceBack').onclick=()=>{edge=Math.max(0,edge-1);read()};
  $('traceNext').onclick=()=>{edge=Math.min(39,edge+1);read()};
  $('traceEdge').oninput=e=>{edge=Number(e.target.value);read()};
  $('romMap').onclick=e=>{const pick=e.target.closest('button[data-addr]');if(pick){address=Number(pick.dataset.addr);word()}};
  map();
}
function diagnostics() {
  const c=current(), d=c.devices;
  return article('封装核对','<dl>'+[
    ['接点与共面高度',fmt(c.contacts)+' 个 · Y='+fmt(c.y)],
    ['裸片 → 成品路径',fmt(d.bare.delay_rt)+' → '+fmt(d.package.delay_rt)+' RT'],
    ['框架方块',fmt(c.geometry.frame)],
    ['声明置换',fmt(c.identifiers)+' 个'],
    ['独立证明',fmt(d.package.checked_bits)+' 位'],
    ['重载轮数',fmt(d.package.loads)]
  ].map(([k,v])=>'<dt>'+k+'</dt><dd>'+v+'</dd>').join('')+'</dl><div class="foot"><button data-show="geometry">核对引脚与几何</button></div>',badge(d.package.status),false);
}
function generations() {
  const c=current();
  if(!c.history)return '';
  const prior=c.history.previous, ref=c.trials.reference.metrics, final=c.trials.finished.metrics;
  const data=[...prior,
    {label:'Weave 3 · 同批',...ref.A},
    {label:'Weave 4 · 裸片',...ref.B},
    {label:'Weave 4 · 成品',...final.B}];
  const fields=[['blocks','总方块数',0],['chunks','加载区块',0],['volume','包围盒体积',0],
    ['period_gt','板钟周期 · GT',0],['calls_per_cycle','每拍邻居调用',2],['hz','满载频率 · Hz',4]];
  const selector='<select id="eraMeasure" aria-label="五代指标">'+options(fields.map(([k,label])=>[k,label]))+'</select>';
  function plot() {
    const key=$('eraMeasure').value, [,_label,digits]=fields.find(f=>f[0]===key);
    const maximum=Math.max(...data.map(row=>row[key]||0));
    $('eraPlot').innerHTML=data.map((row,i)=>{
      const value=row[key],width=Math.max(0,Math.min(100,(value||0)/maximum*100));
      return '<div class="era-row '+(i>=5?'current':i===4?'matched':'past')+'"><span>'+escapeText(row.label)+'</span>'+
        '<div aria-hidden="true">'+(value!=null?'<i style="width:'+width+'%"></i>':'')+'</div>'+
        '<b>'+fmt(value,digits)+'</b></div>';
    }).join('');
  }
  const receipts=[['本卷对比报告',c.history.report_sha256],['仓库对比报告',c.history.repository_report_sha256],
    ['仓库实测摘要',c.history.summary_sha256]].filter(([,hash])=>hash);
  const origin='<details><summary>'+escapeText(cpuBatch(c))+' · 报告校验</summary>'+
    receipts.map(([name,hash])=>'<p class="integrity">'+name+' SHA-256　<code>'+escapeText(hash)+'</code></p>').join('')+'</details>';
  const target=article('五代同源对照','<div id="eraPlot" aria-live="polite"></div>'+origin+
    caption('前四行取自历史批次，空缺的指标保留为无数据。同批 Weave 3 来自裸片对照组，成品使用另一组独立测量。提速判定只使用上方所选的一组配对。'),selector);
  return {target,plot};
}
function overview() {
  const c=current(), t=trial(), m=t.metrics, a=m.A,b=m.B;
  const [nameA,nameB]=names(), comparison='相对 '+nameA+' ';
  const limited=['packaging','meter'].includes(state.mode);
  const x=limited?a.gt_per_s:a.hz,y=limited?b.gt_per_s:b.hz;
  let html='<div class="stats">'+metric(nameB,fmt(y,limited?2:4),limited?'GT/s':'Hz',comparison+delta(x,y),true)
   +metric('已加载区块',fmt(b.chunks),'个',comparison+delta(a.chunks,b.chunks,false))
   +metric('方块总数',fmt(b.blocks),'块',comparison+delta(a.blocks,b.blocks,false))
   +metric('最坏同板波动',pct(Math.max(a.worst_jitter,b.worst_jitter)),'','单组限值 10.00%')+'</div>';
  html+=article('每次启动的服务器速率 · GT/s',chart(),'<button data-show="runs">查看记录</button>',false);
  html+=plate(true)||diagnostics();
  const manual=b.period_gt==null, unit=b.unit==='ring-cycle'?'拍':b.unit==='vector'?'向量':manual?'事务':'拍';
  const full=c.role==='full' && !limited;
  const descriptors=[
    ['加载区块','chunks',0,false,'≤ 100'],['方块总数','blocks',0,false,'≤ 350,000'],['包围盒体积','volume',0,false,'≤ 7,500,000'],
    ['板钟周期 · GT','period_gt',0,false,'≤ 700'],['服务器速率 · GT/s','gt_per_s',2,true,'仅披露'],
    [manual?'事务吞吐量 · 次/秒':'满载频率 · Hz',manual?'units_per_s':'hz',4,true,'≥ 7.5'],
    ['邻居调用 / '+unit,'calls_per_cycle' in a?'calls_per_cycle':'calls_per_unit',2,false,'≤ 320,000'],
    ['器件变化 / '+unit,'changes_per_cycle' in a?'changes_per_cycle':'changes_per_unit',2,false,'仅披露'],
    ['同板波动','worst_jitter',-1,false,'≤ 10%']
  ];
  const rows=descriptors.map(([label,key,n,higher,target])=>{
    const print=v=>n<0?pct(v):fmt(v,n);
    return [label,print(a[key]),print(b[key]),key==='worst_jitter'?tx('逐组核对'):delta(a[key],b[key],higher),...(full?[target]:[])];
  });
  const compact=rows.map(([label,v1,v2,diff,target])=>'<div><strong>'+label+'</strong><span>'+diff+'</span><small>'+nameA+'</small><b>'+v1+'</b><small>'+nameB+'</small><b>'+v2+'</b>'+(target?'<small>整片目标</small><b>'+target+'</b>':'')+'</div>').join('');
  html+=article('同批实测','<div class="wide-table">'+table(['指标',nameA,nameB,'B 相对 A',...(full?['整片目标']:[])],rows)+'</div><div class="narrow-table">'+compact+'</div>'
    +caption('按全部有效 GT 与实测耗时合并计算。绝对值与变化率分别按原始精度取整，作废组不进入汇总。'),'<button data-show="runs">原始顺序</button>');
  const missed=Object.entries(t.gates).filter(([,v])=>!v).map(([key])=>escapeText(gates[key]||key));
  if(missed.length) html+=article('未通过的门禁','<p>'+missed.join('、')+'</p>');
  const series=generations();
  $('measures').innerHTML=html+(series?series.target:'');
  if(series){$('eraMeasure').onchange=series.plot;series.plot()}
}
function exposure() {
  const c=current(), d=c.devices, a=d.bare,b=d.package, g=c.geometry;
  const props=[['方块','blocks'],['体积','volume'],['实占区块','loaded_chunks'],['跨层均衡度','section_balance',true],['离群方块','protruding_blocks'],['离群率','protrusion_ratio',true]];
  const rows=props.map(([label,key,p])=>[label,...[g.bare,g.wired,g.finished].map(v=>p?pct(v[key]):fmt(v[key]))]);
  let html=plate()+article('裸片、引线与框架',table(['物理口径','裸片','去框含引线','封装终版'],rows)
    +caption('框架共 '+fmt(g.frame)+' 块。Java 验证加载 '+fmt(a.chunks)+' → '+fmt(b.chunks)+' 个区块，包含验证环境。'));
  const proofs=[['尺寸 X × Y × Z',a.size.join(' × '),b.size.join(' × ')],
    ...[['外部路径 · RT','delay_rt'],['实际时钟偏斜 · GT','skew_gt'],['闭合证明 · 位','checked_bits'],['开放 ROM · 位','socket_bits'],['每轮样本','samples_per_load']].map(([k,v])=>[k,fmt(a[v]),fmt(b[v])]),
    ['实物转发占比',pct(a.forwarding_fraction),pct(b.forwarding_fraction)],['展开图 BUF+NOT',pct(a.formal_fraction),pct(b.formal_fraction)]];
  html+=article('证明与实物',table(['指标','裸片','成品'],proofs)+caption('声明置换 '+fmt(c.identifiers)+' 个。'+(c.blind?'盲刷写 '+fmt(c.blind.edges)+' 拍，'+escapeText(results[c.blind.status]||c.blind.status)+'。':'')+(c.repeat?'独立哈希种子复编已核对。':'')));
  if(c.census) {
    const labels=['Weave 3','Weave 4 裸片','Weave 4 成品'];
    const amounts=c.census.map((r,i)=>[labels[i],...r.split.map(v=>fmt(v)),
      fmt(r.electrical.forwarding)+' / '+fmt(r.electrical.nodes),pct(r.electrical.fraction),pct(r.proof.fraction)]);
    let note='三版都按同一套器件位置规则重新统计。证明图会展开四位运算，末列仅供核对。';
    if(c.role==='full'&&c.census[1].remove>0)note+=' 假设非转发器件数固定，裸片要降到 85%，至少要减少 '+fmt(c.census[1].remove)+' 个转发器件。';
    html+=article('同口径转发对照',table(['实物','BUF','NOT','BUF4','转发 / 数据器件','物理占比','证明图占比'],amounts)+caption(note));
  }
  if(a.physical && b.physical) {
    const data=[];
    for(const [key,label] of [['binary','1-bit 二值'],['strength','4-bit 强度']]){
      const x=a.physical[key],y=b.physical[key];
      data.push([label,fmt(x.nodes),fmt(x.forwarding),x.nodes?pct(x.forwarding/x.nodes):'不适用',fmt(y.nodes),fmt(y.forwarding),y.nodes?pct(y.forwarding/y.nodes):'不适用']);
    }
    html+=article('按位宽拆分转发器件',table(['电气域','裸片器件','其中转发','裸片占比','成品器件','其中转发','成品占比'],data)
      +caption('二值计 BUF 和 NOT，强度域计 BUF4。两类都按独立器件位置计数。零器件的域没有比率。'));
  }
  if(c.product){
    const file=encodeURIComponent(c.product.file), folder='guides/'+file.slice(0,-4)+'/';
    const actions=db.shipped?'<div class="line"><a class="action dark" href="products/'+file+'" download>保存施工包</a>'+
      '<a class="action" href="'+folder+'pads/index.html" target="_blank" rel="noopener">打开接点图</a>'+
      (Object.keys(c.views).length?'<a class="action" href="'+folder+'views/index.html" target="_blank" rel="noopener">原始三视图</a>':'')+'</div>':'';
    html+=article('施工包','<p>'+escapeText(c.product.file)+'</p><p class="small integrity">SHA-256　<code>'+escapeText(c.product.sha256)+'</code></p>',actions);
  }
  if(c.pins) {
    const rs=c.pins.map(p=>[escapeText(p.name),escapeText(kinds[p.kind]||p.kind),escapeText(compass[p.facing]||p.facing),p.world.join(' / '),p.local.join(' / '),fmt(p.delay_rt),fmt(p.delta_rt)]);
    html+=article('外部接点 · Y='+fmt(c.y),table(['引脚','类型','朝向','世界 X / Y / Z','局部 X / Y / Z','延迟 RT','增量 RT'],rs),tx(fmt(rs.length)+' 个接点'));
  }
  $('geometry').innerHTML=html;
  if($('angle')){$('angle').value=state.view;$('angle').onchange=e=>{state.view=e.target.value;exposure();$('angle').focus()}}
}
function launches() {
  const all=groups(false), valid=all.filter(o=>o.valid);
  const pick=state.logs==='all'?all:state.logs==='accepted'?valid:all.filter(o=>!o.valid);
  const rows=pick.flatMap(g=>g.rows.map((r,i)=>[
    escapeText(g.id)+' · '+(i+1),r.board,g.valid?badge('PASS'):badge('INVALID'),r.clean?'洁净':'干扰',
    fmt(r.ticks),fmt(r.elapsed_ns/1e9,4),fmt(throughput(r),2),fmt(r.neighbor_calls),fmt(r.peak)]));
  const select='<select id="showlogs" aria-label="计时组">'+options([['all','全部组'],['accepted','有效组'],['invalid','作废组']])+'</select>';
  const limited=['packaging','meter'].includes(state.mode);
  const speed=r=>throughput(r)/(limited?1:trial().metrics[r.board].period_gt);
  const pairs=pick.map(g=>{
    const gains=[0,2].map(i=>{
      const runs=g.rows.slice(i,i+2);
      return delta(speed(runs.find(r=>r.board==='A')),speed(runs.find(r=>r.board==='B')));
    });
    return [escapeText(g.id),g.rows.map(r=>r.board).join(''),pct(g.jitter.A),pct(g.jitter.B),...gains,g.valid?badge('PASS'):badge('INVALID')];
  });
  const prefix=pairs.length?article('同板波动与相邻配对',table(['组','顺序','A 波动','B 波动','第 1 对','第 2 对','有效性'],pairs)+caption('配对按相邻的 A、B 读数计算 B 相对 A 的'+(limited?' GT/s':'满载 Hz')+' 变化。有效性只检查主机与波动，不按输赢挑选记录。')):'';
  $('runs').innerHTML=prefix+article('计时记录',rows.length?
    table(['组与次序','板','判定','主机','有效 GT','秒','GT/s','邻居调用','峰值 / GT'],rows)+caption('共 '+fmt(rows.length)+' 次独立启动。每个顺序采用首个洁净且同板波动不超过 10% 的完整组。'):
    '<p class="empty">当前选择没有相应的计时组。</p>',select);
  $('showlogs').value=state.logs;
  $('showlogs').onchange=e=>{state.logs=e.target.value;launches();$('showlogs').focus()};
}
function components(){
  const rows=Object.entries(db.parts).map(([key,item])=>{
    const a=item.metrics.A,b=item.metrics.B;
    return [escapeText(stageNames[key]||key),badge(item.status),fmt(a.blocks),fmt(b.blocks),fmt(a.hz,3),fmt(b.hz,3),delta(a.hz,b.hz),fmt(a.calls_per_cycle,2),fmt(b.calls_per_cycle,2),fmt(b.extra_edge_pairs)];
  });
  $('parts').innerHTML=article('独立构件',table(['构件','裁决','二值方块','Hex 方块','二值次/秒','Hex 次/秒','速率变化','二值调用/次','Hex 调用/次','Hex 额外沿对'],rows)+caption('各项采用自己的等价事务。这里的每秒操作数与整片频率分开计量。旧版 RF 作为独立失败对照保留。'),tx(fmt(rows.length)+' 组配对'));
}
function coverage(){
  const m=db.acceptance;
  if(!m)return '';
  const rows=m.hardware.map(d=>{
    const rec=d.comparisons, direct=rec.meter||rec.packaging;
    const typed=db.boards.find(r=>r.kit===d.kit&&r.name===d.name&&r.history);
    const label=escapeText(d.top)+(typed?'<span class="sub">'+escapeText(cpuBatch(typed))+'</span>':'');
    const source=Object.values(rec).reduce((n,k)=>n+k.launches,0);
    return [label,fmt(d.bare),fmt(d.package),fmt(d.checked),
      fmt(d.bare_loads)+' / '+fmt(d.package_loads),fmt(d.terminals)+' · Y='+fmt(d.y),
      fmt(d.identifiers),fmt(source),badge(direct.status),badge(d.verdict)];
  });
  const note='仅统计默认入口的实物。重载列依次列裸片和成品。'+fmt(m.default_comparisons)+' 组对照共启动 '+
    fmt(m.default_launches)+' 个 JVM，其中 '+fmt(m.scored_launches)+' 次计分，'+fmt(m.invalid_launches)+
    ' 次随所在组作废。构件与历史试验单独归档。';
  const download=db.shipped?'<a class="action" href="acceptance.csv" download>导出验收表</a>':'';
  const body=table(['设计','裸片方块','成品方块','证明位','重载','引脚','置换数','计时启动','封装速度','综合裁决'],rows)+caption(note);
  return article('默认入口 · '+fmt(m.distinct_families)+' 类 RTL',body,download);
}
function evidence(){
  const optionsList=[...new Set(db.entries.map(x=>x.status))].sort();
  const selector='<div class="toolbar"><input id="search" type="search" aria-label="查找试验" placeholder="按试验名、协议或路径查找"><select id="choice" aria-label="按裁决筛选">'+options([['all','全部裁决'],...optionsList.map(k=>[k,results[k]||k])])+'</select></div>';
  const links=Object.entries(db.kits).map(([key,r])=>'<details><summary>'+escapeText(r.file)+'　'+tx(fmt(r.members)+' 个文件')+'</summary><p class="integrity">SHA-256　<code>'+escapeText(r.sha256)+'</code></p><p><code>.\\Replay.cmd '+escapeText(key)+'</code></p></details>').join('');
  const b=current();
  const ci=db.checks;
  const checks=ci?article('仓库门禁','<p>全仓 pytest 通过 '+fmt(ci.pytest.passed)+' 项，跳过 '+fmt(ci.pytest.skipped)+' 项，失败 '+fmt(ci.pytest.failures)+' 项，错误 '+fmt(ci.pytest.errors)+' 项。</p>'+
    caption('源码版本 <code>'+escapeText(ci.commit)+'</code>。此项只验证软件仓库，实机性能另行裁决。'),badge('PASS')):'';
  $('ledger').innerHTML=coverage()+checks+article('离线重放','<p>本板的签核关联使用 <code>.\\Replay.cmd '+escapeText(b.kit)+' --case '+escapeText(b.name)+'</code>。'+(db.shipped?'在解压后的 replay 目录中执行，保留 evidence 子目录。':'完整解压播放器，和证据 ZIP 放在一起。')+' 复核整卷的早期尝试和独立诊断时，去掉 <code>--case</code> 及其后的名称。</p>'+links)
    +article('逐项裁决','<div id="matches"></div>',selector);
  $('choice').value=state.filter;$('search').value=state.search;
  $('choice').onchange=e=>{state.filter=e.target.value;filterRows()};
  $('search').oninput=e=>{state.search=e.target.value;filterRows()};
  filterRows();
}
function filterRows(){
  const q=state.search.trim().toLocaleLowerCase();
  const keys=['name','kit','mode','status'];
  const found=db.entries.filter(r=>(state.filter==='all'||r.status===state.filter) &&
    [r.name,r.kit,r.mode,r.path].some(v=>v.toLocaleLowerCase().includes(q)));
  found.sort((a,b)=>a[state.order].localeCompare(b[state.order],'en')*(state.ascending?1:-1));
  const labels=['试验','卷名','协议','原始状态'].map((v,j)=>'<button class="sort" data-sort="'+keys[j]+'">'+v+(state.order===keys[j]?(state.ascending?' ↑':' ↓'):'')+'</button>');
  const rows=found.map(r=>[escapeText(r.name)+'<span class="sub">'+escapeText(r.path)+'</span>',escapeText(r.kit),escapeText(r.mode),badge(r.status),'<code title="'+escapeText(r.sha)+'">'+escapeText(r.sha.slice(0,12))+'…</code>']);
  $('matches').innerHTML=caption(fmt(rows.length)+' / '+fmt(db.entries.length)+' 条收据')+(rows.length?table([...labels,'摘要'],rows,[1,2]):'<p class="empty">没有匹配的记录。可删去检索词或切换裁决。</p>');
}
function show(page){
  state.page=page;
  document.querySelectorAll('.pane').forEach(s=>s.hidden=s.id!==page);
  document.querySelectorAll('#tabs button').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.screen===page)));
  $('reading').hidden=!['runs','measures'].includes(page);
  const c=current(), t=trial(), a=t.metrics.A,b=t.metrics.B;
  const limited=['packaging','meter'].includes(state.mode);
  const stamp=t.recorded.slice(0,10)+' UTC';
  $('stamp').textContent=stamp+' · 基线 '+db.baseline.slice(0,7);
  $('decision').innerHTML=badge(t.status);
  const gain=(limited?b.gt_per_s/a.gt_per_s:b.hz/a.hz)-1;
  const failed=Object.entries(t.gates).filter(([,ok])=>!ok);
  const direction=Math.abs(gain)<.00005?'持平':(gain>0?'提高 ':'下降 ')+pct(Math.abs(gain));
  const metric=limited?'服务器 GT/s':'满载频率';
  $('finding').className='snapshot '+(c.grade==='PASS'&&!failed.length?'verified':'');
  $('finding').textContent='与 '+names()[0]+' 相比，'+names()[1]+'的'+metric+direction+'。'+
    (failed.length?'本组有 '+failed.length+' 项未通过，包括「'+(gates[failed[0][0]]||failed[0][0])+'」。':'ABBA 和 BAAB 两组均有效。')+
    (c.grade===t.status?'':'该实物的综合裁决为「'+(results[c.grade]||c.grade)+'」。');
  $('footer').textContent='只读快照　·　'+fmt(db.entries.length)+' 条收据';
  ({measures:overview,geometry:exposure,rom:firmware,runs:launches,parts:components,ledger:evidence})[page]();
}
function changeBoard(){
  const c=current();
  $('romTab').hidden=!c.rom;
  if(!c.rom && state.page==='rom')state.page='geometry';
  $('rom').replaceChildren();
  state.view='oblique';state.logs='all';
  const labels=Object.keys(c.trials).map(k=>[k,modeNames[k]]);
  $('comparison').innerHTML=options(labels);state.mode=labels[0][0];
  show(state.page);
}
function exportRuns(){
  const rows=[['trial','comparison','header_sha256','group','sequence','valid','order','board','product','take','clean','start_utc','end_utc','ticks','elapsed_ns','units','period_gt','gt_per_s','same_board_jitter','neighbor_calls','changes','peak']];
  groups(false).forEach(g=>g.rows.forEach((r,i)=>{
    const b=trial().metrics[r.board];
    rows.push([current().name,state.mode,trial().header,g.id,g.rows.map(x=>x.board).join(''),g.valid,i+1,r.board,names()[r.board==='A'?0:1],r.take,r.clean,r.start_utc,r.end_utc,r.ticks,r.elapsed_ns,r.units??r.edges,b.period_gt??'',throughput(r),g.jitter[r.board],r.neighbor_calls,r.changes,r.peak]);
  }));
  const csv=rows.map(row=>row.map(item=>{let s=String(item);if(/^[=+@-]/.test(s))s="'"+s;return '"'+s.replaceAll('"','""')+'"'}).join(',')).join('\r\n')+'\r\n';
  const url=URL.createObjectURL(new Blob(['\ufeff'+csv],{type:'text/csv;charset=utf-8'}));
  const a=document.createElement('a');a.href=url;
  a.download=(current().history?current().kit+'-':'')+current().name+'-'+state.mode+'.csv';a.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function start(){
  if(!db.boards.length)throw new Error('missing data');
  $('design').innerHTML=options(db.boards.map((r,i)=>[i,r.top+(r.history?' · '+cpuBatch(r):
    !r.default||db.boards.some((q,j)=>j!==i&&q.default&&q.top===r.top)?' · '+r.name:'')]));
  state.board=Math.max(0,db.boards.findIndex(r=>r.current===true));
  $('design').value=String(state.board);
  $('design').onchange=e=>{state.board=Number(e.target.value);changeBoard()};
  $('comparison').onchange=e=>{state.mode=e.target.value;state.logs='all';show(state.page)};
  document.addEventListener('click',e=>{
    const b=e.target.closest('button');if(!b)return;
    const d=b.dataset;
    if(d.screen||d.show)show(d.screen||d.show);
    if(d.sort){state.ascending=d.sort===state.order?!state.ascending:true;state.order=d.sort;filterRows()}
    if(d.enlarge){$('large').src=current().views[d.enlarge];$('zoom').showModal()}
  });
  $('dismiss').onclick=()=>$('zoom').close();
  $('save').onclick=exportRuns;
  changeBoard();
}
try{start()}catch(err){
  $('finding').textContent='无法读取本页的实测数据。请核验报告完整性后重新打开。';
  $('save').disabled=true;console.error(err);
}
