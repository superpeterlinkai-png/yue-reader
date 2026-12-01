import {createDocumentJobs} from './translation-jobs.js';
import {createTranslationConfig} from './translation-config.js';

const languageNames = new Map([
  ['auto','自动识别'], ['zh-TW','繁体中文'], ['zh-CN','简体中文'], ['en','英语'],
  ['it','意大利语'], ['ja','日语'], ['fr','法语'], ['de','德语'], ['es','西班牙语'], ['la','拉丁语']
]);
export const langName = code => languageNames.get(code) || code;
export function languageOptions(current, {source = false, any = false, online = false} = {}) {
  const options = any ? [['','不限语言']] : [];
  for (const entry of languageNames) {
    if (entry[0] === 'auto' && !source) continue;
    if (!online && ['es','la'].includes(entry[0])) continue;
    options.push(entry);
  }
  return options.map(([code,name]) => '<option value="'+code+'"'+(code === current ? ' selected' : '')+'>'+name+'</option>').join('');
}
const storageKey = 'yue-reader-translation-direction';
function loadDirection(docId) {
  try {
    const saved = (docId && localStorage.getItem(storageKey+'/'+docId)) || localStorage.getItem(storageKey);
    const choice = JSON.parse(saved);
    if (choice && languageNames.has(choice.source) && languageNames.has(choice.target) && choice.target !== 'auto') return choice;
  } catch { /* The view still works without persistent browser storage. */ }
  return {source:'auto',target:'zh-TW'};
}
export function attachDirection(container, onChange = () => {}, docId = null) {
  container.innerHTML = '<label>原文语言<select name="source"></select></label><button type="button" class="tx-swap" title="交换语言" aria-label="交换语言">⇄</button>'+
    '<label>译文语言<select name="target"></select></label>';
  const source = container.querySelector('[name=source]'), target = container.querySelector('[name=target]');
  const swap = container.querySelector('button');
  function get() { return {source:source.value,target:target.value}; }
  function update() {
    swap.disabled = source.value === 'auto' || target.value === source.value;
    try {
      localStorage.setItem(docId ? storageKey+'/'+docId : storageKey,JSON.stringify(get()));
    } catch {}
    onChange();
  }
  source.onchange = target.onchange = update;
  get.configure = provider => {
    const direction=loadDirection(docId), online=['mymemory','custom'].includes(provider), auto=provider!=='mymemory';
    target.innerHTML=languageOptions(direction.target,{online});
    if (!Array.from(target.options).some(o=>o.value===direction.target)) target.value='zh-TW';
    source.innerHTML=languageOptions(direction.source,{source:auto,online});
    if (!Array.from(source.options).some(o=>o.value===direction.source)) source.value=auto?'auto':target.value==='en'?'zh-CN':'en';
    swap.disabled=source.value==='auto' || source.value===target.value;
  };
  get.configure('local');
  swap.onclick = () => { const old = source.value; source.value = target.value; target.value = old; update(); };
  return get;
}

