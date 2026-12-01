// The search index returns one row per matching PDF page, including OCR pages.
function literalPattern(terms) {
  const patterns = [...new Set(terms.filter(Boolean))].sort((a, b) => b.length - a.length).map(term =>
    term.trim().split(/\s+/u).filter(Boolean).map(word => word.replace(/[.*+?^$()|[\]\\]/g, '\\$&')).join('\\s+')
  ).filter(Boolean);
  return patterns.length ? new RegExp(patterns.join('|'), 'giu') : null;
}

function appendSnippet(button, text, terms) {
  const snippet = document.createElement('span');
  const pattern = literalPattern(terms);
  let start = 0;
  if (pattern) {
    for (const match of text.matchAll(pattern)) {
      snippet.append(text.slice(start, match.index));
      const mark = document.createElement('mark');
      mark.textContent = match[0];
      snippet.append(mark);
      start = match.index + match[0].length;
    }
  }
  snippet.append(text.slice(start));
  button.append(snippet);
}

// PDF.js can divide a single word across positioned spans. A DOM Range lets
// us paint the actual glyph rectangles without changing the selectable text.
function paintRanges(layer, overlay, page, terms) {
  const pattern = literalPattern(terms);
  const pageBox = page.getBoundingClientRect();
  if (!pattern || !pageBox.width || !pageBox.height) return null;
  const runs = [];
  const walker = document.createTreeWalker(layer, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
  let text = '';
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (node.nodeType === Node.TEXT_NODE && node.length) {
      runs.push({node, start: text.length, end: text.length + node.length});
      text += node.data;
    } else if (node.nodeName === 'BR') {
      text += '\n';
    }
  }
  let cursor = 0;
  let firstTop = null;
  const marks = document.createDocumentFragment();
  for (const match of text.matchAll(pattern)) {
    while (cursor < runs.length && runs[cursor].end <= match.index) cursor++;
    let tail = cursor;
    const end = match.index + match[0].length;
    while (tail < runs.length && runs[tail].end < end) tail++;
    if (!runs[tail]) break;
    if (runs[cursor].start > match.index || runs[tail].start > end) continue;
    const range = document.createRange();
    range.setStart(runs[cursor].node, match.index - runs[cursor].start);
    range.setEnd(runs[tail].node, end - runs[tail].start);
    for (const rect of range.getClientRects()) {
      if (rect.width < 1 || rect.height < 1) continue;
      const mark = document.createElement('div');
      mark.className = 'highlight search-hit';
      mark.setAttribute('aria-hidden', 'true');
      mark.style.left = ((rect.left - pageBox.left) / pageBox.width * 100) + '%';
      mark.style.top = ((rect.top - pageBox.top) / pageBox.height * 100) + '%';
      mark.style.width = (rect.width / pageBox.width * 100) + '%';
      mark.style.height = (rect.height / pageBox.height * 100) + '%';
      marks.append(mark);
      if (firstTop === null) firstTop = rect.top;
    }
    // The result list counts pages; cap overlays on single-letter searches.
    if (marks.childElementCount >= 300) break;
  }
  overlay.append(marks);
  return firstTop;
}

