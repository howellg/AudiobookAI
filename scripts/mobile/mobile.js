const $ = (s) => document.querySelector(s),
  dlg = $('dialog');
const paths = {
  Dashboard: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  Library: 'M4 4v16M9 4v16M14 4l5 16M4 8h5',
  Activity: 'M2 12h5l3-9 4 18 3-9h5',
  down: 'M6 9l6 6 6-6',
  plus: 'M12 4v16M4 12h16',
  close: 'M6 6l12 12M6 18L18 6',
  mic: 'M9 5a3 3 0 016 0v7a3 3 0 01-6 0zM5 10v2a7 7 0 0014 0v-2M12 19v3',
  book: 'M12 6Q7 3 2 5v15q5-2 10 1 5-3 10-1V5q-5-2-10 1v15',
  pause: 'M7 5h3v14H7zM15 5h3v14h-3z',
  play: 'M6 4l13 8-13 8z',
  stop: 'M5 5h14v14H5z',
  more: 'M4 12h.2M12 12h.2M20 12h.2',
  pc: 'M4 4h16v13H4zM2 20h20',
  clock: 'M12 3a9 9 0 100 18 9 9 0 100-18M12 7v5l3 2',
  drive: 'M3 13l3-9h12l3 9v6H3zM3 13h18M17 16h.1',
  list: 'M8 6h13M8 12h13M8 18h13M3 6h.2M3 12h.2M3 18h.2',
};
function icon(k) {
  return `<i aria-hidden="true"><svg viewBox="0 0 24 24" stroke="currentColor" stroke-width="${k == 'more' ? 3.5 : 1.8}" fill="${['pause', 'play', 'stop'].includes(k) ? 'currentColor' : 'none'}" stroke-linejoin="round" stroke-linecap="round"><path d="${paths[k]}"/></svg></i>`;
}
document.querySelectorAll('[data-i]').forEach((e) => (e.outerHTML = icon(e.dataset.i)));
function rng(seed) {
  return () => (seed = (seed * 16807) % 2147483647) / 2147483647;
}
let seq = 0;
function cover(idx) {
  const [title, author, n, a, b, c] = books[idx % 5],
    random = rng(40 + idx * 9),
    id = 'c' + seq++;
  let art = `<defs><linearGradient id="${id}" x2="0" y2="1"><stop stop-color="${c}"/><stop offset=".54" stop-color="${a}"/><stop offset="1" stop-color="${b}"/></linearGradient></defs><path fill="url(#${id})" d="M0 0h240v360H0z"/>`;
  for (let i = 0; i < 85; i++)
    art += `<circle cx="${random() * 240}" cy="${random() * 190}" r="${random() * 1.1}" fill="white" opacity=".65"/>`;
  art += `<circle cx="${idx % 2 ? 75 : 155}" cy="164" r="${idx == 2 ? 54 : 34}" fill="#fff2cb"/>`;
  for (let l = 0; l < 5; l++) {
    let d = 'M0 360',
      trees = '';
    for (let x = 0; x <= 240; x += 3) {
      let y =
        182 +
        l * 27 +
        Math.cos(x / 36 + l * 2 + idx) * 24 +
        Math.sin(x / 13 + l) * 6 +
        random() * 7;
      d += 'L' + x + ' ' + y;
      if (l > 1 && random() > 0.3) {
        let h = random() * (l == 4 ? 86 : 30) + 6;
        trees += `<path transform="translate(${x} ${y + 6}) scale(${h / 100})" d="M0-100L-9-65 -4-67 -14-44 -7-46 -18-20 -10-22 -22 0H22L10-22 18-20 7-46 4-67 9-65Z"/>`;
      }
    }
    art += `<g opacity="${0.48 + l * 0.13}" fill="${l < 2 ? b : c}"><path d="${d}L240 360Z"/>${trees}</g>`;
  }
  const words = (idx >= 5 ? 'Studio EPUB' : title).split(' '),
    last = words.pop();
  return `<span class="cover" aria-hidden="true"><svg viewBox="0 0 240 360">${art}<g fill="#fff6da" font-family="Georgia,serif" text-anchor="middle"><text x="120" y="55" font-size="24" letter-spacing="1">${words.join(' ').toUpperCase()}</text><text x="120" y="94" font-size="${last.length > 6 ? 32 : 40}" letter-spacing="1">${last.toUpperCase()}</text><path d="M77 113h86" stroke="#fff6da"/><text x="120" y="336" font-size="13" letter-spacing="3">${idx >= 5 ? 'PERSONAL LIBRARY' : author.toUpperCase()}</text></g><path d="M4 0v360" stroke="#0003" stroke-width="7"/></svg></span>`;
}
const random = rng(111);
let bars = '';
for (let x = 0; x < 840; x += 5) {
  let h = 4 + (12 + 36 * Math.abs(Math.sin(x * 0.032))) * (random() * 0.85 + 0.25);
  bars += `<rect x="${x}" y="${30 - h / 2}" width="3" height="${h}" rx="1.5"/>`;
}

