// Positions refer to a point on the PDF page, independent of its current pixel size.
const FOCUS_X = 0.5;
const FOCUS_Y = 0.25;
const HISTORY_LIMIT = 100;
const clamp = (n, low, high) => Math.max(low, Math.min(high, n));

function bookKey(doc) {
  const fingerprint = doc.sha256 || doc.content_hash || [doc.size, doc.mtime, doc.page_count];
  return 'yuereader.reading-position.v1.' + JSON.stringify([doc.id, fingerprint]);
}

function validPage(value, count) {
  const page = Number(value);
  if (!Number.isSafeInteger(page) || page < 1) return null;
  return Math.min(page, count);
}

function topOfPage(page, zoom) {
  return {page, zoom, x: 0, y: 0, top: true, left: true};
}

function samePlace(a, b) {
  return a && b && a.page === b.page && a.zoom === b.zoom && a.top === b.top && a.left === b.left
    && (a.left || Math.abs(a.x - b.x) < 0.001) && (a.top || Math.abs(a.y - b.y) < 0.001);
}

function noteRect(value) {
  const rect = Array.isArray(value?.[0]) ? value[0] : value;
  return Array.isArray(rect) && rect.length === 4 && rect.every(Number.isFinite)
    && rect[2] > 0 && rect[3] > 0 ? rect : null;
}