export function createTranslationUI({state,api,esc,toast,copy,pageLabel,refreshNotes}) {
  const hub = document.querySelector('#translationHub'), pop = document.querySelector('#passageTranslator');
  const reader = document.querySelector('#readerView'), viewport = document.querySelector('#pageViewport');
  const currentDoc = () => !reader.hidden && !state.loadingDoc ? state.doc : null;
  let view = '', activeSelection = null, disposePane = () => {}, disposePop = () => {};
  let draft = {source:'',target:'',provider:'',message:''};
  const jobs = createDocumentJobs({api,esc,toast,currentDoc});
  const config = createTranslationConfig({api,esc,currentDoc,toast});
  function closePop() {
    disposePop(); disposePop = () => {}; activeSelection = null; pop.hidden = true; pop.replaceChildren();
  }
  function placePop() {
    if (!activeSelection || pop.hidden) return;
    if (String(currentDoc()?.id) !== String(activeSelection.doc.id) || state.page !== activeSelection.page) { closePop(); return; }
    const box = activeSelection.rects.length ? document.querySelector('#pdfPage').getBoundingClientRect() : document.querySelector('#textTranslate').getBoundingClientRect();
    const rects = activeSelection.rects;
    let left = box.left, top = box.top, bottom = box.bottom;
    if (rects.length) {
      left += Math.min(...rects.map(r => r[0])) * box.width;
      top += Math.min(...rects.map(r => r[1])) * box.height;
      bottom = box.top + Math.max(...rects.map(r => r[1]+r[3])) * box.height;
    }
    const pad = 8, height = pop.offsetHeight;
    pop.style.left = Math.max(pad,Math.min(left,innerWidth-pop.offsetWidth-pad))+'px';
    const y = bottom+height+pad < innerHeight ? bottom+pad : top-height-pad;
    pop.style.top = Math.max(pad,Math.min(y,innerHeight-height-pad))+'px';
  }
  viewport.addEventListener('scroll',placePop,{passive:true});
  new ResizeObserver(placePop).observe(pop); window.addEventListener('resize',placePop);
  window.addEventListener('hashchange',closePop);
  document.addEventListener('keydown',event => {
    if (event.key === 'Escape' && !pop.hidden && !hub.open) { closePop(); event.stopPropagation(); }
  });

  function editor(container, anchor) {
    const root = document.createElement('div'); root.className = 'tx-editor'; container.append(root);
    const selected = Boolean(anchor);
    root.innerHTML =
      '<div class="tx-directions"></div><div class="tx-editors">'+
      (selected
        ? '<details class="tx-original"><summary>查看原文</summary><blockquote></blockquote></details>'
        : '<label class="tx-area">原文<textarea class="tx-input" placeholder="输入或粘贴待译文本" spellcheck="false"></textarea></label>')+
      '<label class="tx-area">译文<textarea class="tx-output" placeholder="译文可在此校订" spellcheck="false"></textarea></label></div>'+
      '<div class="tx-msg" role="status" aria-live="polite"></div><div class="tx-actions">'+
      '<button class="button primary tx-run">翻译</button><button class="button tx-copy">复制译文</button>'+
      (selected ? '<button class="button tx-save">保存双语摘录</button>' : '')+'</div>';
    const q = s => root.querySelector(s), input = q('.tx-input'), output = q('.tx-output'), msg = q('.tx-msg');
    const run = q('.tx-run'), save = q('.tx-save'), copyButton = q('.tx-copy');
    let controller = null, version = 0, busy = false, saving = false, saved = false, disposed = false, provider = '';
    if (anchor) q('blockquote').textContent = anchor.text;
    else { input.value = draft.source; output.value = draft.target; provider = draft.provider; msg.textContent = draft.message; }
    const sourceText = () => selected ? anchor.text : input.value.trim();
    const message = (value,failed = false) => { msg.textContent = value; msg.classList.toggle('tx-error',failed); };
    const direction = attachDirection(q('.tx-directions'),invalidate,anchor?.doc.id);
    const available = api('/api/translation-settings').then(settings => {
      if (disposed) return;
      direction.configure(settings.provider || 'local');
      if (!busy && !output.value && !msg.textContent) message(settings.provider==='custom'?'自定义兼容 API':settings.provider==='mymemory'?'MyMemory 在线翻译':'本地离线翻译');
    }).catch(() => {});
    function sync() {
      run.disabled = !sourceText() || busy || saving;
      run.textContent = busy ? '翻译中…' : output.value ? '重新翻译' : '翻译';
      copyButton.disabled = !output.value.trim();
      if (save) { save.disabled = !output.value.trim() || saving || busy || saved; save.textContent = saved ? '已保存' : '保存双语摘录'; }
      output.readOnly = busy || saving;
    }
    function invalidate() {
      version++; controller?.abort(); busy = false; saved = false; provider = ''; output.value = ''; message(''); sync();
    }
    if (input) input.addEventListener('input',invalidate);
    output.addEventListener('input',() => { saved = false; sync(); });
    copyButton.onclick = () => copy(output.value);
    async function translate() {
      if (run.disabled) return;
      const snapshot = ++version; controller?.abort(); controller = new AbortController();
      busy = true; saved = false; message('正在翻译…'); sync();
      try {
        await available;
        if (snapshot!==version || disposed) return;
        const params = {...direction(),text:sourceText()};
        if (anchor) params.doc_id = anchor.doc.id;
        const data = await api('/api/translate',{method:'POST',body:JSON.stringify(params),signal:controller.signal});
        if (snapshot !== version || disposed) return;
        if (typeof data.translated !== 'string' || !data.translated.trim()) throw Error('翻译引擎未返回译文。');
        output.value = data.translated; provider = data.provider || ''; message(provider || '翻译完成');
      } catch (error) {
        if (snapshot === version && !disposed) message(error.message,true);
      } finally {
        if (snapshot === version && !disposed) { busy = false; sync(); }
      }
    }
    run.onclick = translate;
    root.addEventListener('keydown', e => { if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); translate(); } });
    if (save) save.onclick = async () => {
      if (save.disabled) return;
      saving = true; sync();
      try {
        await api('/api/docs/'+encodeURIComponent(anchor.doc.id)+'/notes',{method:'POST',body:JSON.stringify({
          page:anchor.page,quote:anchor.text,rects:anchor.rects,color:'#8db9dc',kind:'highlight',tags:['翻译'],
          note:'译文（'+(provider || '手工译文')+' / 可编辑）：\n'+output.value.trim()
        })});
        saved = true; if (!disposed) message('双语摘录已保存。');
        if (String(currentDoc()?.id) === String(anchor.doc.id)) await refreshNotes();
      } catch (error) { if (!disposed) message((saved ? '摘录已保存，刷新失败。' : '')+error.message,true); }
      finally { saving = false; if (!disposed) sync(); }
    };
    sync();
    if (selected) translate();
    else input.focus();
    return () => {
      if (!selected) draft = {source:input.value,target:output.value,provider,message:busy ? '' : msg.textContent};
      disposed = true; version++; controller?.abort();
    };
  }

  function selection(data) {
    const doc = currentDoc(); if (!doc || !data.text) return;
    closePop();
    const anchor = {doc:{id:doc.id,title:doc.title,page_offset:doc.page_offset},page:data.page,text:data.text,rects:(data.rects || []).map(r=>r.slice())};
    pop.innerHTML = '<header><div><strong>选文翻译</strong><span></span></div><button class="icon-button tx-dismiss" aria-label="关闭选文翻译">×</button></header>';
    pop.querySelector('header span').textContent = pageLabel(anchor.doc,anchor.page);
    pop.querySelector('button').onclick = closePop;
    activeSelection = anchor; pop.hidden = false;
    disposePop = editor(pop,anchor); placePop();
  }
  const names = {text:'文本翻译',jobs:'文档翻译',terms:'术语表',settings:'设置'};
  function show(next = 'text') {
    closePop(); disposePane(); disposePane = () => {};
    if (!hub.open) {
      hub.innerHTML = '<header class="tx-head"><h2 id="tx-title">翻译工作台</h2><button class="icon-button" aria-label="关闭翻译工作台">×</button></header>'+
        '<nav class="tx-tabs" aria-label="翻译工作台功能">'+Object.entries(names).map(([key,label])=>'<button data-tab="'+key+'">'+label+'</button>').join('')+'</nav><div class="tx-pane"></div>';
      hub.querySelector('.tx-head button').onclick = () => hub.close();
      hub.querySelector('.tx-tabs').onclick = e => { const button = e.target.closest('[data-tab]'); if (button && view !== button.dataset.tab) show(button.dataset.tab); };
      hub.showModal();
    }
    view = next;
    hub.querySelectorAll('[data-tab]').forEach(b=>b.setAttribute('aria-current',String(b.dataset.tab===next)));
    const pane = hub.querySelector('.tx-pane'); pane.replaceChildren();
    const section = document.createElement('section'); pane.append(section); pane.scrollTop = 0;
    if (next === 'text') disposePane = editor(section,null);
    if (next === 'jobs') disposePane = jobs.show(section);
    if (next === 'settings') config.settings(section);
    if (next === 'terms') config.terms(section);
  }
  hub.addEventListener('close',() => { disposePane(); disposePane = () => {}; view = ''; });
  document.querySelector('#libraryTranslate').onclick = () => show('text');
  document.querySelector('#bookTranslate').onclick = () => show('jobs');
  document.querySelector('#translationSettingsBtn').onclick = () => show('settings');
  return {selection,closeSelection:closePop};
}