const books = [
  ['Studio EPUB', 'Library', 0, '#92d7c9', '#216467', '#061e28'],
  ['Studio EPUB', 'Library', 0, '#f7c478', '#a64e24', '#311a21'],
  ['Studio EPUB', 'Library', 0, '#9ba9ff', '#464093', '#16153c'],
  ['Studio EPUB', 'Library', 0, '#e6c8aa', '#64758c', '#1b2533'],
  ['Studio EPUB', 'Library', 0, '#cfdf89', '#456834', '#102d27'],
];
const esc = (x) =>
  String(x ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
const art = new Map();
function jacket(id) {
  if (!art.has(id)) {
    const b = data.books.find((x) => x.id === id);
    const name = (b?.title || 'Studio EPUB').slice(0, 20);
    const words = name.split(' ');
    const top = words.length > 1 ? words.shift() : '';
    let svg = cover(id % 5)
      .split('aria-hidden="true">')[1]
      .split('</span>')[0];
    svg = svg
      .replace('<svg ', '<svg xmlns="http://www.w3.org/2000/svg" ')
      .replace('STUDIO', () => esc(top.slice(0, 11).toUpperCase()))
      .replace('EPUB', () => esc(words.join(' ').slice(0, 10).toUpperCase()))
      .replace('LIBRARY', () => esc((b?.author || '').slice(0, 16).toUpperCase()))
      .replace('font-size="40"', 'font-size="26"');
    art.set(
      id,
      'data:image/svg+xml;charset=utf-8,' +
        encodeURIComponent(svg.toWellFormed ? svg.toWellFormed() : svg),
    );
  }
  return `<img class="cover" alt="" src="${art.get(id)}">`;
}
let handlers = [];
function btn(label, fn, cls = '', sym = '', disabled = false) {
  return `<button type="button" class="${cls}" data-click="${handlers.push(fn) - 1}" ${disabled ? 'disabled' : ''}>${sym ? icon(sym) : ''}${label}</button>`;
}
function put(el, html) {
  el.innerHTML = html;
  for (const b of el.querySelectorAll('[data-click]')) b.onclick = handlers[b.dataset.click];
  handlers = [];
}
function modal(title, html) {
  put(
    $('#modal'),
    `<div class="between"><h2>${esc(title)}</h2>${btn('Close', () => dlg.close(), 'plain', 'close')}</div>${html}`,
  );
  if (!dlg.open) dlg.showModal();
  dlg.scrollTop = 0;
}
let timer;
function toast(msg) {
  const el = $('#toast');
  (dlg.open ? dlg : document.body).append(el);
  el.textContent = msg;
  clearTimeout(timer);
  timer = setTimeout(() => (el.textContent = ''), 5000);
}
dlg.onclose = () => {
  if (dlg.contains($('#toast'))) document.body.append($('#toast'));
};
const storageKey = 'audiobookai_key';
let key = sessionStorage.getItem(storageKey) || localStorage.getItem(storageKey) || '';
let data = null,
  online = false,
  busy = false,
  reading = false,
  epoch = 0,
  page = 'Dashboard',
  past = false;
function logout() {
  epoch++;
  key = '';
  data = null;
  online = false;
  art.clear();
  dlg.close();
  for (const store of [sessionStorage, localStorage]) store.removeItem(storageKey);
  $('main').hidden = $('#session').hidden = true;
  $('#login').hidden = false;
  $('#view').replaceChildren();
  $('nav').replaceChildren();
  $('#modal').replaceChildren();
  $('#key').value = '';
  $('#error').textContent = '';
}
async function api(url, body, headers = {}) {
  const version = epoch;
  const r = await fetch(url, {
    method: body ? 'POST' : 'GET',
    body,
    cache: 'no-store',
    headers: { Authorization: 'Bearer ' + key, ...headers },
    signal: AbortSignal.timeout(body ? 90000 : 15000),
  });
  if (version !== epoch) throw Error('Request superseded.');
  if (r.status === 401) {
    logout();
    throw Error('Check the Studio access key.');
  }
  const out = await r.json();
  if (!r.ok) throw Error(out.error || 'Request failed.');
  return out;
}
const post = (command, extra = {}) =>
  api('/api/action', JSON.stringify({ command, ...extra }), {
    'Content-Type': 'application/json',
  }).then((x) => x.result);
async function refresh(force = false) {
  if (!key || busy || (reading && !force)) return;
  reading = true;
  const version = epoch;
  try {
    const next = await api('/api/status');
    if (version !== epoch) return;
    const redraw = !online || JSON.stringify(next) !== JSON.stringify(data);
    if (data && JSON.stringify(next.books) !== JSON.stringify(data.books)) art.clear();
    data = next;
    online = true;
    $('#login').hidden = true;
    $('main').hidden = $('#session').hidden = false;
    if (redraw || force) render();
  } catch (e) {
    if (version !== epoch && key) return;
    online = false;
    if (data) render();
    else
      $('#error').textContent = key ? 'Studio unreachable. Check Tailscale and retry.' : e.message;
  } finally {
    reading = false;
  }
}
async function run(task, then) {
  if (busy) return;
  if (!online) return toast('Reconnect to Studio first.');
  busy = true;
  epoch++;
  const version = epoch;
  document.body.setAttribute('aria-busy', 'true');
  try {
    const result = await task();
    if (version !== epoch) return;
    busy = false;
    await refresh(true);
    if (version !== epoch) return;
    if (then) then(result);
    else {
      dlg.close();
      toast(result.message || 'Done');
    }
  } catch (e) {
    if (!key) $('#error').textContent = e.message;
    else if (e.name === 'TimeoutError' || e instanceof TypeError) {
      online = false;
      dlg.close();
      render();
      toast('Connection lost. Check status before repeating a command.');
    } else toast(e.message);
  } finally {
    busy = false;
    document.body.removeAttribute('aria-busy');
  }
}
const act = (cmd, args) => run(() => post(cmd, args));
function ask(title, msg, fn) {
  modal(title, `<p>${esc(msg)}</p>${btn('Confirm', fn, 'wide danger')}`);
}
$('#login').onsubmit = async (e) => {
  e.preventDefault();
  key = $('#key').value.trim();
  epoch++;
  if (!key) return;
  $('#error').textContent = 'Connecting…';
  await refresh(true);
  if (online) {
    sessionStorage.setItem(storageKey, key);
    if ($('#remember').checked) localStorage.setItem(storageKey, key);
    else localStorage.removeItem(storageKey);
    $('#key').value = '';
  }
};
$('#session').onclick = () =>
  modal(
    'Studio connection',
    `<p>${esc(data.host)} · v${esc(data.version)}</p>
 ${btn(
   'Refresh status',
   () => {
     dlg.close();
     refresh(true);
   },
   'wide',
 )}
 ${btn('Disconnect and forget key', logout, 'wide danger')}`,
  );
$('#add').onclick = () => plan();
function render() {
  $('#session').textContent = online ? 'Connected' : 'Offline';
  $('#session').className = online ? '' : 'warn';
  put(
    $('nav'),
    ['Dashboard', 'Library', 'Activity']
      .map((p) =>
        btn(
          p,
          () => {
            page = p;
            render();
            scrollTo(0, 0);
          },
          p === page ? 'on' : '',
          p,
        ),
      )
      .join(''),
  );
  $('#heading').textContent = page;
  $('#add').disabled = !online;
  const alert = !online
    ? `<div class="card pad between"><b class="warn">Offline · Last known status</b>${btn('Reconnect', () => refresh(true))}</div><br>`
    : data.waiting_storage || !data.cache_ready
      ? `<div class="card pad"><p class="warn">${esc(data.storage)}</p>${btn('Check storage &amp; resume', () => act('storage_check'), 'wide')}</div><br>`
      : '';
  put(
    $('#view'),
    alert + (page === 'Dashboard' ? dashboard() : page === 'Library' ? library() : activity()),
  );
  const needle = $('#needle');
  if (needle) needle.style.left = needle.dataset.p + '%';
}
function dashboard() {
  const a = data.active,
    j = data.jobs.find((x) => x.id === a?.id);
  const queue = data.jobs.filter((x) => x.id !== a?.id && x.status !== 'complete');
  const rows = past ? data.jobs.filter((x) => x.status === 'complete').reverse() : queue;
  const exporting = data.export_percent != null;
  const p = Math.min(
    100,
    Math.max(0, exporting ? data.export_percent : a?.total ? (100 * a.done) / a.total : 0),
  );
  const toggle = () => act(data.run_queue ? 'pause' : 'start');
  const activeId = a?.id;
  const hero = a
    ? `<section class="hero">${j ? jacket(j.book_id) : ''}<div class="body"><div class="details">
 <div class="status"><span class="dot"></span>${!online ? 'Last known status' : a.status === 'stopping' ? 'Stopping safely' : exporting ? 'Encoding M4B' : 'Generating audio'}</div>
 <h2>${esc(a.book)}</h2><div class="meta"><span>${icon('book')}${esc(a.name)}</span><span>${icon('mic')}${esc(j?.voice)}</span></div></div>
 <div class="wave"><svg viewBox="0 0 840 60" preserveAspectRatio="none" aria-hidden="true"><defs><clipPath id="played"><rect width="${8.4 * p}" height="60"/></clipPath></defs><g fill="#40515f">${bars}</g><g fill="#69e4bf" clip-path="url(#played)">${bars}</g></svg><b id="needle" data-p="${p}"></b></div>
 <div class="between metrics"><span><b>${p.toFixed(1)}%</b>${exporting ? 'encoded' : `${a.section ? 'Section ' + esc(a.section) + ' · ' : ''}${a.done} / ${a.total} chunks`}</span><span class="row">${icon('clock')}${esc(data.eta)}</span></div>
 <div class="actions">${btn(data.run_queue ? 'Pause after part' : 'Continue queue', toggle, 'primary', data.run_queue ? 'pause' : 'play', !online || a.status === 'stopping')}
 ${btn('Stop safely', () => ask('Stop this part?', 'Keep cached audio and stop generation. Retry interrupted work from the queue.', () => act('stop_safely', { job_id: activeId })), 'danger', 'stop', !online || a.status === 'stopping')}
 ${btn(
   'View activity',
   () => {
     page = 'Activity';
     render();
   },
   'plain',
   'Activity',
 )}</div></div></section>`
    : `<section class="card pad between"><div><h2>${data.waiting_storage ? 'Waiting for storage' : 'Studio idle'}</h2><small>${esc(data.queue_status)}</small></div>${btn('Start queue', () => act('start'), 'primary', 'play', !online || !queue.some((x) => x.status === 'queued'))}</section>`;
  return (
    hero +
    `<div class="split"><section class="card"><div class="pad between"><h2>Queue <span class="badge">${queue.length}</span></h2><div class="tabs">${btn(
      'Up next',
      () => {
        past = false;
        render();
      },
      past ? '' : 'on',
    )}${btn(
      'Completed',
      () => {
        past = true;
        render();
      },
      past ? 'on' : '',
    )}</div></div>
 ${rows.map((q) => `<div class="row job">${jacket(q.book_id)}<div class="grow"><h3>${esc(q.book)}</h3><small>${esc(q.name)} · ${esc(q.voice)}</small></div><span class="tag ${past ? 'good' : q.status === 'queued' ? 'waiting' : 'warn'}">${esc(q.status)}</span>${btn('<span class="sr">Options</span>', () => options(q), 'plain', 'more')}</div>`).join('') || '<p class="pad muted">No parts here yet.</p>'}
 <div class="job row">${btn('Manage queue', manage, 'plain', 'list', !online)}</div></section>
 <aside class="card pad"><div class="between"><h2>Studio host</h2><span class="tag ${online ? 'good' : 'warn'}"><span class="dot"></span>${online ? 'Connected' : 'Offline'}</span></div>
 <div class="row spaced">${icon('pc')}<div><h3>${esc(data.host)}</h3><small>AudiobookAI · v${esc(data.version)}</small></div></div>
 <hr><label class="switch"><div>Auto-continue<small>${!a ? 'Start the queue to enable' : data.run_queue ? 'Start the next part automatically' : 'Pause after this part'}</small></div><input id="auto" type="checkbox" ${data.run_queue ? 'checked' : ''} ${!online || !a || a.status === 'stopping' ? 'disabled' : ''}></label>
 <hr><div class="between"><span class="row">${icon('drive')}Raw cache</span><span class="${data.cache_ready ? 'mint' : 'warn'} sub">${data.cache_ready ? 'Ready' : 'Unavailable'}</span></div>
 <small>${esc(data.cache_path)}</small><p class="spaced">${data.free_bytes == null ? esc(data.storage) : (data.free_bytes / 1024 ** 3).toFixed(1) + ' GiB free'}</p>
 ${btn('Check storage &amp; resume', () => act('storage_check'), 'wide', 'drive', !online)}</aside></div>`
  );
}
document.addEventListener('change', (e) => {
  if (e.target.id === 'auto') {
    e.target.checked = data.run_queue;
    act(data.run_queue ? 'pause' : 'start');
  }
});
function options(j) {
  const waiting = data.jobs.filter((x) => x.status === 'queued'),
    i = waiting.indexOf(j);
  const move = (k) => () => act('move', { job_id: j.id, target_id: waiting[k].id });
  const command = (name) => () => act(name, { job_id: j.id });
  modal(
    j.book,
    `<p>${esc(j.name)} · ${esc(j.voice)} · ${esc(j.mode)}</p><small>${esc(j.status)} · ${esc(j.progress)}</small><p class="warn">${esc(j.error)}</p>` +
      (!online || past
        ? ''
        : (i >= 0
            ? btn(
                'Run this part only',
                command('run_selected'),
                'wide primary',
                'play',
                !!data.active,
              ) +
              btn('Move to front', move(0), 'wide', '', !i) +
              `<div class="tools">${btn('Move up', move(i - 1), '', '', !i)}${btn('Move down', move(i + 1), '', '', i === waiting.length - 1)}</div>`
            : btn('Retry · return to queue', command('retry'), 'wide primary')) +
          btn(
            'Remove part',
            () =>
              ask('Remove part?', j.name + ' · Saved audio stays on disk.', () =>
                act('remove', { job_id: j.id, confirmation: true }),
              ),
            'wide danger',
          )),
  );
}
function manage() {
  modal(
    'Manage queue',
    `<p>Audio and permanent completion history stay on disk. Finish or stop narration before clearing rows.</p>` +
      btn(
        'Clear completed rows',
        () =>
          ask('Clear verified completed rows?', 'This removes completed jobs from the queue.', () =>
            act('clear_completed', { confirmation: true }),
          ),
        'wide',
        '',
        !!data.active,
      ) +
      btn(
        'Clear entire queue',
        () => {
          modal(
            'Clear all rows?',
            `<p>Unfinished parts will also be removed. Type CLEAR QUEUE to confirm.</p><input id="confirm" aria-label="Confirmation">` +
              btn(
                'Clear queue',
                () => act('clear_all', { confirmation: $('#confirm').value }),
                'wide danger',
              ),
          );
        },
        'wide danger',
        '',
        !!data.active,
      ),
  );
}
function activity() {
  return `<div class="card pad"><h2>Queue activity</h2><p class="mint">${esc(data.queue_status)}</p><pre>${esc(data.queue_activity.slice().reverse().join('\n') || 'No events yet.')}</pre><hr><h2>Recent generation messages</h2><pre>${esc(data.log.join('\n') || 'Waiting for narration.')}</pre></div>`;
}
function library() {
  return `<div class="card between pad"><div><h2>EPUB imports</h2><small>New books and serial updates</small></div>${btn('Import EPUB', imports, 'primary', 'plus', !online)}</div><div class="library">${data.books.map((b) => `<div class="card pad">${jacket(b.id)}<h3>${esc(b.title)}</h3><small>${esc(b.author)} · ${b.sections} sections</small>${btn('Queue parts', () => plan(b.id), 'wide', 'plus', !online)}</div>`).join('')}</div>`;
}

function imports() {
  run(
    () => post('files'),
    ({ files }) => {
      modal(
        'Import EPUB',
        `<p>Upload a new book or an updated copy. Review changes before saving.</p>
 <label class="filepick"><b>Choose EPUB from phone</b><small>Up to 24 MiB · Sent to Studio for review</small><input type="file" id="epub" accept=".epub,application/epub+zip"></label>
 <hr><div class="between"><h3>Studio · books/</h3>${btn('Refresh', imports, 'plain')}</div>
 <small>Finish copying in Material Files before choosing a file.</small>
 ${files.map((f) => btn(esc(f.name) + '<small>' + esc(new Date(f.modified * 1000).toLocaleString()) + '</small>', () => run(() => post('review_file', { name: f.name }), review), 'wide fileitem')).join('') || '<p>No EPUBs found.</p>'}`,
      );
      $('#epub').onchange = (e) => {
        const f = e.target.files[0];
        if (!f) return;
        if (!f.size || f.size > 24 * 1024 ** 2)
          return toast('Choose a nonempty EPUB up to 24 MiB.');
        run(
          () =>
            api('/api/review-upload', f, {
              'Content-Type': 'application/epub+zip',
              'X-Filename': encodeURIComponent(f.name),
            }).then((x) => x.result),
          review,
        );
      };
    },
  );
}
function review(r) {
  const accept = () =>
    run(
      () => post('accept_import', { token: r.token }),
      (v) => {
        art.clear();
        page = 'Library';
        render();
        modal(
          v.message,
          `<p>${esc(r.title)} · ${v.total} sections</p><small>No narration started.</small>` +
            btn(
              r.old ? 'Queue new chapters' : 'Choose chapters',
              () =>
                plan(v.book_id, v.first === v.total ? String(v.first) : v.first + '-' + v.total),
              'wide primary',
            ) +
            btn('Done', () => dlg.close(), 'wide plain'),
        );
      },
    );
  modal(
    r.old ? 'Review update' : 'Review import',
    `<h3>${esc(r.title)}</h3><small>${esc(r.author)}</small>
 <div class="detailsbox"><b class="mint">${r.old} unchanged · ${r.total - r.old} new</b>
 ${r.added.map((name, i) => `<p>${r.old + i + 1} · ${esc(name)}</p>`).join('')}
 ${r.total - r.old > 10 ? '<small>Showing the first 10 additions</small>' : ''}<hr>books/${esc(r.name)}</div>
 <small>${r.old ? (r.replacing ? 'Keep jobs and audio. Studio will back up the current file before replacing it.' : 'Refresh the library from the file already on disk. Existing jobs and audio stay in place.') : 'Import into the Studio library.'}</small>` +
      btn(r.old ? 'Update existing book' : 'Import book', accept, 'wide primary') +
      btn('Choose another file', imports, 'wide plain'),
  );
}
function plan(id = data.books[0]?.id, ranges = '') {
  if (!id) return imports();
  run(
    () => api('/api/book?id=' + id),
    ({ previous, sections }) => {
      modal(
        'Add to queue',
        btn('Import or update an EPUB', imports, 'wide') +
          `
 <label>Book<select id="book">${data.books.map((b) => `<option value="${b.id}" ${id === b.id ? 'selected' : ''}>${esc(b.title)}</option>`).join('')}</select></label>
 <label>Narrator<select id="voice">${previous?.saved ? `<option value="previous">${esc(previous.voice)} · previous recording</option>` : ''}
 ${data.voices.map((v) => `<option value="${esc(v.id)}">${esc(v.name)}</option>`).join('')}</select></label>
 <label>Delivery<select id="mode"><option value="standard">Standard</option><option value="expressive">Expressive dialogue</option></select></label>
 <label>Sections per part<input id="size" type="number" min="1" max="100" value="6"></label>
 <label><input type="checkbox" id="remaining" ${ranges ? '' : 'checked'}> All unqueued story chapters</label>
 <label>Section numbers<input id="ranges" placeholder="3-9, 12, 15" value="${esc(ranges)}"></label>
 <details class="spaced" ${ranges ? 'open' : ''}><summary>Review ${sections.length} sections</summary>
 <div id="sections">${sections.map((x) => `<label class="section"><input type="checkbox" value="${x.index}">${x.index} · ${esc(x.title)} ${x.claimed ? ' · covered in previous edition' : ''}</label>`).join('')}</div></details>
 <p class="sub" id="estimate"></p>` +
          btn('Add to queue', submit, 'wide primary'),
      );
      $('#book').onchange = (e) => plan(Number(e.target.value));
      $('#mode').value = previous?.mode || 'expressive';
      const input = $('#ranges'),
        auto = $('#remaining'),
        boxes = Array.from(document.querySelectorAll('#sections input'));
      function update() {
        const parts = input.value.split(',').map((x) => x.trim().split('-').map(Number));
        let count = 0;
        for (const b of boxes) {
          b.checked = parts.some(([a, z = a]) => a <= +b.value && +b.value <= z);
          if (b.checked) count++;
        }
        $('#estimate').textContent = auto.checked
          ? 'Studio skips existing jobs and completed sections for this edition.'
          : count +
            (count === 1 ? ' section' : ' sections') +
            ' selected · Parts ' +
            Math.ceil(count / (+$('#size').value || 1));
      }
      $('#sections').onchange = () => {
        auto.checked = false;
        const spans = [];
        for (const b of boxes.filter((x) => x.checked)) {
          const n = Number(b.value),
            last = spans.at(-1);
          if (last && last[1] + 1 === n) last[1] = n;
          else spans.push([n, n]);
        }
        input.value = spans.map(([a, b]) => (a === b ? a : a + '-' + b)).join(', ');
        update();
      };
      input.oninput = () => {
        auto.checked = false;
        update();
      };
      auto.onchange = () => {
        if (auto.checked) input.value = '';
        update();
      };
      $('#size').oninput = update;
      update();
      function submit() {
        if (+$('#book').value !== id) return toast('Reopen the selected book.');
        if (!auto.checked && !input.value.trim()) return toast('Select at least one section.');
        run(
          () =>
            post('add', {
              book_id: id,
              ranges: input.value,
              all_unqueued: auto.checked,
              batch_size: Number($('#size').value),
              acting_mode: $('#mode').value,
              voice: $('#voice').value,
              previous_id: previous?.id,
            }),
          (result) => {
            dlg.close();
            past = false;
            page = 'Dashboard';
            render();
            toast(result.message);
            scrollTo(0, 0);
          },
        );
      }
    },
  );
}
window.addEventListener('focus', () => refresh());
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) refresh();
});
setInterval(() => {
  if (!document.hidden) refresh();
}, 3500);
if (key) refresh();