export function createReadingPosition({host, pageElement, zoomSelect, getDefaultZoom = () => 'fit', onHistoryChange = () => {}}) {
  let key = '', count = 0, last = null, pending = null, rendering = null;
  let layoutWidth = 0, layoutHeight = 0, persistTimer = null;
  const past = [], future = [];
  const win = host.ownerDocument.defaultView;
  const changed = () => onHistoryChange({canBack: past.length > 0, canForward: future.length > 0});
  const zoomAllowed = value => typeof value === 'string'
    && Array.from(zoomSelect.options).some(option => option.value === value);

  function readSaved() {
    try {
      const value = JSON.parse(win.localStorage.getItem(key));
      if (value && validPage(value.page, count) === value.page && zoomAllowed(value.zoom)
          && Number.isFinite(value.x) && Number.isFinite(value.y)) {
        return {page:value.page, zoom:value.zoom, x:clamp(value.x,0,1), y:clamp(value.y,0,1),
          top:value.top === true, left:value.left === true};
      }
    } catch { /* An unavailable browser store doesn't affect reading. */ }
    return null;
  }

  function geometry() {
    if (!host.clientWidth || !host.clientHeight) return null;
    const view = host.getBoundingClientRect(), pdf = pageElement.getBoundingClientRect();
    if (!pdf.width || !pdf.height) return null;
    return {pdf, x:view.left + host.clientLeft + FOCUS_X * host.clientWidth,
      y:view.top + host.clientTop + FOCUS_Y * host.clientHeight};
  }

  function collect() {
    if (!key || !last || pending || rendering) return last;
    const g = geometry();
    if (!g) return last;
    const {pdf} = g;
    last = {page:last.page, zoom:last.zoom, x:clamp((g.x - pdf.left) / pdf.width,0,1),
      y:clamp((g.y - pdf.top) / pdf.height,0,1), top:host.scrollTop <= 1,
      left:host.scrollLeft <= 1 && host.scrollWidth > host.clientWidth + 1};
    layoutWidth = host.clientWidth;
    layoutHeight = host.clientHeight;
    return last;
  }

  function persist() {
    if (persistTimer !== null) win.clearTimeout(persistTimer);
    persistTimer = null;
    if (key && last) {
      try { win.localStorage.setItem(key, JSON.stringify(last)); } catch { /* Storage may be disabled. */ }
    }
  }

  function flush() {
    collect();
    persist();
  }

  function scheduleSave() {
    if (!key || !last || pending || rendering || !geometry()) return;
    collect();
    if (persistTimer === null) persistTimer = win.setTimeout(persist, 160);
  }

  function place(position) {
    const g = geometry();
    if (!g) return;
    const left = position.left ? 0 : host.scrollLeft + g.pdf.left + position.x * g.pdf.width - g.x;
    const top = position.top ? 0 : host.scrollTop + g.pdf.top + position.y * g.pdf.height - g.y;
    // Do not depend on the browser firing a scroll event before a window close.
    host.scrollLeft = clamp(left, 0, Math.max(0, host.scrollWidth - host.clientWidth));
    host.scrollTop = clamp(top, 0, Math.max(0, host.scrollHeight - host.clientHeight));
    last = {...position};
    collect();
    persist();
  }

  function push(stack, position) {
    if (!position || samePlace(stack[stack.length - 1], position)) return;
    stack.push({...position});
    if (stack.length > HISTORY_LIMIT) stack.shift();
  }

  function queue(position, rect = null) {
    const painted = last && last.page === position.page && last.zoom === position.zoom;
    // A same-hash link won't trigger hashchange. Apply its target on the current page.
    if (painted && !rendering && geometry()) {
      pending = null;
      place(position);
    } else {
      pending = {position:{...position}, rect};
      if (zoomAllowed(position.zoom)) zoomSelect.value = position.zoom;
    }
    return position.page;
  }

  function leave() {
    flush();
    key = '';
    count = 0;
    last = pending = rendering = null;
    past.length = future.length = 0;
    changed();
  }

  function enter(doc, requestedPage = null, {resume = true} = {}) {
    leave();
    key = bookKey(doc);
    count = Math.max(1, Number(doc.page_count) || 1);
    const saved = readSaved();
    const explicit = validPage(requestedPage, count);
    const page = explicit || (resume && saved?.page) || validPage(doc.read_page,count) || 1;
    const preference = getDefaultZoom();
    const zoom = saved?.zoom || (zoomAllowed(preference) ? preference : 'fit');
    if (zoomAllowed(zoom)) zoomSelect.value = zoom;
    const position = saved && resume && saved.page === page ? saved : topOfPage(page, zoomSelect.value);
    pending = {position, rect:null};
    return page;
  }

  function turn(value, {jump = false, rect = null} = {}) {
    const page = validPage(value, count);
    if (!key || !page) return null;
    const origin = collect();
    const target = topOfPage(page, zoomSelect.value);
    const note = noteRect(rect);
    if (note) {
      target.x = clamp(note[0] + note[2]/2,0,1);
      target.y = clamp(note[1] + note[3]/2,0,1);
      target.top = target.left = false;
    }
    if (jump && origin && !samePlace(origin,target)) {
      push(past,origin);
      future.length = 0;
      changed();
    }
    // An old asynchronous render may still finish before its replacement starts.
    if (rendering) rendering.valid = false;
    return queue(target,note);
  }

  function move(from, to) {
    if (!from.length) return null;
    const target = from.pop();
    const origin = collect();
    if (!samePlace(origin,target)) push(to,origin);
    if (rendering) rendering.valid = false;
    const page = queue(target);
    changed();
    return page;
  }

  function checkpoint() {
    const origin=collect();
    if(!origin)return;
    push(past,origin);
    future.length=0;
    changed();
  }

  function beginRender(value, {keep = false} = {}) {
    const page = validPage(value,count);
    if (!key || !page) return null;
    let position = topOfPage(page,zoomSelect.value), rect = null;
    if (pending && pending.position.page === page) {
      position = pending.position;
      rect = pending.rect;
    } else if (rendering?.valid && rendering.position.page === page) {
      position = {...rendering.position, zoom:zoomSelect.value};
      rect = rendering.rect;
    } else if (keep && last?.page === page) {
      // A width/height change may have reflowed the host before its resize callback.
      const prior = layoutWidth === host.clientWidth && layoutHeight === host.clientHeight ? collect() : last;
      position = {...prior, zoom:zoomSelect.value};
    } else if (last?.page === page) {
      position = {...(collect() || last), zoom:zoomSelect.value};
    }
    pending = null;
    if (zoomAllowed(position.zoom)) zoomSelect.value = position.zoom;
    if (rendering) rendering.valid = false;
    rendering = {key,position,rect,valid:true};
    return rendering;
  }

  function finishRender(ticket) {
    if (!ticket?.valid || ticket !== rendering || ticket.key !== key || !geometry()) return false;
    const {position} = ticket;
    rendering = null;
    place(position);
    return true;
  }

  function cancelRender(ticket) {
    if (!ticket || ticket !== rendering) return;
    // The canvas may already have the wrong size or show an incomplete page. Retain last.
    ticket.valid = false;
  }

  host.addEventListener('scroll',scheduleSave,{passive:true});
  win.addEventListener('pagehide',flush);
  host.ownerDocument.addEventListener('visibilitychange',() => {
    if (host.ownerDocument.visibilityState === 'hidden') flush();
  });
  return {enter, leave, turn, beginRender, finishRender, cancelRender, flush, checkpoint,
    capture:() => { const p = collect(); return p ? {...p} : null; },
    back:() => move(past,future), forward:() => move(future,past)};
}
