export function createLibraryUI({state,$,$$,esc,api,safe,modal,closeModal,toast,basename,docStatus,noteCard,handleNoteClick,openFromLibrary}) {
  const preferencesKey='yue.library.preferences.v2';
  let preferences={};try{preferences=JSON.parse(localStorage.getItem(preferencesKey)||'{}')}catch{}
  Object.assign(state,{folder:'',collection:'',selected:new Set(),facets:null,
    searchIn:['metadata','fulltext','notes','all'].includes(preferences.searchIn)?preferences.searchIn:'metadata',
    sort:['title','author','recent','added'].includes(preferences.sort)?preferences.sort:'title'});
  let listSerial=0, listLoading=false, searchTimer, facetPromise, facetSignature='', preferredSort=state.sort;
  const expanded=new Set();
  let returnPoint=null, recentBook=null;
  function renderResume() {
    const button=$('#resumeReading');
    const visible=recentBook && state.view==='all' && !state.q && !state.tag && !state.filter && !state.collection && !state.folder && !state.source;
    button.hidden=!visible;
    $('#breadcrumbTitle').hidden=!!visible;
    if(visible) {
      button.textContent='继续阅读 · '+recentBook.title;
      button.title='继续阅读《'+recentBook.title+'》 · PDF 第 '+recentBook.read_page+' 页';
    }
  }
  async function refreshRecent() {
    const data=await api('/api/docs?scope=recent&sort=recent&limit=1');
    recentBook=data.items[0]||null;
    renderResume();
  }
  function rememberRow(button) {
    returnPoint={count:state.docs.length,top:window.scrollY,
      doc:button?.dataset.open, note:button?.dataset.noteId,
      relative:button?.getBoundingClientRect().top,selected:new Set(state.selected)};
  }
  $('#resumeReading').onclick=()=>{
    if(!recentBook)return;
    rememberRow(null);
    openFromLibrary(recentBook.id);
  };
  async function returnToLibrary(isCurrent) {
    const saved=returnPoint;
    returnPoint=null;
    await Promise.all([loadLibrary(false,saved?.count||100),refreshRecent()]);
    if(!saved||!isCurrent())return;
    state.selected=new Set(state.docs.filter(doc=>saved.selected.has(doc.id)).map(doc=>doc.id));
    renderBatch();
    const button=saved.note ? $('#contentList [data-note-id="'+CSS.escape(saved.note)+'"]')
      : saved.doc ? $('#contentList [data-open="'+CSS.escape(saved.doc)+'"]') : null;
    if(button) {
      window.scrollBy(0,button.getBoundingClientRect().top-saved.relative);
      button.focus({preventScroll:true});
    } else {
      window.scrollTo(0,saved.top);
    }
  }
  const statusNames={unread:'未读',reading:'在读',done:'已读'};
  const filterNames={unread:'未读',reading:'在读',done:'已读',scanned:'无文字层',duplicates:'多个副本'};
  const savePreferences=()=>{try{localStorage.setItem(preferencesKey,JSON.stringify({searchIn:state.searchIn,sort:preferredSort}))}catch{}};
  function changeView(view){
    if(view==='recent'){if(state.view!=='recent')preferredSort=state.sort;state.sort='recent'}
    else if(state.view==='recent')state.sort=preferredSort;
    if(state.view==='workspace'&&view!=='workspace')state.tag='';
    state.view=view;$('#sortSelect').value=state.sort;
  }
  $('#searchScope').value=state.searchIn;$('#sortSelect').value=state.sort;
  const collection=()=>state.facets?.collections?.find(x=>String(x.id)===String(state.collection));
  function viewTitle(){
    if(state.view==='workspace')return '摘录与批注';
    if(state.collection==='none')return '未加入文献集';
    if(collection())return collection().name;
    if(state.folder)return basename(state.folder);
    return {all:'全部文献',recent:'最近阅读',favorites:'收藏',unread:'未读文献'}[state.view]||'全部文献';
  }
  function folderNode(node,depth=0){
    const children=node.children||[];
    const button=`<button class="folder-button ${state.folder===node.path?'active':''}" data-folder="${esc(node.path)}" title="${esc(node.path)}"><span class="folder-name">${esc(node.name)}</span><span class="facet-count">${node.count}</span></button>`;
    if(!children.length)return `<div class="folder-leaf" style="--folder-depth:${depth}">${button}</div>`;
    return `<details data-folder-branch="${esc(node.path)}" ${expanded.has(node.path)?'open':''}><summary>${button}</summary><div>${children.map(x=>folderNode(x,depth+1)).join('')}</div></details>`;
  }
  function renderFacets(){
    const f=state.facets;if(!f)return;
    $('#folderTree').innerHTML=(f.roots||[]).map(x=>folderNode(x)).join('')||'<p class="small-hint">点击 ＋ 添加来源文件夹。</p>';
    $('#collectionList').innerHTML=(f.collections||[]).map(x=>`<button class="collection-item ${String(state.collection)===String(x.id)?'active':''}" data-collection="${x.id}"><span class="collection-name">${esc(x.name)}</span><span class="facet-count">${x.count}</span></button>`).join('')+
      `<button class="collection-item ${state.collection==='none'?'active':''}" data-collection="none"><span>未加入文献集</span>${Number.isFinite(f.loose_count)?`<span class="facet-count">${f.loose_count}</span>`:''}</button>`;
    $('#tagFacets').innerHTML=(f.tags||[]).map(x=>`<button class="tag ${state.tag===x.name?'active':''}" data-facet-tag="${esc(x.name)}">${esc(x.name)} <span class="facet-count">${x.count}</span></button>`).join('')||'<p class="small-hint">选中文献后可批量添加标签。</p>';
    $('#manageCollection').hidden=!collection()||state.view==='workspace';
  }
  async function refreshFacets(force=false){
    if(facetPromise){await facetPromise;if(!force)return}
    facetPromise=(async()=>{const first=!state.facets;state.facets=await api('/api/library-facets');if(first)(state.facets.roots||[]).forEach(x=>expanded.add(x.path));renderFacets()})();
    try{await facetPromise}finally{facetPromise=null}
  }
  async function refreshStatus(force=false){
    const s=await api('/api/status');state.status=s;
    $('#navCount').textContent=s.documents;$('#totalDocs').textContent=s.documents;$('#totalNotes').textContent=s.notes;
    const scan=s.scan||{};$('#scanStatus').hidden=!scan.running&&!(scan.errors||[]).length;
    $('#scanStatus').textContent=scan.running?`索引中：${scan.done||0} / ${scan.total||0} · ${basename(scan.current||'')}`:(scan.errors||[]).length?`${scan.errors.length} 个文件未能索引，查看来源设置`:'';
    const signature=JSON.stringify([s.documents,s.notes,s.sources,scan.running]);
    if(force||!state.facets||signature!==facetSignature){await refreshFacets(force);facetSignature=signature}
  }
  function renderFilters(){
    const tokens=[];
    if(state.folder)tokens.push(['folder',state.folder]);
    if(state.collection)tokens.push(['collection',state.collection==='none'?'未加入文献集':collection()?.name||'文献集']);
    if(state.tag)tokens.push(['tag','标签：'+state.tag]);
    if(state.filter)tokens.push(['filter',filterNames[state.filter]||state.filter]);
    if(state.q)tokens.push(['q','搜索：'+state.q]);
    $('#activeFilters').hidden=!tokens.length;
    $('#activeFilters').innerHTML=tokens.map(([key,label])=>`<button class="filter-token" data-clear-filter="${key}" title="移除筛选：${esc(label)}">${esc(label)} ×</button>`).join('')+(tokens.length?'<button class="text-button" data-clear-filter="all">清除筛选</button>':'');
    $$('.nav-item').forEach(x=>x.classList.toggle('active',x.dataset.view===state.view&&!state.folder&&!state.collection));
    $$('[data-filter]').forEach(x=>x.classList.toggle('active',x.dataset.filter===state.filter));
    $('#tagFilter').value=state.tag;$('#globalSearch').value=state.q;
    $('#breadcrumbTitle').textContent=state.folder||viewTitle();
    $('#breadcrumbTitle').title=state.folder||viewTitle();
    renderResume();
    $('#viewTitle').textContent=viewTitle();
    $('#globalSearch').placeholder=state.view==='workspace'?'搜索摘录和批注':{metadata:'搜索题名、作者、文件名或文件夹',fulltext:'搜索文献正文（扫描件须先 OCR）',notes:'搜索摘录和批注',all:'搜索全部内容'}[state.searchIn];
    const workspace=state.view==='workspace';
    $('#tagFacetSection').hidden=workspace;$('#tagFilter').placeholder=workspace?'按批注标签筛选':'按文献标签筛选';
    $('#searchScope').hidden=workspace;$('#sortSelect').hidden=workspace;$('#listHead').hidden=workspace;
    $('#exportWorkspace').hidden=!workspace;$('.chips').hidden=workspace;$('#manageCollection').hidden=workspace||!collection();
  }
  function row(doc){
    const status=docStatus(doc), location=[basename(doc.folder_source||doc.source),doc.folder_path].filter(Boolean).join(' / ');
    const filename=String(doc.filename||'').replace(/\.pdf$/i,'');
    const showFilename=filename&&filename!==doc.title;
    return `<article class="library-row ${state.selected.has(doc.id)?'selected':''}" data-doc-row="${doc.id}">
      <label class="row-select"><input type="checkbox" data-select-doc="${doc.id}" aria-label="选择：${esc(doc.title)}" ${state.selected.has(doc.id)?'checked':''}></label>
      <div class="row-main"><button class="doc-title" data-open="${doc.id}" data-page="${doc.match_page||doc.read_page||1}" title="${esc(doc.title)}">${esc(doc.title||filename)}</button>
      <div class="doc-location" title="${esc(doc.path)}">${location?`<button data-folder="${esc(doc.folder_absolute||'')}" title="筛选此文件夹">${esc(location)}</button>`:''}${showFilename?`<span>${esc(filename)}</span>`:''}</div>
      ${(doc.collections?.length||doc.tags?.length)?`<div class="doc-tags">${(doc.collections||[]).map(x=>`<button class="tag" data-collection="${x.id}">${esc(x.name)}</button>`).join('')}${(doc.tags||[]).map(t=>`<button class="tag" data-tag="${esc(t)}">${esc(t)}</button>`).join('')}</div>`:''}
      ${doc.snippet?`<button class="snippet" data-open="${doc.id}" data-page="${doc.match_page||1}">${doc.match_kind==='note'?'批注 · ':''}PDF ${doc.match_page||1} · ${esc(doc.snippet)}</button>`:''}</div>
      <div class="row-author" title="${esc(doc.author)}">${esc(doc.author||'—')}${doc.year?`<small>${esc(doc.year)}</small>`:''}</div>
      <span class="row-year">${doc.page_count||'—'}</span><div class="row-status"><span>${statusNames[status]||'未读'}</span>${doc.read_page?`<small>${doc.read_page} / ${doc.page_count}</small>`:''}${!doc.has_text?'<small>无文字层</small>':''}${doc.duplicate_count>0?`<small>${doc.duplicate_count+1} 个副本</small>`:''}</div>
      <div class="row-actions"><button class="favorite ${doc.favorite?'saved':''}" data-favorite="${doc.id}" aria-label="${doc.favorite?'取消收藏':'收藏'}：${esc(doc.title)}">${doc.favorite?'★':'☆'}</button><button class="text-button" data-classify="${doc.id}" aria-label="归类：${esc(doc.title)}">归类</button></div></article>`;
  }
  function renderBatch(){
    const n=state.selected.size;$('#batchToolbar').hidden=listLoading||!n||state.view==='workspace';
    $('#selectionCount').textContent=`已选 ${n} 篇`;$('#batchRemoveCollection').hidden=!collection();
    const check=$('#selectVisible'),visible=state.docs.filter(x=>state.selected.has(x.id)).length;
    check.disabled=listLoading;check.checked=state.docs.length>0&&visible===state.docs.length;check.indeterminate=visible>0&&visible<state.docs.length;
    $$('[data-select-doc]').forEach(el=>{el.checked=state.selected.has(Number(el.dataset.selectDoc));el.closest('.library-row').classList.toggle('selected',el.checked)});
  }
  async function loadLibrary(append=false, desiredCount=100){
    // A pending next-page request must not advance the offset a second time.
    if(append&&(listLoading||state.view==='workspace'||state.docs.length>=state.total))return;
    const serial=++listSerial;
    const offset=append?state.docs.length:0;
    if(!append)state.selected.clear();
    listLoading=true;$('#contentList').inert=true;$('#contentList').setAttribute('aria-busy','true');$('#loadMore').disabled=true;
    renderFilters();renderBatch();
    try{
      if(state.view==='workspace'){
        const data=await api('/api/notes?'+new URLSearchParams({q:state.q,tag:state.tag}));if(serial!==listSerial)return;
        state.docs=[];state.offset=0;state.total=0;state.workspaceNotes=data.items;
        $('#contentList').innerHTML=data.items.map(n=>noteCard(n,true)).join('')||'<div class="empty-state">暂无匹配的摘录或批注。</div>';
        $('#resultCount').textContent=`${data.items.length} 条`;$('#loadMore').hidden=true;return;
      }
      const query={q:state.q,scope:state.view,source:state.source,folder:state.folder,collection_id:state.collection,
        tag:state.tag,filter:state.filter,sort:state.sort,search_in:state.searchIn,limit:String(Math.min(desiredCount,1000)),offset:String(offset)};
      const data=await api('/api/docs?'+new URLSearchParams(query));if(serial!==listSerial)return;
      while(!append && data.items.length<Math.min(desiredCount,data.total)) {
        query.offset=String(data.items.length);
        query.limit=String(Math.min(1000,desiredCount-data.items.length));
        const next=await api('/api/docs?'+new URLSearchParams(query));
        if(serial!==listSerial)return;
        if(!next.items.length)break;
        data.items.push(...next.items);
      }
      state.total=data.total;state.offset=offset;state.docs=append?[...state.docs,...data.items]:data.items;
      if(!append)state.selected.clear();
      $('#contentList').innerHTML=state.docs.map(row).join('')||'<div class="empty-state">没有匹配文献。可清除筛选或更改搜索范围。</div>';
      $('#resultCount').textContent=`${data.total} 篇`;$('#loadMore').hidden=state.docs.length>=data.total;
    }catch(error){
      if(serial!==listSerial)return;
      if(!append){
        state.docs=[];state.offset=0;state.total=0;state.selected.clear();
        $('#contentList').innerHTML='<div class="empty-state">文献列表加载失败。<button class="button small" data-retry-library>重试</button></div>';
        $('#resultCount').textContent='加载失败';$('#loadMore').hidden=true;
      }
      throw error;
    }finally{
      if(serial===listSerial){listLoading=false;$('#contentList').inert=false;$('#contentList').setAttribute('aria-busy','false');$('#loadMore').disabled=false;renderBatch()}
    }
  }
  async function changeFolder(path){changeView('all');state.source='';state.folder=path;state.collection='';renderFacets();await loadLibrary()}
  async function changeCollection(id){changeView('all');state.folder='';state.source='';state.collection=String(id);renderFacets();await loadLibrary()}
  async function afterEdit(){await refreshStatus(true);await loadLibrary()}
  function createCollectionModal(){
    modal('新建文献集','<label class="field">名称<input id="collectionName" maxlength="100" placeholder="例如：某门课程、论文题目或研究项目"></label><p class="small-hint">同一文献可加入多个文献集，原文件不移动。</p><div class="form-actions"><button id="saveCollection" class="button primary">创建</button></div>');
    $('#saveCollection').onclick=()=>safe(async()=>{const name=$('#collectionName').value.trim();if(!name)return;const created=await api('/api/collections',{method:'POST',body:JSON.stringify({name})});closeModal();await refreshStatus(true);await changeCollection(created.id)});
  }
  async function assignCollectionModal(ids){
    await refreshFacets();const sets=state.facets.collections||[];
    modal(`将 ${ids.length} 篇文献加入文献集`,`<label class="field">已有文献集<select id="collectionChoice"><option value="">请选择</option>${sets.map(x=>`<option value="${x.id}">${esc(x.name)} (${x.count})</option>`).join('')}</select></label><label class="field">或新建文献集<input id="newCollectionName" maxlength="100" placeholder="输入名称"></label><div class="form-actions"><button id="assignCollection" class="button primary">加入</button></div>`);
    $('#assignCollection').onclick=()=>safe(async()=>{
      const button=$('#assignCollection');button.disabled=true;
      try{let id=$('#collectionChoice').value;const name=$('#newCollectionName').value.trim();
        if(name)id=(await api('/api/collections',{method:'POST',body:JSON.stringify({name})})).id;
        if(!id){toast('请选择或输入文献集名称');return}
        await api(`/api/collections/${id}/documents`,{method:'POST',body:JSON.stringify({doc_ids:ids,action:'add'})});closeModal();await afterEdit();toast('已加入文献集');
      }finally{button.disabled=false}
    });
  }
  function manageCollection(){
    const item=collection();if(!item)return;
    modal('管理文献集',`<label class="field">名称<input id="editCollectionName" maxlength="100" value="${esc(item.name)}"></label><div class="form-actions"><button id="deleteCollection" class="button danger">删除文献集</button><button id="renameCollection" class="button primary">保存名称</button></div><p class="small-hint">删除文献集仅移除这组分类，不删除文献或批注。</p>`);
    $('#renameCollection').onclick=()=>safe(async()=>{await api(`/api/collections/${item.id}`,{method:'PATCH',body:JSON.stringify({name:$('#editCollectionName').value.trim()})});closeModal();await afterEdit()});
    $('#deleteCollection').onclick=()=>{
      modal('删除文献集',`<p>删除「${esc(item.name)}」的分类关联，保留其中全部文献与批注。</p><div class="form-actions"><button id="confirmDeleteCollection" class="button danger">删除此文献集</button></div>`);
      $('#confirmDeleteCollection').onclick=()=>safe(async()=>{await api(`/api/collections/${item.id}`,{method:'DELETE'});state.collection='';closeModal();await afterEdit()});
    };
  }
  function tagsModal(ids){
    modal(`编辑 ${ids.length} 篇文献的标签`,'<label class="field">添加标签（逗号分隔）<input id="addTags" placeholder="例如：需要核对、论文引言"></label><label class="field">移除标签（逗号分隔）<input id="removeTags"></label><div class="form-actions"><button id="saveBatchTags" class="button primary">保存</button></div>');
    $('#saveBatchTags').onclick=()=>safe(async()=>{const split=s=>s.split(/[,，]/).map(x=>x.trim()).filter(Boolean);
      await api('/api/docs/batch',{method:'POST',body:JSON.stringify({doc_ids:ids,add_tags:split($('#addTags').value),remove_tags:split($('#removeTags').value)})});closeModal();await afterEdit();toast('标签已更新')});
  }
  $('#folderTree').addEventListener('toggle',e=>{const d=e.target;if(d.dataset.folderBranch){if(d.open)expanded.add(d.dataset.folderBranch);else expanded.delete(d.dataset.folderBranch)}},true);
  $('#folderTree').onclick=e=>{const b=e.target.closest('[data-folder]');if(b){e.preventDefault();safe(()=>changeFolder(b.dataset.folder))}};
  $('#collectionList').onclick=e=>{const b=e.target.closest('[data-collection]');if(b)safe(()=>changeCollection(b.dataset.collection))};
  $('#tagFacets').onclick=e=>{const b=e.target.closest('[data-facet-tag]');if(b){state.tag=b.dataset.facetTag;renderFacets();safe(loadLibrary)}};
  $('#newCollection').onclick=createCollectionModal;$('#manageCollection').onclick=manageCollection;
  $('#mainNav').onclick=e=>{const b=e.target.closest('[data-view]');if(!b)return;changeView(b.dataset.view);state.folder='';state.source='';state.collection='';state.filter='';state.tag='';renderFacets();safe(loadLibrary)};
  $('#globalSearch').oninput=e=>{state.q=e.target.value.trim();clearTimeout(searchTimer);searchTimer=setTimeout(()=>safe(loadLibrary),250)};
  $('#tagFilter').oninput=e=>{state.tag=e.target.value.trim();clearTimeout(searchTimer);searchTimer=setTimeout(()=>safe(loadLibrary),250)};
  $('#searchScope').onchange=e=>{state.searchIn=e.target.value;savePreferences();safe(loadLibrary)};
  $('#sortSelect').onchange=e=>{state.sort=e.target.value;if(state.view!=='recent')preferredSort=state.sort;savePreferences();safe(loadLibrary)};
  $('#listHead').onclick=e=>{const b=e.target.closest('[data-sort]');if(b){state.sort=b.dataset.sort;if(state.view!=='recent')preferredSort=state.sort;$('#sortSelect').value=state.sort;savePreferences();safe(loadLibrary)}};
  $$('[data-filter]').forEach(b=>b.onclick=()=>{state.filter=b.dataset.filter;safe(loadLibrary)});
  $('#activeFilters').onclick=e=>{const b=e.target.closest('[data-clear-filter]');if(!b)return;const key=b.dataset.clearFilter;
    if(key==='all'){Object.assign(state,{folder:'',source:'',collection:'',tag:'',filter:'',q:''})}else state[key]='';
    renderFacets();safe(loadLibrary);
  };
  $('#loadMore').onclick=()=>safe(()=>loadLibrary(true));
  $('#selectVisible').onchange=e=>{if(listLoading)return;state.selected.clear();if(e.target.checked)state.docs.forEach(x=>state.selected.add(x.id));renderBatch()};
  $('#contentList').onchange=e=>{if(listLoading)return;if(e.target.dataset.selectDoc){const id=Number(e.target.dataset.selectDoc);if(!state.docs.some(x=>x.id===id))return;if(e.target.checked)state.selected.add(id);else state.selected.delete(id);renderBatch()}};
  $('#contentList').onclick=e=>safe(async()=>{
    if(listLoading)return;
    if(e.target.closest('[data-retry-library]')){await loadLibrary();return}
    const open=e.target.closest('[data-open]');
    if(open){
      const doc=state.docs.find(item=>String(item.id)===open.dataset.open);
      const note=state.workspaceNotes?.find(item=>String(item.id)===open.dataset.noteId);
      const hit=!!doc?.match_page && !!state.q;
      rememberRow(open);
      openFromLibrary(open.dataset.open,(note||hit)?Number(open.dataset.page):null,
        {rect:note?.rects,term:hit && doc.match_kind==='fulltext'?state.q:''});
      return;
    }
    const fav=e.target.closest('[data-favorite]');if(fav){const doc=state.docs.find(x=>x.id===Number(fav.dataset.favorite));await api(`/api/docs/${doc.id}`,{method:'PATCH',body:JSON.stringify({favorite:!doc.favorite})});await loadLibrary();return}
    const classify=e.target.closest('[data-classify]');if(classify){await assignCollectionModal([Number(classify.dataset.classify)]);return}
    const folder=e.target.closest('[data-folder]');if(folder?.dataset.folder){await changeFolder(folder.dataset.folder);return}
    const set=e.target.closest('[data-collection]');if(set){await changeCollection(set.dataset.collection);return}
    const tag=e.target.closest('[data-tag]');if(tag){state.tag=tag.dataset.tag;renderFacets();await loadLibrary();return}
    await handleNoteClick(e);
  });
  $('#batchCollection').onclick=()=>safe(()=>assignCollectionModal([...state.selected]));
  $('#batchRemoveCollection').onclick=()=>safe(async()=>{await api(`/api/collections/${state.collection}/documents`,{method:'POST',body:JSON.stringify({doc_ids:[...state.selected],action:'remove'})});await afterEdit();toast('已移出文献集，原文献保留')});
  $('#batchTags').onclick=()=>tagsModal([...state.selected]);
  $('#batchStatus').onchange=e=>safe(async()=>{const status=e.target.value;if(!status)return;await api('/api/docs/batch',{method:'POST',body:JSON.stringify({doc_ids:[...state.selected],status})});e.target.value='';await afterEdit();toast('阅读状态已更新')});
  $('#clearSelection').onclick=()=>{state.selected.clear();renderBatch()};
  $('#rescanBtn').onclick=()=>safe(async()=>{await api('/api/scan',{method:'POST',body:'{}'});toast('已开始检查新增或更新的 PDF');await refreshStatus(true)});
  async function importFiles(files){const body=new FormData();for(const f of files)body.append('files',f);toast('正在导入 PDF…');const result=await api('/api/import',{method:'POST',body});toast(`已导入 ${(result.imported||[]).length} 个文件${result.errors?.length?'，部分文件导入失败':''}`);await afterEdit()}
  $('#importBtn').onclick=()=>$('#fileInput').click();$('#fileInput').onchange=e=>{if(e.target.files.length)safe(()=>importFiles([...e.target.files])).finally(()=>{e.target.value=''})};
  document.addEventListener('dragover',e=>{if([...e.dataTransfer.types].includes('Files'))e.preventDefault()});
  document.addEventListener('drop',e=>{if(!e.dataTransfer.files.length)return;e.preventDefault();const files=[...e.dataTransfer.files].filter(f=>f.name.toLowerCase().endsWith('.pdf'));if(files.length)safe(()=>importFiles(files))});
  $('#manageSources').onclick=()=>{
    modal('来源文件夹',`${(state.status?.sources||[]).map(x=>`<div class="source-path">${esc(x.path)}<br>${x.count||0} 篇${x.available===false?' · 路径不可用':''}</div>`).join('')}<label class="field">添加文件夹的完整路径<input id="newSource" placeholder="例如 D:\\我的文献"></label><p class="small-hint">索引包含子文件夹，每 5 分钟检查新增文件；不会移动原 PDF。</p><div class="form-actions"><button id="addSource" class="button primary">添加并索引</button></div>${state.status?.scan?.errors?.length?`<details><summary>未能索引的文件</summary><pre class="small-hint" style="white-space:pre-wrap">${esc(JSON.stringify(state.status.scan.errors,null,2))}</pre></details>`:''}`);
    $('#addSource').onclick=()=>safe(async()=>{const path=$('#newSource').value.trim();if(!path)return;await api('/api/scan',{method:'POST',body:JSON.stringify({paths:[path]})});closeModal();await refreshStatus(true)});
  };
  $('#scanStatus').onclick=()=>$('#manageSources').click();
  $('#backupBtn').onclick=()=>location.assign('/api/export?format=backup');
  $('#exportWorkspace').onclick=()=>location.assign('/api/export?'+new URLSearchParams({format:'md',q:state.q,tag:state.tag}));
  return {loadLibrary,refreshStatus,returnToLibrary,refreshRecent};
}
