import {attachDirection,langName} from './translation.js';

const base = '/api/document-translations';
const states = {queued:'排队中',running:'运行中',paused:'已暂停',failed:'失败',completed:'已完成'};
const stages = {extracting:'提取原文',translating:'翻译',complete:'完成'};
const segmentStates = {pending:'待翻译',queued:'待翻译',running:'翻译中',done:'已翻译',edited:'已校订',review:'待人工核对',failed:'失败'};

export function createDocumentJobs({api,esc,toast,currentDoc}) {
  const drafts = new Map();
  const draftKey = (job,segment) => job+'/'+segment;
  function show(section) {
    const doc = currentDoc();
    section.innerHTML = '<div class="tx-doc-start"><h3>新建文档翻译</h3><div class="tx-directions"></div>'+
      '<label class="tx-field">原文档<select name="fileKind">'+
      (doc?'<option value="current">当前文献 · '+esc(doc.title)+'</option>':'')+
      '<option value="upload">本机 PDF 或 Word 文件</option></select></label>'+
      '<span class="tx-drop-hint">可拖入一份 PDF 或 DOCX 文件。</span>'+
      '<input class="tx-file" type="file" accept=".pdf,.docx" aria-label="选择 PDF 或 DOCX 文件">'+
      '<details class="tx-range"><summary>PDF 页码范围</summary><div><label>起始页<input name="start_page" type="number" min="1" step="1" placeholder="首页"></label>'+
      '<label>结束页<input name="end_page" type="number" min="1" step="1" placeholder="末页"></label></div><small>按 PDF 页序；留空翻译全篇。</small></details><div class="tx-actions">'+
      '<button class="button primary tx-start">开始翻译文档</button><span class="tx-msg" role="status"></span></div></div>'+
      '<div class="tx-jobs-heading"><h3>翻译任务</h3><button class="button small tx-refresh">刷新</button></div>'+
      '<div class="tx-jobs-msg tx-msg" role="status"></div><div class="tx-jobs"></div><div class="tx-detail" hidden></div>';
    const q = s=>section.querySelector(s);
    let direction;
    const kind = q('[name=fileKind]'), fileInput = q('.tx-file'), start = q('.tx-start'), notice = q('.tx-msg'), list = q('.tx-jobs');
    const listNotice = q('.tx-jobs-msg'), review = q('.tx-detail');
    let alive = true, timer, listEpoch = 0, detailEpoch = 0, reviewing = '', page = 0;
    const range=q('.tx-range');
    function updateRange() {
      const library=kind.value==='current'; fileInput.hidden=library;
      range.hidden=!library && !fileInput.files[0]?.name.toLowerCase().endsWith('.pdf');
      for (const input of range.querySelectorAll('input')) {
        if (library && doc?.page_count) input.max=doc.page_count; else input.removeAttribute('max');
      }
    }
    function selectKind() {
      direction=attachDirection(q('.tx-directions'),()=>{},kind.value==='current' ? doc?.id : null);
      for(const input of range.querySelectorAll('input'))input.value='';
      updateRange();
    }
    kind.onchange = selectKind; fileInput.onchange=()=>{notice.textContent='';updateRange();}; selectKind();
    const dropArea=q('.tx-doc-start');
    dropArea.ondragover=e=>{
      if(!Array.from(e.dataTransfer.types).includes('Files'))return;
      e.preventDefault();e.dataTransfer.dropEffect='copy';dropArea.classList.add('tx-dragover');
    };
    dropArea.ondragleave=e=>{if(!dropArea.contains(e.relatedTarget))dropArea.classList.remove('tx-dragover');};
    dropArea.ondrop=e=>{
      if(!Array.from(e.dataTransfer.types).includes('Files'))return;
      e.preventDefault();dropArea.classList.remove('tx-dragover');
      const files=e.dataTransfer.files;
      if(files.length!==1 || !/\.(pdf|docx)$/i.test(files[0].name)) {notice.textContent='请一次拖入一份 PDF 或 DOCX 文件。';return;}
      kind.value='upload';fileInput.files=files;selectKind();notice.textContent='已选择 '+files[0].name+'。';
    };
    const path = id => base+'/'+encodeURIComponent(id);
    start.onclick = async () => {
      const file = fileInput.files[0];
      if (kind.value === 'upload' && !file) { notice.textContent = '请选择 PDF 或 DOCX 文件。'; fileInput.focus(); return; }
      const lang = direction();
      if (lang.source === lang.target) { notice.textContent = '请选择不同的原文与译文语言。'; return; }
      if (!range.hidden) {
        for (const field of range.querySelectorAll('input')) {
          if (!field.checkValidity()) { range.open=true; field.reportValidity(); return; }
          if (field.value) lang[field.name]=Number(field.value);
        }
        if (lang.start_page && lang.end_page && lang.start_page>lang.end_page) { range.open=true; notice.textContent='结束页须大于或等于起始页。'; return; }
      }
      let body;
      if (kind.value === 'upload') {
        body = new FormData(); body.append('file',file); for(const [name,value] of Object.entries(lang)) body.append(name,value);
      } else body = JSON.stringify({...lang,doc_id:doc.id});
      start.disabled = true; notice.textContent = kind.value === 'upload' ? '正在提交文件…' : '正在创建任务…';
      try {
        await api(base,{method:'POST',body});
        if (alive) { notice.textContent = '任务已创建，可以关闭工作台继续阅读。'; await refresh(); }
      } catch (error) { if (alive) notice.textContent = error.message; }
      finally { if (alive) start.disabled = false; }
    };
    function action(key,label) { return '<button class="button small" data-action="'+key+'">'+label+'</button>'; }
    function jobRow(job) {
      const running = job.status === 'running' || job.status === 'queued';
      const finished = job.status === 'completed', done = Math.max(0,Number(job.done)||0), total = Math.max(0,Number(job.total)||0);
      const progress = total ? done+' / '+total+' 段' : '等待提取段落';
      let controls = action('review','校对分段');
      if (running) controls += action('pause','暂停');
      if (job.status === 'paused') controls += action('resume','继续');
      if (job.status === 'failed') controls += action('retry','重试');
      if (!running && (done || job.status==='failed')) controls += action('restart','重新翻译');
      if (finished) controls += '<a class="button small" download href="'+path(job.id)+'/export?format=docx">双语 Word</a>'+
        '<a class="button small" download href="'+path(job.id)+'/export?format=md">Markdown</a>';
      return '<article class="tx-job" data-job="'+esc(job.id)+'" data-doc="'+esc(job.doc_id || '')+'" data-kind="'+esc(job.kind)+'"><div class="tx-job-title"><strong>'+esc(job.title)+'</strong><span>'+esc(states[job.status] || job.status)+'</span></div>'+
        '<div class="tx-job-meta">'+esc(langName(job.source))+' → '+esc(langName(job.target))+' · '+esc(progress)+
        (job.start_page || job.end_page ? ' · PDF '+(Number(job.start_page)||1)+'–'+(Number(job.end_page)||'末')+' 页' : '')+
        (running && stages[job.stage] ? ' · '+stages[job.stage] : '')+(job.current_position?' · '+esc(job.current_position):'')+'</div>'+
        (job.stage==='extracting' && Number(job.units)>0 ? '<div class="tx-job-meta">已提取 '+(Number(job.extracted)||0)+' / '+Number(job.units)+' 个单元</div>' : '')+
        (total?'<progress max="'+total+'" value="'+done+'" aria-label="已翻译段落"></progress>':'')+
        (Number(job.warnings)>0?'<p class="tx-msg">有 '+Number(job.warnings)+' 处内容需在分段中核对。</p>':'')+
        (job.error?'<p class="tx-msg tx-error">'+esc(job.error)+'</p>':'')+'<div class="tx-actions">'+controls+'</div></article>';
    }
    function schedule(active) {
      clearTimeout(timer); if (alive && active) timer = setTimeout(refresh,1800);
    }
    async function refresh() {
      const epoch = ++listEpoch;
      try {
        const data = await api(base);
        if (!alive || epoch!==listEpoch) return;
        listNotice.textContent = '';
        // Preserve keyboard focus on an action across progress updates.
        const focus = document.activeElement;
        const focusRow = list.contains(focus) ? focus.closest('[data-job]')?.dataset.job : null;
        const focusAction = focus?.dataset.action;
        const markup = data.items.map(jobRow).join('') || '<p class="tx-empty">暂无翻译任务。</p>';
        if (list.dataset.previous !== markup) {
          list.innerHTML = markup; list.dataset.previous = markup;
          if (focusRow && focusAction) list.querySelector('[data-job="'+CSS.escape(focusRow)+'"] [data-action="'+CSS.escape(focusAction)+'"]')?.focus({preventScroll:true});
        }
        schedule(data.items.some(j => j.status==='queued' || j.status==='running'));
      } catch (error) { if (alive && epoch===listEpoch) { listNotice.textContent = error.message; schedule(true); } }
    }
    async function segments(id,index) {
      const epoch = ++detailEpoch, count = 12;
      try {
        const data = await api(path(id)+'/segments?offset='+(index*count)+'&limit='+count);
        if (!alive || epoch!==detailEpoch) return;
        reviewing=id; page=index; review.hidden=false;
        const row = list.querySelector('[data-job="'+CSS.escape(String(id))+'"]'),docId=row?.dataset.doc;
        review.innerHTML = '<div class="tx-jobs-heading"><h3>校对分段 · '+esc(row?.querySelector('strong')?.textContent || '')+'</h3><button class="button small" data-close>收起</button></div>'+
          data.items.map(item => '<article class="tx-segment" data-segment="'+esc(item.id)+'"><h4>'+esc(item.position)+
            '<small>'+esc(segmentStates[item.status] || item.status)+'</small></h4>'+
            (Number(item.page)>0 && row?.dataset.kind==='pdf' ? (docId
              ? '<a class="tx-origin" href="#doc='+encodeURIComponent(docId)+'&amp;page='+Number(item.page)+'">返回原文第 '+Number(item.page)+' 页</a>'
              : '<a class="tx-origin" href="'+path(id)+'/source#page='+Number(item.page)+'" target="_blank" rel="noopener">打开原 PDF 第 '+Number(item.page)+' 页</a>') : '')+
            '<details><summary>原文</summary><blockquote>'+esc(item.original)+'</blockquote></details>'+
            (item.machine && item.status==='edited' ? '<details><summary>模型初译</summary><blockquote>'+esc(item.machine)+'</blockquote></details>' : '')+
            '<label class="tx-area">译文<textarea spellcheck="false" maxlength="50000" '+(['done','edited'].includes(item.status)?'':'readonly')+'>'+esc(item.translated || '')+'</textarea></label>'+
            (item.error?'<p class="tx-msg tx-error">'+esc(item.error)+'</p>':'')+
            (['done','edited'].includes(item.status)?'<button class="button small" data-save disabled>保存校订</button> <button class="button small" data-discard hidden>撤销本次修改</button>':'')+'<span class="tx-msg" role="status"></span></article>').join('')+
          (data.items.length?'':'<p class="tx-empty">尚无可校对的段落。完成提取后可重新打开。</p>')+
          '<div class="tx-actions"><button class="button small" data-page="-1" '+(index===0?'disabled':'')+'>上一页</button>'+
          '<span>第 '+(index+1)+' / '+Math.max(1,Math.ceil(data.total/count))+' 页</span>'+
          '<button class="button small" data-page="1" '+((index+1)*count>=data.total?'disabled':'')+'>下一页</button></div>';
        for (const item of review.querySelectorAll('[data-segment]')) {
          const cached=drafts.get(draftKey(id,item.dataset.segment));
          if(cached!==undefined && item.querySelector('[data-save]')) {
            item.querySelector('textarea').value=cached; showDraft(item);
          }
        }
        review.scrollIntoView({block:'start'});
      } catch (error) { if (alive && epoch===detailEpoch) listNotice.textContent=error.message; }
    }
    list.onclick = async e => {
      const button = e.target.closest('[data-action]'); if (!button || button.disabled) return;
      const id = button.closest('[data-job]').dataset.job, key = button.dataset.action;
      if (key === 'review') { await segments(id,0); return; }
      if (key==='restart' && Array.from(drafts.keys()).some(k=>k.startsWith(id+'/'))) {
        listNotice.textContent='此任务还有未保存的校订。请在「校对分段」中保存或撤销后再重新翻译。';return;
      }
      if (key === 'restart' && !window.confirm('使用当前模型和术语表重新翻译？手工校订将保留，其余译文会重新生成。')) return;
      button.disabled = true;
      try {
        await api(path(id)+'/'+key,{method:'POST',body:'{}'}); await refresh();
        if (key==='restart' && reviewing===id && alive) { detailEpoch++; review.hidden=true; reviewing=''; }
      } catch (error) { if (alive) { listNotice.textContent=error.message; button.disabled=false; } }
    };
    function showDraft(item) {
      const input=item.querySelector('textarea'),key=draftKey(reviewing,item.dataset.segment),changed=input.value!==input.defaultValue;
      if(changed)drafts.set(key,input.value);else drafts.delete(key);
      item.querySelector('[data-save]').disabled=!changed || !input.value.trim();
      item.querySelector('[data-discard]').hidden=!changed;
      item.querySelector('.tx-msg').textContent=changed?'有尚未保存的校订。':'';
    }
    review.oninput = e => {
      if (e.target.matches('textarea') && !e.target.readOnly) showDraft(e.target.closest('[data-segment]'));
    };
    review.onclick = async e => {
      if (e.target.closest('a.tx-origin:not([target])')) {
        section.closest('dialog').close(); return;
      }
      const button=e.target.closest('button'); if (!button || button.disabled) return;
      if (button.hasAttribute('data-close')) {
        detailEpoch++; review.hidden=true; reviewing=''; return;
      }
      if (button.hasAttribute('data-page')) { await segments(reviewing,page+Number(button.dataset.page)); return; }
      if (button.hasAttribute('data-discard')) {
        const item=button.closest('[data-segment]'),input=item.querySelector('textarea');input.value=input.defaultValue;showDraft(item);return;
      }
      if (button.hasAttribute('data-save')) {
        const item=button.closest('[data-segment]'), input=item.querySelector('textarea'), saved=input.value, key=draftKey(reviewing,item.dataset.segment);
        button.disabled=true;input.readOnly=true;item.querySelector('[data-discard]').disabled=true;
        try {
          await api(path(reviewing)+'/segments/'+encodeURIComponent(item.dataset.segment),{method:'PATCH',body:JSON.stringify({translated:saved})});
          if(drafts.get(key)===saved)drafts.delete(key);
          if (!alive || !item.isConnected) return;
          input.defaultValue=saved;item.querySelector('[data-discard]').hidden=true;item.querySelector('h4 small').textContent='已校订';item.querySelector('.tx-msg').textContent='已保存';refresh();
        } catch (error) { if (alive) { item.querySelector('.tx-msg').textContent=error.message; button.disabled=false; } }
        finally {input.readOnly=false;item.querySelector('[data-discard]').disabled=false;}
      }
    };
    q('.tx-refresh').onclick=refresh; refresh();
    return () => { alive=false; listEpoch++; detailEpoch++; clearTimeout(timer); };
  }
  return {show};
}