export function createReadingFind({state, api, goToHit, openPanel}) {
  const byId = id => document.getElementById(id);
  const input = byId('docSearch');
  const list = byId('docSearchResults');
  const status = byId('findResultStatus');
  const previous = byId('findPrev');
  const next = byId('findNext');
  const overlay = byId('highlightLayer');
  const reader = byId('readerView');
  input.maxLength = 500; // search_doc accepts up to 500 characters.
  let epoch = 0, timer, request, activeDocument, query = '';
  let hits = [], terms = [], selected = -1, firstJump = true;
  let jump = null, external = null, loaded = false;

  function clearMarks() {
    overlay.querySelectorAll('.search-hit').forEach(el => el.remove());
  }

  function reset(clearInput = true) {
    ++epoch;
    clearTimeout(timer);
    request = null;
    query = '';
    if (clearInput) input.value = '';
    hits = []; terms = []; selected = -1; firstJump = true;
    jump = external = null; loaded = false; activeDocument = null;
    list.replaceChildren();
    status.textContent = '';
    previous.disabled = next.disabled = true;
    clearMarks();
  }

  function setSelection(index) {
    selected = index;
    for (const button of list.children) {
      const active = Number(button.dataset.findIndex) === selected;
      button.classList.toggle('active', active);
      if (active) button.setAttribute('aria-current', 'location');
      else button.removeAttribute('aria-current');
    }
    const count = hits.length >= 500 ? '显示前 500 个匹配页' : '共 ' + hits.length + ' 个匹配页';
    status.textContent = index < 0 ? count : '第 ' + (index + 1) + ' 个匹配页 · ' + count;
  }

  function ensureResults() {
    clearTimeout(timer);
    if (!query || !activeDocument || activeDocument !== state.doc?.id) return Promise.resolve();
    if (request) return request;
    if (loaded) return Promise.resolve();
    const issued = epoch;
    request = (async () => {
      try {
        const data = await api('/api/docs/' + encodeURIComponent(activeDocument) + '/search?' + new URLSearchParams({q: query}));
        if (issued !== epoch || activeDocument !== state.doc?.id) return;
        terms = [query, ...(Array.isArray(data.variants) ? data.variants.filter(t => typeof t === 'string') : [])];
        hits = (data.hits || []).filter(row => Number.isInteger(row.page) && row.page > 0);
        const items = document.createDocumentFragment();
        hits.forEach((row, index) => {
          const button = document.createElement('button');
          button.type = 'button';
          button.className = 'find-result';
          button.dataset.findIndex = String(index);
          button.dataset.findPage = String(row.page);
          const label = document.createElement('b');
          label.textContent = 'PDF 第 ' + row.page + ' 页';
          button.append(label);
          appendSnippet(button, row.snippet || '', terms);
          items.append(button);
        });
        list.replaceChildren(items);
        loaded = true;
        previous.disabled = next.disabled = !hits.length;
        if (hits.length) setSelection(-1);
        else status.textContent = '没有找到匹配页。扫描页需先识别文字。';
        paintPage();
      } catch (error) {
        if (issued === epoch && activeDocument === state.doc?.id) status.textContent = '检索失败：' + error.message;
      } finally {
        if (issued === epoch) request = null;
      }
    })();
    return request;
  }

  function changeQuery() {
    reset(false);
    query = input.value.trim();
    activeDocument = state.doc?.id;
    if (activeDocument && query) {
      terms = [query];
      status.textContent = '正在查找…';
      timer = setTimeout(ensureResults, 180);
    }
  }

  function paintPage() {
    clearMarks();
    if (reader.hidden || !state.doc) return;
    const here = entry => entry && entry.doc === state.doc.id && entry.page === state.page;
    if (jump && !here(jump)) jump = null;
    const matches = here(external) ? [external.term] : activeDocument === state.doc.id ? terms : [];
    if (!matches.length) return;
    const top = paintRanges(byId('textLayer'), overlay, byId('pdfPage'), matches);
    if (here(jump)) {
      jump = null;
      if (top !== null) {
        const viewport = byId('pageViewport');
        viewport.scrollTop += top - viewport.getBoundingClientRect().top - 70;
      }
    }
  }

  function preview(term, scroll = false) {
    if (!state.doc || !term?.trim()) return;
    external = {doc: state.doc.id, page: state.page, term: term.trim().slice(0, 500)};
    if (scroll) jump = external;
    if (!state.loadingDoc && byId('pageLoading').hidden) paintPage();
  }

  function open() {
    if (reader.hidden || !state.doc || state.loadingDoc) return;
    openPanel();
    input.focus();
    input.select();
  }

  async function navigate(index) {
    if (activeDocument !== state.doc?.id || !hits[index]) return;
    const page = hits[index].page;
    const issued = epoch;
    const samePage = page === state.page;
    const target = {doc: activeDocument, page};
    jump = target;
    external = null;
    setSelection(index);
    const first = firstJump;
    firstJump = false;
    try {
      await goToHit(page, first);
      if (issued === epoch && samePage && jump === target && byId('pageLoading').hidden) paintPage();
    } catch (error) {
      if (issued === epoch && jump === target) {
        jump = null;
        if (first) firstJump = true;
        status.textContent = '无法打开匹配页：' + error.message;
      }
    }
  }

  async function step(delta = 1) {
    if (!query) { open(); return; }
    const issued = epoch;
    await ensureResults();
    if (issued !== epoch || !hits.length || activeDocument !== state.doc?.id) return;
    let index;
    if (selected >= 0 && hits[selected].page === state.page) {
      index = (selected + (delta < 0 ? -1 : 1) + hits.length) % hits.length;
    } else if (delta < 0) {
      index = hits.findLastIndex(hit => hit.page <= state.page);
      if (index < 0) index = hits.length - 1;
    } else {
      index = hits.findIndex(hit => hit.page >= state.page);
      if (index < 0) index = 0;
    }
    await navigate(index);
  }

  input.addEventListener('input', changeQuery);
  previous.addEventListener('click', () => step(-1));
  next.addEventListener('click', () => step(1));
  list.addEventListener('click', event => {
    const button = event.target.closest('[data-find-index]');
    if (button) navigate(Number(button.dataset.findIndex));
  });
  document.addEventListener('keydown', event => {
    if (event.defaultPrevented || event.isComposing || reader.hidden || !state.doc || state.loadingDoc ||
        event.altKey || document.querySelector('dialog[open], [aria-modal="true"]:not([hidden])')) return;
    const target = event.target;
    const inSearch = target === input;
    if (!inSearch && (target.isContentEditable || target.closest?.('input, textarea, select, [role="textbox"]'))) return;
    const mod = event.ctrlKey || event.metaKey;
    if (mod && !event.shiftKey && event.key.toLowerCase() === 'f') {
      event.preventDefault();
      open();
    } else if (!mod && (event.key === 'F3' || (inSearch && event.key === 'Enter'))) {
      event.preventDefault();
      step(event.shiftKey ? -1 : 1);
    }
  });
  reset();
  return {open, step, reset, paintPage, preview};
}
