import {renderIcons} from './icons.js';

const el = id => document.getElementById(id);
const make = (tag, message, cls) => {
  const node = document.createElement(tag);
  if (message !== undefined) node.textContent = message;
  if (cls) node.className = cls;
  return node;
};
const names = {write_file:'写入工程文件', save_draft:'保存配方草稿', build:'按配方构建', scatter:'重新布置植被'};
const statuses = {draft:'草稿', queued:'排队中', running:'构建中', cancelling:'正在取消', ready:'构建完成', cancelled:'已取消', error:'构建失败'};
const terminal = new Set(['ready', 'cancelled', 'error']);
const states = new Map();
let current = '', config, theme = 'system', selectionVersion = 0;
const systemTheme = matchMedia('(prefers-color-scheme: dark)');
function paintTheme() {
  document.documentElement.dataset.theme = theme === 'system' ? (systemTheme.matches ? 'dark' : 'light') : theme;
}
function notify(id, text = '', error = false) {
  const node = el(id);
  node.textContent = text;
  node.classList.toggle('error', error);
}
async function api(path, data) {
  const options = data === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)};
  const response = await fetch(path, options);
  let value;
  try { value = await response.json(); } catch { throw new Error('工作台连接中断，请重新打开页面。'); }
  if (!response.ok) throw new Error(value.error || '本机请求失败，请重试。');
  return value;
}
function sessionRead(key, fallback) {
  try { return JSON.parse(sessionStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}
function sessionWrite(key, value) {
  try { sessionStorage.setItem(key, JSON.stringify(value)); } catch { /* session storage can be disabled */ }
}
function remember(state) {
  sessionWrite('tw-agent-activity-' + state.id, {paths:state.paths.slice(-12), job:state.job?.id});
}
function stateFor(id) {
  if (!states.has(id)) {
    const memory = sessionRead('tw-agent-activity-' + id, {});
    states.set(id, {id, entries:[], paths:memory.paths || [], watched:memory.job, attached:new Set(), draft:'',
      plan:null, ctx:null, busy:false, job:null, polling:false, notice:''});
  }
  return states.get(id);
}
function messageTurn(entry) {
  const turn = make('article', undefined, 'turn ' + (entry.role === 'user' ? 'prompt-turn' : ''));
  turn.append(make('h3', entry.role === 'user' ? '你' : '工程助手'), make('p', entry.content));
  return turn;
}
function compact(value) {
  if (value === undefined || value === null) return '未设置';
  const text = typeof value === 'string' ? value : JSON.stringify(value);
  return text.length > 300 ? text.slice(0, 300) + '…' : text;
}
function planPanel(state) {
  const plan = state.plan;
  const turn = make('article', undefined, 'turn operation-turn');
  turn.append(make('h3','待确认的本机操作'));
  const list = make('ul', undefined, 'changes');
  plan.actions.forEach(action => list.append(make('li', names[action.type] + (action.path ? ' · ' + action.path : ''))));
  for (const change of plan.changes || []) {
    const row = make('li');
    if (change.file) {
      const details = make('details'), header = make('summary', '文件内容 · ' + change.file);
      details.append(header, make('pre', (change.before === null ? '新增文件' : '原内容\n' + change.before) + '\n\n新内容\n' + change.after));
      row.append(details);
    } else row.textContent = change.field + '  ' + compact(change.before) + ' → ' + compact(change.after);
    list.append(row);
  }
  const detail = make('details'), raw = make('summary', '查看完整写入内容与配方');
  detail.append(raw, make('pre', JSON.stringify(plan.actions, null, 2)));
  const use = make('button','确认应用到本机','primary');
  use.disabled = state.busy; use.onclick = () => apply(state);
  const discard = make('button','放弃方案');
  discard.disabled = state.busy; discard.onclick = () => { state.plan = null; state.notice = '方案已放弃。'; draw(); };
  turn.append(list, detail, use, discard);
  return turn;
}
function progressPanel(state) {
  const job = state.job, turn = make('article', undefined, 'turn operation-turn');
  turn.append(make('h3', statuses[job.status] || job.status));
  const line = make('div', undefined, 'job-line'), progress = make('progress');
  progress.max = 100; progress.value = job.progress || 0; progress.setAttribute('aria-label','构建进度');
  line.append(progress, make('b', Math.round(progress.value) + '%'));
  turn.append(line, make('p', job.error || job.stage || ''));
  if (job.files?.length) {
    const outputs = make('div', undefined, 'outputs');
    for (const file of job.files.filter(f => ['project','ac','fbx','obj_bundle'].includes(f.format))) {
      const a = make('a', file.name); a.href = file.url; a.download = file.name; outputs.append(a);
    }
    turn.append(outputs);
  }
  const open = make('a','在构建结果中查看','text-button'); open.href = '/?job=' + encodeURIComponent(job.id); turn.append(open);
  if (job.cancellable) {
    const button = make('button','取消此构建');
    button.onclick = async () => {
      button.disabled = true;
      try { state.job = await api('/api/jobs/' + job.id + '/cancel', {}); draw(); } catch (error) { button.disabled=false; notify('feedback',error.message,true); }
    };
    turn.append(button);
  }
  return turn;
}
function draw() {
  const state = stateFor(current);
  const pane = el('conversation'), thread = el('thread');
  const follow = pane.scrollHeight - pane.clientHeight - pane.scrollTop < 48 || thread.dataset.project !== current;
  thread.dataset.project = current;
  const parts = state.entries.map(messageTurn);
  if (!parts.length && !state.plan && !state.job && !state.paths.length) {
    const welcome = el('welcome-template').content.cloneNode(true);
    if (!current) {
      welcome.querySelector('h2').textContent='想创建什么赛道？';
      welcome.querySelector('p').textContent='先描述路线和地形，助手可以帮你准备工程配方。';
      const [settings,route]=welcome.querySelectorAll('button');
      settings.querySelector('span').textContent='了解道路参数';
      settings.dataset.prompt='说明路宽、路拱和纵坡如何影响可驾驶路面，以及开始建模前需要哪些资料。';
      route.querySelector('span').textContent='准备路线配方';
      route.dataset.prompt='帮我准备一份山路赛道配方，先询问起点、终点和地形要求。';
    }
    renderIcons(welcome);
    parts.push(welcome);
  }
  if (state.plan?.actions.length) parts.push(planPanel(state));
  if (state.paths.length) {
    const turn = make('article', undefined, 'turn operation-turn');
    turn.append(make('h3','本机已应用'), make('p', state.paths.join('\n'))); parts.push(turn);
  }
  if (state.job) parts.push(progressPanel(state));
  thread.replaceChildren(...parts);
  if (follow) pane.scrollTop = pane.scrollHeight;
  syncSend();
  el('attachments').textContent = '附加 ' + state.attached.size + ' 份文件';
  notify('feedback', state.notice, state.error);
}
function syncSend() {
  const state=stateFor(current);
  el('send').disabled=state.busy || !!state.plan?.actions.length || !el('instruction').value.trim();
}
function renderContext(state) {
  const ctx = state.ctx;
  el('current-name').textContent = ctx?.name || '空白工作台';
  el('project-status').textContent = ctx ? (statuses[ctx.status] || ctx.status) : '可在地图中建立工程或草稿。';
  el('recipe').textContent = ctx?.recipe ? JSON.stringify(ctx.recipe, null, 2) : '暂无已保存的配方。';
  el('folder').hidden = !ctx;
  const files = ctx?.files || [], rows = [];
  for (const file of files) {
    const row = make('div', undefined, 'file-row'), box = make('input'), title = make('button', file.path);
    box.type='checkbox'; box.checked=state.attached.has(file.path); box.setAttribute('aria-label','附加 ' + file.path);
    box.onchange = () => {
      if (box.checked && state.attached.size >= 6) { box.checked=false; notify('feedback','每次最多选择六份文件。',true); return; }
      if (box.checked) state.attached.add(file.path); else state.attached.delete(file.path);
      draw();
    };
    title.onclick = async () => {
      el('file-name').textContent=file.path; el('file-text').textContent='正在读取…'; el('file-note').textContent=''; el('file-dialog').showModal();
      const request = ++selectionVersion;
      try {
        const data=await api('/api/ai/file?' + new URLSearchParams({project_id:state.id,path:file.path}));
        if (request !== selectionVersion || !el('file-dialog').open) return;
        el('file-text').textContent=data.excerpt || '空文件'; el('file-note').textContent=data.truncated ? '已显示前 32 KiB。' : '';
      } catch(error) { if(request===selectionVersion) el('file-text').textContent=error.message; }
    };
    row.append(box,title); rows.push(row);
  }
  if (!rows.length) rows.push(make('p',current ? '暂无工程文本。' : '请先选择一个工程。','hint'));
  el('files').replaceChildren(...rows); draw();
}
async function refresh(state) {
  const ctx = state.id ? await api('/api/ai/context?' + new URLSearchParams({project_id:state.id})) : null;
  state.ctx=ctx;
  const available=new Set((ctx?.files || []).map(f=>f.path));
  for (const name of state.attached) if (!available.has(name)) state.attached.delete(name);
  if (current === state.id) renderContext(state);
}
async function choose(id) {
  stateFor(current).draft=el('instruction').value;
  current=id;
  const state=stateFor(id);
  el('instruction').value=state.draft; el('project').value=id; sessionWrite('tw-agent-project',id);
  const url=new URL(location.href); url.search=''; if(id) url.searchParams.set('project',id); history.replaceState(null,'',url);
  renderContext(state);
  try {
    await refresh(state);
    const jobId=state.watched || state.ctx?.last_job?.id;
    if (!state.job && jobId) watch(state,jobId);
  } catch(error) { state.notice=error.message; state.error=true; if (current===id) draw(); }
}
async function watch(state, jobId) {
  if (state.polling === jobId) return;
  state.polling=jobId;
  let misses=0;
  try {
    while (state.polling === jobId) {
      try {
        const next=await api('/api/jobs/'+encodeURIComponent(jobId));
        if(state.polling!==jobId) return;
        state.job=next; misses=0; remember(state);
      } catch(error) {
        if (++misses < 3) { await new Promise(resolve=>setTimeout(resolve,900)); continue; }
        state.watched=null; state.notice=error.message; state.error=true; break;
      }
      if(current===state.id) draw();
      if(terminal.has(state.job.status)){ await refresh(state); break; }
      await new Promise(resolve=>setTimeout(resolve,document.hidden ? 1600 : 600));
    }
  } catch(error) { state.notice=error.message; state.error=true; }
  finally {if(state.polling===jobId) state.polling=false; if(current===state.id) draw();}
}
async function send(event) {
  event.preventDefault();
  const state=stateFor(current), instruction=el('instruction').value.trim();
  if (state.busy || state.plan?.actions.length || !instruction) return;
  const history=state.entries.slice(-6).map(({role,content})=>({role,content:content.slice(0,4000)}));
  state.entries.push({role:'user',content:instruction}); el('instruction').value=''; state.draft='';
  state.busy=true; state.error=false; state.notice='正在读取工程并向所选模型请求方案…'; draw();
  try {
    const body={instruction,files:[...state.attached],history};
    if (state.id) body.project_id=state.id;
    if (state.id && state.job) body.job_id=state.job.id;
    const plan=await api('/api/ai/plan',body);
    state.entries.push({role:'assistant',content:plan.message}); state.plan=plan.actions.length ? plan : null;
    state.notice=state.plan ? '确认后将在此工程执行。' : '';
  } catch(error) {
    state.error=true; state.notice=error.message; state.draft=instruction;
    if(current===state.id && !el('instruction').value) el('instruction').value=instruction;
  } finally {state.busy=false; if(current===state.id) draw();}
}
async function apply(state) {
  if(!state.plan || state.busy) return;
  state.busy=true; state.error=false; state.notice='正在应用到本机工程…'; draw();
  try {
    const result=await api('/api/ai/apply',{id:state.plan.id});
    const changes=state.plan.changes || [];
    state.paths.push(...changes.map(change=>change.file || (change.field+' → '+compact(change.after))));
    state.paths=state.paths.slice(-12); state.plan=null; state.notice=result.message;
    for (const item of result.results) {
      if(item.type==='save_draft' && item.project_id !== state.id) await loadProjects(item.project_id);
    }
    remember(state);
    if(result.job) {
      let target=state;
      if(!state.id) {
        target=stateFor(result.job.project_id);
        target.entries=state.entries.slice(); target.paths=state.paths.slice();
        if(!Array.from(el('project').options).some(opt=>opt.value===target.id)) el('project').add(new Option(result.job.name,target.id));
        current=target.id; el('project').value=target.id; target.ctx={name:result.job.name,files:[]}; renderContext(target);
      }
      target.job=result.job; target.watched=result.job.id; remember(target); watch(target,result.job.id);
    } else await refresh(state);
  } catch(error) {state.error=true; state.notice=error.message; state.plan=null;}
  finally {state.busy=false; draw();}
}
async function loadProjects(wanted) {
  const {projects}=await api('/api/projects?state=active');
  if (wanted && !projects.some(p=>p.id===wanted)) {
    try { const known=await api('/api/ai/context?'+new URLSearchParams({project_id:wanted})); projects.unshift(known); }
    catch { wanted=''; }
  }
  el('project').replaceChildren(new Option('空白工作台',''), ...projects.map(row=>new Option(row.name,row.id)));
  await choose(wanted || projects[0]?.id || '');
}
function setProvider(id) {
  const selected=config.providers.find(p=>p.id===id);
  const active=id===config.provider;
  el('url').value=selected.base_url; el('model').value=selected.model; el('key').value='';
  const has=active ? config.has_key : selected.remember;
  el('key').placeholder=has ? '已配置，留空保留' : ['ollama','custom'].includes(id) ? '本机服务可留空' : '输入当前服务的密钥';
  el('remember').checked=has ? (active ? config.remember : selected.remember) : false;
  el('models').replaceChildren(); el('forget').hidden=!has; notify('connection-status');
}
async function loadConnection() {
  config=await api('/api/ai/config');
  el('remember-option').hidden=!config.can_remember;
  const groups=[['国内服务',['deepseek','qwen','zhipu']],['美国服务',['openai','anthropic','gemini']],['本机或其他接口',['ollama','custom']]];
  el('provider').replaceChildren(...groups.map(([label,ids])=>{
    const group=make('optgroup'); group.label=label;
    for(const p of config.providers.filter(it=>ids.includes(it.id))) group.append(new Option(p.label,p.id)); return group;
  }));
  el('provider').value=config.provider; setProvider(config.provider);
  el('provider-status').textContent=(config.providers.find(p=>p.id===config.provider)?.label || '')+' · '+config.model;
}
async function saveConnection(operation) {
  const buttons=Array.from(el('connection-form').querySelectorAll('button')).filter(b=>b.id!=='close-settings');
  buttons.forEach(b=>b.disabled=true); notify('connection-status','正在保存连接设置…');
  try {
    const body={provider:el('provider').value,base_url:el('url').value.trim(),model:el('model').value.trim(),remember:el('remember').checked};
    if(operation==='forget' || el('key').value) body.api_key=el('key').value;
    if(operation==='forget'){body.api_key='';body.remember=false;}
    await api('/api/ai/config',body);
    for(const state of states.values()) if(state.plan) {state.plan=null; state.notice='连接已更改，请重新生成方案。';}
    await loadConnection(); draw();
    if(operation==='test') {
      notify('connection-status','正在测试所选模型…');
      const result=await api('/api/ai/test',{}); notify('connection-status',result.message);
    } else if(operation==='models') {
      const result=await api('/api/ai/models',{}); el('models').replaceChildren(...result.models.map(id=>new Option(id)));
      el('model').focus(); notify('connection-status',result.models.length ? '在模型栏输入或选择服务返回的名称。' : '服务没有返回模型，请手动填写。');
    } else notify('connection-status',operation==='forget' ? '已清除当前服务的密钥。' : '已保存。');
  } catch(error) {notify('connection-status',error.message,true);}
  finally {buttons.forEach(b=>b.disabled=false);}
}
renderIcons(); paintTheme(); systemTheme.addEventListener('change',paintTheme);
const contextButton=el('context-toggle'), contextPanel=el('agent-context');
function closeContext(restoreFocus=false) {
  if (contextButton.getAttribute('aria-expanded') !== 'true') return;
  contextButton.setAttribute('aria-expanded','false');
  if (restoreFocus) contextButton.focus();
}
contextButton.onclick=()=>contextButton.setAttribute('aria-expanded',String(contextButton.getAttribute('aria-expanded')!=='true'));
document.addEventListener('pointerdown',event=>{
  if (!contextPanel.contains(event.target) && !contextButton.contains(event.target) && !event.target.closest('dialog')) closeContext();
});
document.addEventListener('focusin',event=>{
  if (!contextPanel.contains(event.target) && event.target!==contextButton && !event.target.closest('dialog')) closeContext();
});
document.addEventListener('keydown',event=>{
  if(event.key==='Escape' && !document.querySelector('dialog[open]')) closeContext(true);
});
matchMedia('(max-width: 740px)').addEventListener('change',()=>closeContext());
el('thread').addEventListener('click',event=>{
  const suggestion=event.target.closest('button[data-prompt]');
  if (!suggestion) return;
  const input=el('instruction');
  const draft=input.value.trimEnd();
  const next=(draft ? draft+'\n' : '')+suggestion.dataset.prompt;
  if (next.length<=input.maxLength) input.value=next;
  syncSend();
  input.focus();
});
el('project').onchange=()=>{closeContext(true);choose(el('project').value);};
el('folder').onclick=()=>api('/api/ai/open-workspace',{project_id:current}).catch(error=>notify('feedback',error.message,true));
el('composer').onsubmit=send;
el('instruction').addEventListener('input',syncSend);
el('instruction').onkeydown=event=>{if(event.key==='Enter' && (event.ctrlKey || event.metaKey)){event.preventDefault();el('composer').requestSubmit();}};
el('close-settings').onclick=()=>el('settings').close(); el('close-file').onclick=()=>el('file-dialog').close();
el('connect').onclick=async()=>{
  el('connect').disabled=true;
  try {
    await loadConnection();
    el('settings').showModal();
    el('key').focus();
  } catch(error) {notify('feedback',error.message,true);}
  finally {el('connect').disabled=false;}
};
el('provider').onchange=()=>setProvider(el('provider').value);
el('connection-form').onsubmit=event=>{event.preventDefault();saveConnection('save');};
el('load-models').onclick=()=>saveConnection('models'); el('test').onclick=()=>saveConnection('test'); el('forget').onclick=()=>saveConnection('forget');
el('skill-details').ontoggle=async()=>{
  if(!el('skill-details').open || el('skill').textContent) return;
  try{const data=await api('/api/ai/skill');el('skill').textContent=data.skill+'\n\n'+data.prompt;}
  catch(error){notify('feedback',error.message,true);}
};
async function init() {
  const args=new URLSearchParams(location.search);
  const wanted=args.get('project') || args.get('project_id') || sessionRead('tw-agent-project','');
  const [preferences, connection, projects] = await Promise.allSettled([api('/api/preferences'),loadConnection(),loadProjects(wanted)]);
  if(preferences.status==='fulfilled'){theme=preferences.value.theme;paintTheme();}
  for(const outcome of [connection,projects]) if(outcome.status==='rejected') notify('feedback',outcome.reason.message,true);
}
init();
