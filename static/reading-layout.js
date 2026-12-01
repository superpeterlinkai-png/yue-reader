const prefKey = 'yue-reader-reading-layout-v1';
const byId = id => document.getElementById(id);

export function createReadingLayout({onGeometryChange=()=>{}, onFind, onBack=()=>{}, onForward=()=>{}}={}) {
  const reader=byId('readerView'), more=byId('readingMorePanel'), moreButton=byId('readerMore');
  const leftButton=byId('toggleLeft'), rightButton=byId('toggleRight'), focusButton=byId('readerFocus');
  const darkButton=byId('readerTheme'), shade=byId('readingShade'), viewport=byId('pageViewport');
  const zoom=byId('zoomSelect'), narrow=window.matchMedia('(max-width: 900px)');
  let pref={};
  try { const saved=JSON.parse(localStorage.getItem(prefKey)); if (saved && typeof saved==='object') pref=saved; } catch {}
  let left=pref.left!==false, right=pref.right===true, warm=pref.warm===true;
  let focus=false, overlay=null, shape='', pendingGeometry=0;
  if (Array.from(zoom.options).some(o=>o.value===pref.zoom)) zoom.value=pref.zoom;
  function save() {
    try { localStorage.setItem(prefKey,JSON.stringify({...pref,left,right,warm})); } catch {}
  }
  zoom.addEventListener('change',()=>{ pref.zoom=zoom.value; save(); });
  function sync() {
    const showLeft=!focus&&(narrow.matches?overlay==='left':left);
    const showRight=!focus&&(narrow.matches?overlay==='right':right);
    reader.classList.toggle('hide-left',!showLeft); reader.classList.toggle('hide-right',!showRight);
    reader.classList.toggle('rd-focus',focus); reader.classList.toggle('sepia',warm);
    leftButton.setAttribute('aria-expanded',String(showLeft)); rightButton.setAttribute('aria-expanded',String(showRight));
    focusButton.setAttribute('aria-pressed',String(focus)); darkButton.setAttribute('aria-pressed',String(warm));
    focusButton.textContent=focus?'退出专注':'专注'; focusButton.title=focus?'退出专注（Esc 或 F8）':'专注阅读（F8）';
    shade.hidden=!narrow.matches || !overlay || focus;
    const nextShape=[narrow.matches,narrow.matches?false:showLeft,narrow.matches?false:showRight,focus].join('/');
    if (shape && shape!==nextShape && !reader.hidden) {
      cancelAnimationFrame(pendingGeometry);
      pendingGeometry=requestAnimationFrame(()=>{ if(!reader.hidden) onGeometryChange(); });
    }
    shape=nextShape;
  }
  function closeMore(restore=false) {
    if (more.hidden) return false;
    more.hidden=true; moreButton.setAttribute('aria-expanded','false');
    if(restore)moreButton.focus(); return true;
  }
  function closeOverlay(restore=false) {
    if(!overlay)return false;
    const button=overlay==='left'?leftButton:rightButton;
    overlay=null; sync();
    if(restore)button.focus(); return true;
  }
  function closeTransient() { return closeMore(true) || closeOverlay(true); }
  function resetTransient() {
    closeMore(); overlay=null; focus=false; sync();
  }
  function togglePanel(which) {
    closeMore(); focus=false;
    if(narrow.matches) overlay=overlay===which?null:which;
    else if(which==='left')left=!left;else right=!right;
    save(); sync();
  }
  function toggleFocus() {
    closeMore(); overlay=null; focus=!focus; sync(); viewport.focus({preventScroll:true});
    return focus;
  }
  function exitFocus() {
    if(!focus)return false;
    focus=false;sync();viewport.focus({preventScroll:true});return true;
  }
  function showFind() {
    closeMore(); focus=false;
    if(narrow.matches)overlay='left'; else { left=true;save(); }
    sync(); byId('readingLeft').querySelector('[data-tab="find"]').click();
    byId('docSearch').focus({preventScroll:true});
  }
  function setHistoryState(canBack,canForward) {
    byId('viewBack').disabled=!canBack;byId('viewForward').disabled=!canForward;
  }
  leftButton.addEventListener('click',()=>{
    const outline=byId('readingLeft').querySelector('[data-tab="outline"]');
    if(leftButton.getAttribute('aria-expanded')==='true'&&!outline.classList.contains('active')) {outline.click(); return;}
    const opening=leftButton.getAttribute('aria-expanded')!=='true';
    togglePanel('left');if(opening)outline.click();
  });
  rightButton.addEventListener('click',()=>togglePanel('right'));
  focusButton.addEventListener('click',toggleFocus);
  byId('readerFind').addEventListener('click',()=>{ if(onFind)onFind();else showFind(); });
  byId('viewBack').addEventListener('click',onBack);byId('viewForward').addEventListener('click',onForward);
  darkButton.addEventListener('click',()=>{warm=!warm;save();sync();});
  moreButton.addEventListener('click',()=>{
    if(closeMore())return;
    more.hidden=false;moreButton.setAttribute('aria-expanded','true');
  });
  moreButton.addEventListener('keydown',event=>{
    if(event.key!=='ArrowDown')return;
    event.preventDefault();event.stopPropagation();
    if(more.hidden)moreButton.click();more.querySelector('button').focus();
  });
  more.addEventListener('click',event=>{if(event.target.closest('button'))closeMore();});
  more.addEventListener('change',()=>closeMore());
  more.addEventListener('keydown',event=>{
    if(event.key==='Escape'){event.preventDefault();event.stopPropagation();closeMore(true);return;}
    if(event.target.tagName==='SELECT')return;
    if(!['ArrowDown','ArrowUp','Home','End'].includes(event.key))return;
    event.preventDefault();event.stopPropagation();
    const actions=Array.from(more.querySelectorAll('button,select')),i=actions.indexOf(document.activeElement);
    const index=event.key==='Home'?0:event.key==='End'?actions.length-1:(i+(event.key==='ArrowDown'?1:-1)+actions.length)%actions.length;
    actions[index].focus();
  });
  document.addEventListener('pointerdown',event=>{ if(!more.hidden&&!more.parentElement.contains(event.target))closeMore(); });
  more.parentElement.addEventListener('focusout',event=>{
    if(!more.hidden && event.relatedTarget && !more.parentElement.contains(event.relatedTarget))closeMore();
  });
  shade.addEventListener('click',()=>closeOverlay(true));
  reader.addEventListener('click',event=>{
    if(overlay && event.target.closest('#outlineList [data-toc-page],#docSearchResults button,#readerNotes [data-open]')) {
      closeOverlay();viewport.focus({preventScroll:true});
    }
  });
  narrow.addEventListener('change',()=>{overlay=null;sync();});
  const title=byId('readerTitle');title.addEventListener('mouseenter',()=>{title.title=title.textContent;});
  sync();
  const getDefaultZoom=()=>pref.zoom || 'fit';
  return {showFind,toggleFocus,exitFocus,resetTransient,closeTransient,setHistoryState,getDefaultZoom};
}
