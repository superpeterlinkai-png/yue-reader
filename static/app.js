import {createTranslationUI} from '/static/translation.js';
import {createReadingLayout} from '/static/reading-layout.js';
import {createReadingPosition} from '/static/reading-position.js';
import {createReadingFind} from '/static/reading-find.js';
import {createLibraryUI} from '/static/library.js';
import * as pdfjs from '/static/vendor/pdf.mjs';
pdfjs.GlobalWorkerOptions.workerSrc = '/static/vendor/pdf.worker.mjs';
const $ = (s, root=document) => root.querySelector(s);
const $$ = (s, root=document) => [...root.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const state = {view:'all', source:'', q:'', tag:'', filter:'', docs:[], offset:0, total:0, doc:null, pdf:null, page:1, renderSerial:0, selection:null, status:null};
let toastTimer, navigationSerial=0, renderTask, textTask, loadingPDF=null, activePDFTask=null;
let activeBook=false, opening=null, recordVisit=false;
const reader=$('#readerView'), host=$('#pageViewport'), zoom=$('#zoomSelect');
const colors = ['#ebd56c','#91bf9a','#8db9dc','#d6a8ca'];
async function api(url, options={}) { const response=await fetch(url,{...options,headers: options.body instanceof FormData ? {} : {'Content-Type':'application/json',...(options.headers||{})}}); let data;try {data=await response.json()}catch {throw new Error(`请求失败 (${response.status})`)}if(!response.ok)throw new Error(data.error||`请求失败 (${response.status})`);return data; }
function toast(message){$('#toast').textContent=message;$('#toast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('#toast').hidden=true,5500)}
async function safe(fn){try{return await fn()}catch(e){console.error(e);toast(e.message||'操作未完成，请重试')}}
function modal(title,html){$('#modalTitle').textContent=title;$('#modalBody').innerHTML=html;if(!$('#modal').open)$('#modal').showModal();$('#selectionToolbar').hidden=true}
function closeModal(){$('#modal').close()}
$('#closeModal').onclick=closeModal;$('#modal').addEventListener('click',e=>{if(e.target===$('#modal'))closeModal()});
function basename(path){return String(path||'').split(/[\\/]/).filter(Boolean).pop()||'导入文件'}
function pageLabel(doc,page){return doc.page_offset!==null && doc.page_offset!==undefined ? `书刊第 ${page-doc.page_offset} 页 · PDF ${page}` : `PDF 第 ${page} 页`}
function citation(doc,page){return [doc.author,`《${doc.title}》`,doc.year,pageLabel(doc,page)].filter(Boolean).join('，')}
function cleanQuote(text){return text.replace(/\r/g,'').trim()}
async function copy(text){try{await navigator.clipboard.writeText(text)}catch{const el=document.createElement('textarea');el.value=text;document.body.append(el);el.select();document.execCommand('copy');el.remove()}toast('已复制')}
function citeText(doc,page,quote){return `${quote}\n\n——${citation(doc,page)}\nhttp://127.0.0.1:8765/#doc=${encodeURIComponent(doc.id)}&page=${page}`}
function downloadText(name,text,type='text/markdown;charset=utf-8'){const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([text],{type}));a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000)}
function docStatus(doc){return doc.status||doc.reading_status||(doc.read_page?'reading':'unread')}
const {loadLibrary,refreshStatus,returnToLibrary}=createLibraryUI({state,$,$$,esc,api,safe,modal,closeModal,toast,basename,docStatus,noteCard,handleNoteClick,openFromLibrary});
const layout=createReadingLayout({
  onGeometryChange:()=>{if(activeBook && !state.loadingDoc)safe(()=>renderPage(true))},
  onFind:()=>find.open(), onBack:()=>travel('back'), onForward:()=>travel('forward')
});
const positions=createReadingPosition({host,pageElement:$('#pdfPage'),zoomSelect:zoom,getDefaultZoom:layout.getDefaultZoom,
  onHistoryChange:({canBack,canForward})=>layout.setHistoryState(canBack,canForward)});
const find=createReadingFind({state,api,openPanel:()=>layout.showFind(),
  goToHit:(page,first)=>{
    if(first && page===state.page)positions.checkpoint();
    return goPage(page,{jump:first});
  }});
host.tabIndex=0;
host.setAttribute('aria-label','文献正文');
const translationUI=createTranslationUI({state,api,esc,toast,copy,pageLabel,refreshNotes});
function noteCard(note,workspace=false){const doc=workspace?{...note,id:note.doc_id}:state.doc;return `<article class="note-card ${workspace?'workspace-card':''}" style="--note-color:${colors.includes(note.color)?note.color:colors[0]}"><button class="note-source" data-note-id="${esc(note.id)}" data-open="${esc(note.doc_id)}" data-page="${note.page}">${workspace?esc(note.title)+' · ':''}${esc(pageLabel(doc,note.page))} ${note.kind==='bookmark'?' · 书签':''} ↗</button>${note.quote?`<blockquote>${esc(note.quote)}</blockquote>`:''}${note.note?`<div class="note-comment">${esc(note.note)}</div>`:''}${(note.tags||[]).length?`<div class="doc-tags">${note.tags.map(t=>`<span class="tag">${esc(t)}</span>`).join('')}</div>`:''}<div class="note-actions"><button data-copy-note="${esc(note.id)}">复制引用</button><button data-edit-note="${esc(note.id)}">编辑</button><button data-delete-note="${esc(note.id)}">删除</button></div></article>`}
async function handleNoteClick(e){let button=e.target.closest('[data-copy-note],[data-edit-note],[data-delete-note]');if(!button)return;const id=button.dataset.copyNote||button.dataset.editNote||button.dataset.deleteNote;const note=[...(state.doc?.notes||[]),...(state.workspaceNotes||[])].find(n=>String(n.id)===id);if(!note)return;if(button.dataset.copyNote){let doc=state.doc?.id===note.doc_id?state.doc:await api(`/api/docs/${note.doc_id}`);await copy(citeText(doc,note.page,note.quote||'')+(note.note?`\n\n我的批注：${note.note}`:''));return}if(button.dataset.editNote){noteModal(note);return}modal('删除这条批注？','<p class="small-hint">删除后，这条摘录和评论将从本地文献库移除。</p><div class="form-actions"><button id="confirmDelete" class="button danger">删除批注</button></div>');$('#confirmDelete').onclick=()=>safe(async()=>{await api(`/api/notes/${id}`,{method:'DELETE'});closeModal();await refreshNotes();toast('批注已删除')})}
async function refreshNotes(){if(state.doc){const id=state.doc.id,doc=await api(`/api/docs/${id}`);if(state.doc?.id!==id)return;state.doc.notes=doc.notes;renderNotes();renderHighlights();find.paintPage()}if(state.view==='workspace')await loadLibrary();await refreshStatus()}
function noteModal(existing=null,selection=state.selection){const quote=existing?.quote||selection?.text||'';let color=existing?.color||colors[0];modal(existing?'编辑批注':'添加批注',`${quote?`<div class="modal-quote">${esc(quote)}</div>`:''}<label class="field">我的批注<textarea id="noteText" placeholder="输入批注">${esc(existing?.note||'')}</textarea></label><div class="colors">${colors.map(c=>`<button class="color-option ${c===color?'active':''}" style="background:${c}" data-color="${c}" aria-label="高亮颜色"></button>`).join('')}</div><label class="field">项目 / 标签（用逗号分隔）<input id="noteTags" placeholder="例如 宗教经验, 论文引言" value="${esc((existing?.tags||[]).join(', '))}"></label><div class="form-actions"><button id="saveNote" class="button primary">保存批注</button></div>`);$$('[data-color]').forEach(b=>b.onclick=()=>{color=b.dataset.color;$$('[data-color]').forEach(x=>x.classList.toggle('active',x===b))});$('#saveNote').onclick=()=>safe(async()=>{const payload={note:$('#noteText').value.trim(),color,tags:$('#noteTags').value.split(/[,，]/).map(t=>t.trim()).filter(Boolean)};if(!quote&&!payload.note){toast('请写下批注内容');return}if(existing)await api(`/api/notes/${existing.id}`,{method:'PATCH',body:JSON.stringify(payload)});else await api(`/api/docs/${state.doc.id}/notes`,{method:'POST',body:JSON.stringify({...payload,page:selection?.page||state.page,quote,rects:selection?.rects||[],kind:quote?'highlight':'note'})});closeModal();window.getSelection()?.removeAllRanges();await refreshNotes();toast('已保存')})}
function openFromLibrary(id,page=null,options={}) {
  const fragment='doc='+encodeURIComponent(id)+(page?'&page='+encodeURIComponent(page):'');
  opening={id:String(id),fragment,...options};
  location.hash=fragment;
}

function clearSelection() {
  state.selection=null;
  $('#selectionToolbar').hidden=true;
  window.getSelection()?.removeAllRanges();
  translationUI.closeSelection();
}

function releaseView() {
  positions.leave();
  find.reset();
  layout.resetTransient();
  clearSelection();
  activeBook=false;
}

function setPageURL(page) {
  history.replaceState(null,'','#doc='+encodeURIComponent(state.doc.id)+'&page='+page);
}

// PDF.js exposes destroy() on the loading task, not on the document proxy.
function disposePDFTask(task) {
  if(task)void Promise.resolve().then(()=>task.destroy()).catch(error=>console.warn('PDF cleanup failed',error));
}

async function openDoc(id,requested,epoch,options) {
  const same=String(state.doc?.id)===String(id) && state.pdf;
  const changing=!same;
  const returning=!activeBook;
  if(changing && activeBook)releaseView();
  $('#libraryView').hidden=true;
  reader.hidden=false;
  if(changing) {
    state.loadingDoc=true;
    $('#pageLoading').textContent='正在打开文献…';
    $('#pageLoading').hidden=false;
    let task;
    try {
      const detail=await api('/api/docs/'+encodeURIComponent(id));
      if(epoch!==navigationSerial)return;
      task=pdfjs.getDocument({url:'/api/docs/'+encodeURIComponent(id)+'/file',cMapUrl:'/static/vendor/cmaps/',
        cMapPacked:true,standardFontDataUrl:'/static/vendor/standard_fonts/',wasmUrl:'/static/vendor/wasm/',isEvalSupported:false});
      loadingPDF=task;
      const pdf=await task.promise;
      if(epoch!==navigationSerial)return;
      if(renderTask){renderTask.cancel();await renderTask.promise.catch(()=>{})}
      if(epoch!==navigationSerial)return;
      const previousTask=activePDFTask;
      loadingPDF=null;
      activePDFTask=task;
      state.pdf=pdf;
      state.doc=detail;
      disposePDFTask(previousTask);
      $('#readerTitle').textContent=detail.title;
      $('#readerAuthor').textContent=[detail.author,detail.year].filter(Boolean).join(' · ');
      $('#revisionNotice').hidden=!detail.content_changed;
      $('#pageTotal').textContent='/ '+detail.page_count;
      $('#pageInput').max=detail.page_count;
      $('#readingStatus').value=docStatus(detail);
      $('#readerFavorite').textContent=detail.favorite?'★':'☆';
      $('#pageText').value='';
      renderOutline();renderNotes();
      restoreOCRJob(detail.id);
    } catch(error) {
      if(epoch!==navigationSerial)return;
      state.loadingDoc=false;
      if(task && loadingPDF===task){loadingPDF=null;disposePDFTask(task)}
      history.replaceState(null,'',location.pathname+location.search);
      await route();
      toast('无法打开这篇文献：'+(error.message||'请检查原文件位置后重试。'));
      return;
    }
  }
  if(epoch!==navigationSerial)return;
  state.loadingDoc=false;
  if(returning || changing) {
    state.page=positions.enter(state.doc,requested,{resume:!requested});
    if(options?.rect?.length)positions.turn(state.page,{rect:options.rect});
    recordVisit=true;
  } else if(requested) {
    state.page=positions.turn(requested,{jump:true,rect:options?.rect})||state.page;
  }
  activeBook=true;
  setPageURL(state.page);
  $('#pageInput').value=state.page;
  if(options?.term) {
    $('#pageLoading').hidden=false;
    find.preview(options.term,true);
  }
  await renderPage();
}

const progressWrites=new Map();
function saveProgress(doc,page) {
  if(!recordVisit && doc.read_page===page && !progressWrites.has(doc.id))return;
  recordVisit=false;
  const current=progressWrites.get(doc.id);
  if(current){current.next=page;return}
  const entry={next:page};
  progressWrites.set(doc.id,entry);
  entry.done=safe(async()=>{
    try {
      while(entry.next!==null){
        const next=entry.next;
        entry.next=null;
        const patch={read_page:next};
        if(docStatus(doc)==='unread')patch.status='reading';
        await api('/api/docs/'+doc.id,{method:'PATCH',body:JSON.stringify(patch)});
        doc.read_page=next;
        if(patch.status && docStatus(doc)==='unread'){
          doc.status='reading';
          if(state.doc===doc)$('#readingStatus').value='reading';
        }
      }
    } finally {progressWrites.delete(doc.id)}
  });
}
async function renderPage(keepPosition=false){
  if(!state.pdf||!activeBook||state.loadingDoc||reader.hidden)return;
  const ticket=positions.beginRender(state.page,{keep:keepPosition});
  const serial=++state.renderSerial, doc=state.doc, pdf=state.pdf, docId=doc.id, pageNumber=state.page;
  const active=()=>serial===state.renderSerial&&state.doc?.id===docId&&state.page===pageNumber&&!$('#readerView').hidden;
  $('#selectionToolbar').hidden=true;state.selection=null;
  if(renderTask){renderTask.cancel();try{await renderTask.promise}catch{}}if(!active())return;
  if(textTask)textTask.cancel();$('#pageLoading').textContent='正在绘制页面…';$('#pageLoading').hidden=false;
  try{
    const page=await pdf.getPage(pageNumber);if(!active())return;
    const base=page.getViewport({scale:1}),host=$('#pageViewport');
    const available=host.clientWidth-parseFloat(getComputedStyle(host).paddingLeft)-parseFloat(getComputedStyle(host).paddingRight);
    const zoomMode=$('#zoomSelect').value;
    const padding=getComputedStyle(host);
    const availableHeight=host.clientHeight-parseFloat(padding.paddingTop)-parseFloat(padding.paddingBottom);
    const scale=zoomMode==='page'?Math.max(.1,Math.min(available/base.width,availableHeight/base.height))
      :zoomMode==='fit'?Math.max(.1,available/base.width):Number(zoomMode);
    const viewport=page.getViewport({scale}),dpr=Math.min(window.devicePixelRatio||1,2),canvas=$('#pdfCanvas');
    canvas.width=Math.round(viewport.width*dpr);canvas.height=Math.round(viewport.height*dpr);canvas.style.width=`${viewport.width}px`;canvas.style.height=`${viewport.height}px`;
    $('#pdfPage').style.width=`${viewport.width}px`;$('#pdfPage').style.height=`${viewport.height}px`;
    $('#pdfPage').style.setProperty('--scale-factor',scale);$('#pdfPage').style.setProperty('--total-scale-factor',scale);
    $('#textLayer').replaceChildren();$('#textLayer').classList.remove('ocr-layer');$('#linkLayer').replaceChildren();$('#highlightLayer').replaceChildren();
    renderTask=page.render({canvasContext:canvas.getContext('2d'),viewport,transform:dpr!==1?[dpr,0,0,dpr,0,0]:null});
    await renderTask.promise;if(!active())return;
    const content=await page.getTextContent();if(!active())return;
    textTask=new pdfjs.TextLayer({textContentSource:content,container:$('#textLayer'),viewport});await textTask.render();if(!active())return;
    renderHighlights();await renderLinks(page,viewport,serial);if(!active())return;const recognized=await api(`/api/docs/${docId}/text?page=${pageNumber}`);if(!active())return;if(recognized.words?.length)renderOCRLayer(recognized);
    $('#pageInput').value=pageNumber;$('#printedPage').textContent=doc.page_offset!=null?`书刊第 ${pageNumber-doc.page_offset} 页`:'';
    $('#pageBottomLabel').textContent=`${pageNumber} / ${pdf.numPages}`;
    $('#prevPage').disabled=$('#prevBottom').disabled=pageNumber===1;$('#nextPage').disabled=$('#nextBottom').disabled=pageNumber===pdf.numPages;
    $('#pageLoading').hidden=true;positions.finishRender(ticket);find.paintPage();$$('.toc-item').forEach(x=>x.classList.toggle('active',Number(x.dataset.tocPage)===pageNumber));
    if(!$('#textPanel').hidden)await loadPageText();if(!active())return;
    saveProgress(doc,pageNumber);
  }catch(e){
    positions.cancelRender(ticket);
    if(e.name!=='RenderingCancelledException' && e.name!=='AbortException' && active())throw e;
  }finally{if(active())$('#pageLoading').hidden=true}
}
async function renderLinks(page,viewport,serial) {
  const docPDF=state.pdf,annotations=await page.getAnnotations();
  if(serial!==state.renderSerial)return;
  for(const item of annotations) {
    if(item.subtype!=='Link'||(!item.dest&&!item.url))continue;
    const r=viewport.convertToViewportRectangle(item.rect);
    const el=document.createElement(item.url?'a':'button');
    el.className='pdf-link';
    Object.assign(el.style,{left:Math.min(r[0],r[2])+'px',top:Math.min(r[1],r[3])+'px',
      width:Math.abs(r[2]-r[0])+'px',height:Math.abs(r[3]-r[1])+'px'});
    if(item.url){
      try {
        const url=new URL(item.url);
        if(!['http:','https:'].includes(url.protocol))continue;
        el.href=url.href;el.target='_blank';el.rel='noopener noreferrer';el.title=url.href;
      }catch{continue}
    } else {
      el.title='跳转到引用位置';
      el.onclick=()=>safe(async()=>{
        const dest=typeof item.dest==='string'?await docPDF.getDestination(item.dest):item.dest;
        if(!dest || docPDF!==state.pdf)return;
        const idx=Number.isInteger(dest[0])?dest[0]:await docPDF.getPageIndex(dest[0]);
        const destPage=await docPDF.getPage(idx+1);
        if(docPDF!==state.pdf || state.page!==page.pageNumber || reader.hidden)return;
        const kind=dest[1]?.name;
        const y=kind==='XYZ'?dest[3]:['FitH','FitBH'].includes(kind)?dest[2]:null;
        let rect=null;
        if(Number.isFinite(y)) {
          const v=destPage.getViewport({scale:1});
          const [x,top]=v.convertToViewportPoint(kind==='XYZ' && Number.isFinite(dest[2])?dest[2]:destPage.view[0],y);
          rect=[x/v.width,top/v.height,.002,.002];
        }
        await goPage(idx+1,{jump:true,rect});
      });
    }
    $('#linkLayer').append(el);
  }
}

async function showPage(page,keep=false) {
  clearSelection();
  state.page=page;
  $('#pageInput').value=page;
  setPageURL(page);
  await renderPage(keep);
}
async function goPage(value,{jump=false,rect=null}={}) {
  if(!activeBook||state.loadingDoc)return;
  const page=Math.max(1,Math.min(state.pdf.numPages,Math.trunc(Number(value))));
  if(!Number.isFinite(page)){ $('#pageInput').value=state.page;return }
  if(page===state.page && !rect){$('#pageInput').value=state.page;find.paintPage();return}
  positions.turn(page,{jump,rect});
  await showPage(page,true);
}
function travel(which) {
  if(!activeBook||state.loadingDoc)return;
  const page=positions[which]();
  if(page)safe(()=>showPage(page,true));
}
const flip = delta => safe(()=>goPage(state.page+delta));
$('#prevPage').onclick=$('#prevBottom').onclick=()=>flip(-1);
$('#nextPage').onclick=$('#nextBottom').onclick=()=>flip(1);
$('#pageInput').onchange=e=>safe(()=>goPage(e.target.value,{jump:true}));
$('#pageInput').onkeydown=e=>{
  if(e.key==='Enter'){e.preventDefault();e.target.blur();host.focus({preventScroll:true})}
};
zoom.onchange=()=>safe(()=>renderPage(true));
$('#backLibrary').onclick=()=>{location.hash=''};
async function route() {
  const epoch=++navigationSerial;
  state.renderSerial++;
  const pendingTask=loadingPDF;
  loadingPDF=null;
  disposePDFTask(pendingTask);
  const fragment=location.hash.slice(1), params=new URLSearchParams(fragment);
  if(params.get('doc')){
    const opts=opening?.fragment===fragment?opening:null;
    opening=null;
    await openDoc(params.get('doc'),params.get('page'),epoch,opts);
  } else {
    opening=null;
    releaseView();
    state.loadingDoc=false;
    $('#pageLoading').hidden=true;
    reader.hidden=true;
    $('#libraryView').hidden=false;
    await Promise.all(Array.from(progressWrites.values(),write=>write.done));
    if(epoch!==navigationSerial)return;
    await refreshStatus();
    if(epoch===navigationSerial)await returnToLibrary(()=>epoch===navigationSerial);
  }
}
$('#acknowledgeRevision').onclick=()=>safe(async()=>{const doc=state.doc;await api(`/api/docs/${doc.id}`,{method:'PATCH',body:JSON.stringify({content_changed:false})});doc.content_changed=0;if(state.doc?.id===doc.id)$('#revisionNotice').hidden=true});
window.addEventListener('hashchange',()=>safe(route));
$('#readerFavorite').onclick=()=>safe(async()=>{state.doc=await api(`/api/docs/${state.doc.id}`,{method:'PATCH',body:JSON.stringify({favorite:!state.doc.favorite})});const detail=await api(`/api/docs/${state.doc.id}`);state.doc=detail;$('#readerFavorite').textContent=state.doc.favorite?'★':'☆';toast(state.doc.favorite?'已收藏':'已取消收藏')});
$('#readingStatus').onchange=e=>safe(async()=>{const status=e.target.value;await api(`/api/docs/${state.doc.id}`,{method:'PATCH',body:JSON.stringify({status})});state.doc.status=status;toast('阅读状态已保存')});
function renderOutline(){const source=state.doc.outline_source;$('#outlineSource').textContent=({native:'文献原有目录',embedded:'文献原有目录',candidate:'自动识别 · 请核对',manual:'手动校正目录',needs_ocr:'扫描件 · 需 OCR',needs_page_calibration:'目录页已识别 · 请校准页码',none:'暂无目录'})[source]||source||'暂无目录';$('#outlineList').innerHTML=(state.doc.outline||[]).map(x=>`<button class="toc-item" style="padding-left:${7+Math.min(5,(x.level||1)-1)*12}px" data-toc-page="${x.page}">${esc(x.title)}<small>${x.page}</small></button>`).join('')||'<p class="small-hint">这篇文献还没有可跳转的目录。可识别文中标题，或手动添加。</p>'}
$('#outlineList').onclick=e=>{const b=e.target.closest('[data-toc-page]');if(b)safe(()=>goPage(b.dataset.tocPage,{jump:true}))};
$('#generateOutline').onclick=()=>safe(async()=>{const b=$('#generateOutline');b.disabled=true;b.textContent='正在识别标题…';try{const result=await api(`/api/docs/${state.doc.id}/outline`,{method:'POST',body:'{}'});state.doc.outline=result.items;state.doc.outline_source=result.source;renderOutline();toast(result.notice||(result.items?.length?`已生成 ${result.items.length} 项目录，请核对标题与跳页`:'未识别出可靠标题；扫描件可先 OCR，或手动添加目录'))}finally{b.disabled=false;b.textContent='识别文献目录'}});
$('#editOutline').onclick=()=>{modal('编辑目录',`<p class="small-hint">页码填写 PDF 页序（从 1 开始）。修改只保存在阅读站；导出 PDF 时可嵌入目录。</p><div class="toc-edit-row muted"><span>层级</span><span>标题</span><span>PDF 页</span><span></span></div><div id="outlineEditor" class="outline-editor"></div><button id="addTocRow" class="button small">＋ 添加条目</button><div class="form-actions"><button id="saveOutline" class="button primary">保存目录</button></div>`);const add=(x={level:1,title:'',page:state.page})=>{const row=document.createElement('div');row.className='toc-edit-row';row.innerHTML=`<select aria-label="目录层级">${[1,2,3,4,5,6].map(n=>`<option ${n===x.level?'selected':''}>${n}</option>`).join('')}</select><input value="${esc(x.title)}" placeholder="章节标题" aria-label="章节标题"><input type="number" min="1" max="${state.doc.page_count}" value="${x.page}" aria-label="章节页码"><button title="删除条目">×</button>`;$('button',row).onclick=()=>row.remove();$('#outlineEditor').append(row)};(state.doc.outline||[]).forEach(add);$('#addTocRow').onclick=()=>add();$('#saveOutline').onclick=()=>safe(async()=>{const items=$$('.toc-edit-row',$('#outlineEditor')).map(r=>({level:Number($('select',r).value),title:$('input',r).value.trim(),page:Number($('input[type=number]',r).value)})).filter(x=>x.title);const result=await api(`/api/docs/${state.doc.id}/outline`,{method:'PUT',body:JSON.stringify({items})});state.doc.outline=result.items;state.doc.outline_source=result.source;renderOutline();closeModal();toast('目录已保存')})};
$$('.panel-tabs button').forEach(b=>b.onclick=()=>{const tab=b.dataset.tab;$$('.panel-tabs button').forEach(x=>x.classList.toggle('active',x===b));for(const name of ['outline','find','text'])$(`#${name}Panel`).hidden=name!==tab;if(tab==='text')safe(loadPageText);if(tab==='find')$('#docSearch').focus()});
async function loadPageText(){if(!state.doc||state.loadingDoc)return;const docId=state.doc.id,page=state.page;$('#pageText').value='';const data=await api(`/api/docs/${docId}/text?page=${page}`);if(state.doc?.id!==docId||state.page!==page)return;$('#pageText').value=data.text||'';$('#pageText').placeholder=data.text?'':'这页没有可提取文字。点击上方 OCR 识别当前页。'}
$('#ocrBtn').onclick=()=>safe(async()=>{if(!state.doc||state.loadingDoc){toast('文献正在加载，请稍候');return}const b=$('#ocrBtn'),docId=state.doc.id,page=state.page;b.disabled=true;b.textContent='正在本机识字…';try{const data=await api(`/api/docs/${docId}/ocr`,{method:'POST',body:JSON.stringify({page})});if(state.doc?.id===docId&&state.page===page){$('#pageText').value=data.text;if(data.words?.length)renderOCRLayer(data)}toast(`PDF 第 ${page} 页识字完成，文字已加入索引`)}finally{b.disabled=false;b.textContent='识别当前页 OCR'}});
function selectedPageText(){const el=$('#pageText');const text=el.value.slice(el.selectionStart,el.selectionEnd).trim();if(!text){toast('先在文字区选择需要的段落');return null}return {text:cleanQuote(text),rects:[],page:state.page}}
$('#textQuote').onclick=()=>{const s=selectedPageText();if(s)noteModal(null,s)};$('#textTranslate').onclick=()=>{const s=selectedPageText();if(s)translationUI.selection(s)};$('#copyPageText').onclick=()=>safe(()=>copy($('#pageText').value));
function renderNotes(){const notes=state.doc.notes||[];$('#readerNoteCount').textContent=notes.length;$('#readerNotes').innerHTML=notes.map(n=>noteCard(n)).join('')||'<div class="small-hint">暂无批注。选中文字可添加批注。</div>'}
function renderHighlights(){$('#highlightLayer').innerHTML=(state.doc?.notes||[]).filter(n=>Number(n.page)===state.page).flatMap(n=>(n.rects||[]).map(r=>`<div class="highlight" style="left:${r[0]*100}%;top:${r[1]*100}%;width:${r[2]*100}%;height:${r[3]*100}%;background:${colors.includes(n.color)?n.color:colors[0]}"></div>`)).join('')}
$('#readerNotes').onclick=e=>safe(async()=>{const open=e.target.closest('[data-open]');if(open){const note=state.doc.notes.find(n=>String(n.id)===open.dataset.noteId);await goPage(open.dataset.page,{jump:true,rect:note?.rects?.[0]});return}await handleNoteClick(e)});
$('#newNote').onclick=()=>noteModal(null,{text:'',rects:[],page:state.page});
$('#bookmarkBtn').onclick=()=>safe(async()=>{await api(`/api/docs/${state.doc.id}/notes`,{method:'POST',body:JSON.stringify({page:state.page,quote:'',note:'',color:colors[0],rects:[],kind:'bookmark',tags:[]})});await refreshNotes();toast('已添加当前页书签')});
$('#textLayer').addEventListener('mouseup',()=>setTimeout(captureSelection,10));
function captureSelection(){const sel=window.getSelection();if(!sel?.rangeCount||sel.isCollapsed){$('#selectionToolbar').hidden=true;return}const range=sel.getRangeAt(0);if(!$('#textLayer').contains(range.commonAncestorContainer))return;const text=cleanQuote(sel.toString());if(!text)return;const pageRect=$('#pdfPage').getBoundingClientRect();const rects=[...range.getClientRects()].filter(r=>r.width>1&&r.height>1).map(r=>{const x=Math.max(r.left,pageRect.left),y=Math.max(r.top,pageRect.top);return [(x-pageRect.left)/pageRect.width,(y-pageRect.top)/pageRect.height,(Math.min(r.right,pageRect.right)-x)/pageRect.width,(Math.min(r.bottom,pageRect.bottom)-y)/pageRect.height]}).filter(r=>r[2]>0&&r[3]>0);state.selection={text,rects,page:state.page};const r=range.getBoundingClientRect(),bar=$('#selectionToolbar');bar.hidden=false;bar.style.left=`${Math.max(8,Math.min(window.innerWidth-bar.offsetWidth-8,r.left))}px`;bar.style.top=`${Math.max(8,r.top-bar.offsetHeight-10)}px`}
$('#selectionToolbar').addEventListener('mousedown',e=>e.preventDefault());$('#selectionToolbar').onclick=e=>safe(async()=>{const b=e.target.closest('[data-selection]');if(!b||!state.selection)return;const s={...state.selection};$('#selectionToolbar').hidden=true;if(b.dataset.selection==='cite'){await copy(citeText(state.doc,s.page,s.text));return}if(b.dataset.selection==='note'){noteModal(null,s);return}if(b.dataset.selection==='translate'){translationUI.selection(s);return}await api(`/api/docs/${state.doc.id}/notes`,{method:'POST',body:JSON.stringify({page:s.page,quote:s.text,note:'',color:colors[0],rects:s.rects,kind:'highlight',tags:[]})});window.getSelection()?.removeAllRanges();await refreshNotes();toast('高亮已保存')});
document.addEventListener('mousedown',e=>{if(!e.target.closest('#selectionToolbar')&&!e.target.closest('#textLayer'))$('#selectionToolbar').hidden=true});

$('#metadataBtn').onclick=()=>{const d=state.doc;modal('书目信息与引用页码',`<div class="form-grid">${[['title','题名'],['author','作者'],['year','年份'],['journal','期刊 / 书名'],['publisher','出版社'],['doi','DOI']].map(([key,label])=>`<label class="field ${key==='title'?'full':''}">${label}<input data-meta="${key}" value="${esc(d[key])}"></label>`).join('')}<label class="field full">项目 / 标签（用逗号分隔）<input id="metaTags" value="${esc((d.tags||[]).join(', '))}"></label><label class="field full">当前 PDF 第 ${state.page} 页，对应的书刊印刷页码<input id="printedPageValue" type="number" value="${d.page_offset!=null?state.page-d.page_offset:''}" placeholder="未确认时留空，引用将标明 PDF 页序"></label></div><p class="small-hint">按固定页差校准整篇文献。前言罗马页码、拼接文献等不连续页码，引用前请逐条核对。书目信息以你填写的为准。</p><div class="source-path">${esc(d.path)}</div><div class="form-actions"><button id="saveMetadata" class="button primary">保存信息</button></div>`);$('#saveMetadata').onclick=()=>safe(async()=>{const data={};$$('[data-meta]').forEach(el=>data[el.dataset.meta]=el.value.trim());data.tags=$('#metaTags').value.split(/[,，]/).map(x=>x.trim()).filter(Boolean);const printed=$('#printedPageValue').value;data.page_offset=printed===''?null:state.page-Number(printed);await api(`/api/docs/${d.id}`,{method:'PATCH',body:JSON.stringify(data)});state.doc=await api(`/api/docs/${d.id}`);$('#readerTitle').textContent=state.doc.title;$('#readerAuthor').textContent=[state.doc.author,state.doc.year].filter(Boolean).join(' · ');$('#printedPage').textContent=state.doc.page_offset!=null?`书刊第 ${state.page-state.doc.page_offset} 页`:'';renderNotes();closeModal();await refreshStatus(true);toast('书目与页码已保存')})};
$('#readerExportBtn').onclick=()=>{const id=state.doc.id;modal('导出',`<div class="export-list"><a class="export-item" href="/api/docs/${id}/export?format=pdf&ocr=1"><span>↓</span><div><strong>可复制文字的 PDF 副本</strong><small>加入已识别页面的 OCR 文字层、目录与批注</small></div></a>${[['pdf','带目录与批注的 PDF','生成可带走的副本，原文件保持原样'],['md','摘录与批注 · Markdown','保留原文、评论、页码及回跳链接'],['ris','书目 · RIS','可导入 Zotero 等文献管理器'],['bib','书目 · BibTeX','用于 LaTeX 论文和书目管理']].map(([format,title,desc])=>`<a class="export-item" href="/api/docs/${id}/export?format=${format}"><span>↓</span><div><strong>${title}</strong><small>${desc}</small></div></a>`).join('')}<a class="export-item" href="/api/docs/${id}/file" target="_blank"><span>↗</span><div><strong>打开原始 PDF</strong><small>使用浏览器查看或打印</small></div></a></div>`)};
$('#helpBtn').onclick=()=>modal('使用说明',`<div class="help-body"><ol><li><b>找到文献：</b>从左侧展开原资料夹，或选择文献集。搜索可选题名、作者与路径、正文或批注；勾选多篇后可批量加入文献集、添加标签和设置阅读状态。扫描件正文需先做 OCR。</li><li><b>阅读与批注：</b>选中文字后高亮、写评论、复制带出处引文或翻译。左右方向键翻页，阅读进度会自动保存。</li><li><b>校准引用：</b>在「书目信息」填写作者、年份及当前页的印刷页码。未校准时一律标为 PDF 页序。</li><li><b>整理写作材料：</b>在「摘录工作台」跨文献搜索、按标签筛选并导出；每条摘录都可返回原页。</li><li><b>目录与扫描件：</b>原有目录直接显示；没有目录可识别标题或手动添加。扫描件在「文字 / OCR」按页识字，识别文字可复制并进入全文索引。</li><li><b>保存成果：</b>导出带目录与批注的 PDF 副本、Markdown 笔记、RIS / BibTeX 书目。「备份阅读数据」保存文献库状态，原始 PDF 仍需自行保留。</li></ol><p><kbd>Ctrl K</kbd> 搜索文献　<kbd>← →</kbd> 翻页　<kbd>Ctrl F</kbd> 文内检索　<kbd>Alt ←</kbd> 返回跳转前的位置　<kbd>F8</kbd> 专注阅读　<kbd>Esc</kbd> 关闭弹窗</p><p class="small-hint">复制到 Word 的引文为可编辑文本。需要 Word 动态引文时，可把 RIS 导入现有 Zotero，使用 Zotero 的 Word 插件。</p></div>`);
function pageStep(direction){
  const remainder=direction>0?host.scrollHeight-host.clientHeight-host.scrollTop:host.scrollTop;
  if(remainder>2){
    host.scrollBy(0,direction*Math.min(remainder,Math.max(40,host.clientHeight-60)));
    return;
  }
  if(direction<0 && state.page>1){
    const expected=state.page-1, pdf=state.pdf;
    safe(async()=>{
      await goPage(expected);
      if(activeBook && state.pdf===pdf && state.page===expected)host.scrollTop=host.scrollHeight;
    });
  }else flip(direction);
}
document.addEventListener('keydown',e=>{
  if(e.defaultPrevented||e.isComposing||document.querySelector('dialog[open]')||e.target.closest?.('#passageTranslator'))return;
  if(e.key==='Escape' && !reader.hidden){
    if(layout.closeTransient() || layout.exitFocus()){
      e.preventDefault();host.focus({preventScroll:true});return;
    }
    if(e.target===$('#docSearch')){host.focus({preventScroll:true});e.preventDefault();return}
  }
  const editing=e.target.isContentEditable||e.target.closest?.('input,textarea,select');
  const mod=e.ctrlKey||e.metaKey;
  if(mod && !e.altKey && e.key.toLowerCase()==='k' && !editing){
    e.preventDefault();location.hash='';setTimeout(()=>$('#globalSearch').focus(),50);return;
  }
  if(editing||!activeBook||state.loadingDoc||reader.hidden)return;
  if(e.altKey && !mod && ['ArrowLeft','ArrowRight'].includes(e.key)){
    e.preventDefault();travel(e.key==='ArrowLeft'?'back':'forward');return;
  }
  if(mod && !e.altKey && ['0','2'].includes(e.key)){
    e.preventDefault();zoom.value=e.key==='0'?'page':'fit';zoom.dispatchEvent(new Event('change'));return;
  }
  if(mod||e.altKey||e.shiftKey)return;
  if(e.key==='F8'){e.preventDefault();layout.toggleFocus();return}
  const directions={ArrowLeft:-1,ArrowRight:1,PageDown:1,PageUp:-1};
  if(e.key in directions){
    e.preventDefault();if(e.key.startsWith('Page'))pageStep(directions[e.key]);else flip(directions[e.key]);
  }
});
let resizeTimer;window.addEventListener('resize',()=>{clearTimeout(resizeTimer);resizeTimer=setTimeout(()=>{if(!$('#readerView').hidden&&state.pdf)safe(()=>renderPage(true))},250)});
let lastCount=null,wasScanning=false;setInterval(()=>safe(async()=>{await refreshStatus();if($('#readerView').hidden&&(lastCount!==null&&lastCount!==state.status.documents||wasScanning&&!state.status.scan?.running))await loadLibrary();lastCount=state.status.documents;wasScanning=state.status.scan?.running}),7000);
$('#readerView').addEventListener('click',e=>{if(state.loadingDoc&&!e.target.closest('#backLibrary')){e.preventDefault();e.stopImmediatePropagation();toast('文献正在加载，请稍候')}},true);
safe(route);


function renderOCRLayer(data){
  if(!data.words?.length)return;
  const layer=$('#textLayer'),page=$('#pdfPage'),width=page.clientWidth,height=page.clientHeight;
  layer.replaceChildren();layer.classList.add('ocr-layer');
  const measure=document.createElement('canvas').getContext('2d');
  for(const word of data.words){
    if(!word.text||!Array.isArray(word.bbox)||word.bbox.length!==4)continue;
    const [x,y,w,h]=word.bbox;if(w<=0||h<=0)continue;
    const font=Math.max(5,h*height*.87);measure.font=`${font}px "Microsoft YaHei", Arial, sans-serif`;
    const natural=Math.max(1,measure.measureText(word.text).width);
    const span=document.createElement('span');span.textContent=word.text;
    Object.assign(span.style,{left:`${x*width}px`,top:`${y*height}px`,fontSize:`${font}px`,height:`${h*height}px`,transform:`scaleX(${w*width/natural})`});
    layer.append(span,document.createTextNode('\n'));
  }
}
let ocrJobTimer,activeOCRJob=null;
function drawOCRJob(job){
  if(String(state.doc?.id)!==String(job.doc_id))return;
  const status=$('#ocrJobStatus');status.hidden=false;
  const labels={queued:'等待识别',running:'正在识别',completed:'识别完成',cancelled:'已停止',interrupted:'上次任务已中断',failed:'识别未完成'};
  status.innerHTML=`${labels[job.status]||job.status} · ${job.done||0} / ${job.total} 页${job.current_page?' · 当前 PDF '+job.current_page+' 页':''}${job.skipped?'（跳过已识别 '+job.skipped+' 页）':''}${job.errors?.length?' · '+job.errors.length+' 页未成功':''}`;
  if(['queued','running'].includes(job.status)){
    const cancel=document.createElement('button');cancel.className='text-button';cancel.textContent=job.cancel_requested?'正在停止…':'停止任务';cancel.disabled=job.cancel_requested;
    cancel.onclick=()=>safe(async()=>{const updated=await api(`/api/jobs/${job.id}/cancel`,{method:'POST',body:'{}'});drawOCRJob(updated)});status.append(document.createElement('br'),cancel);
  }else if(['cancelled','interrupted','failed'].includes(job.status)||(job.status==='completed'&&job.errors?.length)){
    const resume=document.createElement('button');resume.className='text-button';resume.textContent='继续未完成的页面';resume.onclick=()=>safe(async()=>{const updated=await api(`/api/docs/${job.doc_id}/ocr-job`,{method:'POST',body:JSON.stringify({start:job.start,end:job.end,force:false})});watchOCRJob(updated)});status.append(document.createElement('br'),resume);
  }
  if(job.errors?.length){const details=document.createElement('details'),summary=document.createElement('summary');summary.textContent='查看识别问题';details.append(summary);for(const error of job.errors){const p=document.createElement('p');p.textContent=`第 ${error.page||'?'} 页：${error.error}`;details.append(p)}status.append(details)}
}
function watchOCRJob(job){
  clearTimeout(ocrJobTimer);activeOCRJob=job;drawOCRJob(job);
  if(['queued','running'].includes(job.status))ocrJobTimer=setTimeout(()=>safe(async()=>{const next=await api(`/api/jobs/${job.id}`);watchOCRJob(next);if(!['queued','running'].includes(next.status)&&String(state.doc?.id)===String(next.doc_id)&&!$('#readerView').hidden){await loadPageText();await renderPage();toast('OCR 任务已结束，成功识别的页面已加入搜索')}}),1800);
}
async function restoreOCRJob(docId){try{const data=await api(`/api/jobs?doc_id=${docId}`);if(String(state.doc?.id)!==String(docId))return;$('#ocrJobStatus').hidden=true;if(data.items?.length)watchOCRJob(data.items[0])}catch{}}
$('#batchOCRBtn').onclick=()=>{
  const doc=state.doc;modal('按页码范围识别',`<p class="small-hint">全部在本机处理。成功识别的页面会保存到搜索索引，并能直接在 PDF 上选字。大书可以分段处理，也可随时停止后继续。</p><div class="form-grid"><label class="field">开始 PDF 页<input id="ocrStart" type="number" min="1" max="${doc.page_count}" value="${state.page}"></label><label class="field">结束 PDF 页<input id="ocrEnd" type="number" min="1" max="${doc.page_count}" value="${state.page}"></label></div><div class="form-actions"><button id="ocrWholeBook" class="button">选择整篇（${doc.page_count} 页）</button><button id="startOCRJob" class="button primary">开始本地识别</button></div>`);
  $('#ocrWholeBook').onclick=()=>{$('#ocrStart').value=1;$('#ocrEnd').value=doc.page_count};
  $('#startOCRJob').onclick=()=>safe(async()=>{const job=await api(`/api/docs/${doc.id}/ocr-job`,{method:'POST',body:JSON.stringify({start:Number($('#ocrStart').value),end:Number($('#ocrEnd').value)})});closeModal();watchOCRJob(job);toast('OCR 任务已开始，可以继续阅读')});
};
