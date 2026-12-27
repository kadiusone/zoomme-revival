'use strict';

const $ = id => document.getElementById(id);
const fields = ['enabled', 'sleep', 'wake', 'fit', 'slides', 'panel'];
const names = {enabled: 'Harmonogram snu', sleep: 'Godzina snu', wake: 'Godzina pobudki',
  fit: 'Dopasowanie zdjęcia', slides: 'Czas slajdu', panel: 'Czas panelu'};
const limits = {sleep: [0, 1439], wake: [0, 1439], slides: [5, 120], panel: [10, 300]};
const errors = {sleep: 'Podaj godzinę w formacie GG:MM.', wake: 'Podaj godzinę w formacie GG:MM.',
  slides: 'Wpisz liczbę całkowitą od 5 do 120 s.', panel: 'Wpisz liczbę całkowitą od 10 do 300 s.'};
const equalHours = 'Godzina pobudki musi się różnić od godziny snu.';
const url = '/api/settings';
let base, latest, sent, mode = 'loading', checked = false, uncertainStorage = false;
const storageWarning = 'Odczyt nie potwierdza trwałości. Przed ponowną próbą poproś administratora o sprawdzenie dysku gatewaya.';

function clock(n) {
  return [Math.floor(n / 60), n % 60].map(v => String(v).padStart(2, '0')).join(':');
}
function minute(value) {
  return /^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(value) ? +value.slice(0, 2) * 60 + +value.slice(3) : value;
}
function duration(value) {
  return /^[0-9]+$/.test(value) ? Number(value) : value;
}
function draft() {
  return {enabled: $('enabled').checked, sleep: minute($('sleep').value), wake: minute($('wake').value),
    fit: document.querySelector('[name=fit]:checked').value === 'whole',
    slides: duration($('slides').value.trim()), panel: duration($('panel').value.trim())};
}
function changed(v) {
  return fields.filter(k => v[k] !== base.settings[k]);
}
function display(k, v) {
  if (k === 'fit') return v ? 'Całe zdjęcie' : 'Wypełnij ekran';
  if (k === 'enabled') return v ? 'Włączony' : 'Wyłączony';
  if (k === 'sleep' || k === 'wake') return typeof v === 'number' ? clock(v) : v;
  return String(v);
}
function fill(s) {
  $('enabled').checked = s.enabled;
  for (const k of Object.keys(limits)) $(k).value = display(k, s[k]);
  for (const el of document.querySelectorAll('[name=fit]')) el.checked = (el.value === 'whole') === s.fit;
}
function rangeOK(v, [low, high]) {
  return Number.isInteger(v) && v >= low && v <= high;
}
function validate(v, show, serverField) {
  const invalid = {};
  for (const [k, range] of Object.entries(limits)) if (!rangeOK(v[k], range)) invalid[k] = errors[k];
  if (v.enabled && !invalid.sleep && !invalid.wake && v.sleep === v.wake) invalid.wake = equalHours;
  if (serverField in errors && !invalid[serverField]) invalid[serverField] = errors[serverField];
  for (const k of Object.keys(limits)) {
    const el = $(k + 'Error');
    el.hidden = !(show && invalid[k]);
    el.textContent = el.hidden ? '' : invalid[k];
    if (el.hidden) $(k).removeAttribute('aria-invalid');
    else $(k).setAttribute('aria-invalid', 'true');
  }
  return Object.keys(invalid);
}
function snapshot(value) {
  const {revision, settings} = value;
  if (typeof revision !== 'string' || !/^(?:0|[1-9][0-9]{0,18})$/.test(revision)
      || !settings || typeof settings.enabled !== 'boolean' || typeof settings.fit !== 'boolean'
      || Object.entries(limits).some(([k, range]) => !rangeOK(settings[k], range))
      || (settings.enabled && settings.sleep === settings.wake)) throw new Error('Invalid gateway snapshot');
  return value;
}
function sync() {
  const dirty = base && changed(draft()).length > 0;
  $('lock').disabled = mode !== 'ready';
  $('sleep').disabled = $('wake').disabled = !$('enabled').checked;
  $('save').disabled = mode !== 'ready' || (!dirty && base?.revision !== '0');
  $('save').textContent = mode === 'saving' ? 'Zapisywanie…' : 'Zapisz ustawienia';
  $('draft').textContent = mode === 'saving' ? 'Zapis w toku' : dirty ? 'Niezapisane zmiany'
    : base?.revision === '0' ? 'Wartości początkowe' : 'Brak zmian do zapisania';
  const shown = mode === 'conflict' ? latest : mode === 'unknown' ? null : base;
  $('rev').textContent = !shown ? '—' : shown.revision === '0' ? 'Brak publikacji' : shown.revision;
  $('frame').textContent = shown && shown.revision !== '0' ? 'Brak potwierdzenia z ramki' : '—';
}
function notice(title = '', detail = '', tone = '', action = '', review = false, focus = false) {
  $('notice').hidden = !title;
  $('notice').dataset.tone = tone;
  $('message').textContent = title;
  $('detail').textContent = detail;
  $('diff').hidden = true;
  $('reload').hidden = !action;
  $('reload').textContent = action;
  $('reload').disabled = false;
  $('review').hidden = !review;
  $('live').textContent = focus ? '' : `${title} ${detail}`.trim();
  if (focus) $('message').focus();
}
function useSnapshot(current) {
  base = current;
  mode = 'ready';
  checked = false;
  fill(base.settings);
  validate(draft(), false);
  $('form').hidden = false;
  sync();
}
async function request(options) {
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), 15000);
  try {
    const response = await fetch(url, {cache: 'no-store', credentials: 'omit', redirect: 'error',
      ...options, signal: abort.signal});
    let body;
    if (response.headers.get('Content-Type')?.startsWith('application/json')) body = await response.json();
    return [response.status, body];
  } finally {
    clearTimeout(timer);
  }
}
async function fetchSnapshot() {
  const [status, body] = await request();
  if (status !== 200) throw new Error('Read failed');
  return snapshot(body);
}
async function read(focus = false) {
  mode = 'loading';
  sync();
  notice('Odczyt ustawień…');
  try {
    useSnapshot(await fetchSnapshot());
    if (base.revision === '0') notice('Brak zapisanych ustawień na gatewayu.',
      'Pokazujemy wartości początkowe. Możesz je opublikować lub edytować.');
    else notice();
    if (focus) $('screen').focus();
  } catch {
    mode = 'read-error';
    sync();
    notice('Nie udało się odczytać ustawień.', 'Sprawdź połączenie z dozwoloną siecią domową i spróbuj ponownie.',
      'bad', 'Ponów odczyt', false, true);
  }
}
function conflict(current, reconciled = false) {
  mode = 'conflict';
  latest = current;
  sync();
  notice(reconciled ? 'Stan gatewaya różni się od szkicu.' : 'Ktoś zapisał nowsze ustawienia.',
    `Na gatewayu jest rewizja ${latest.revision}. ${reconciled ? storageWarning : 'Twoich zmian nie zapisano.'}`, 'warn',
    'Wczytaj aktualne i odrzuć mój szkic', true, true);
  const list = $('diff');
  const v = draft();
  list.replaceChildren();
  for (const k of changed(v)) {
    const li = document.createElement('li');
    li.textContent = `${names[k]}: na gatewayu ${display(k, latest.settings[k])}; Twoja wersja ${display(k, v[k])}.`;
    list.append(li);
  }
  list.hidden = !list.children.length;
}
function unknown(detail = 'Sprawdź zapisane ustawienia przed kolejną próbą.') {
  mode = 'unknown';
  sync();
  notice('Nie znamy wyniku zapisu.', detail, 'warn', 'Sprawdź stan na gatewayu', false, true);
}

$('form').addEventListener('input', event => {
  if (mode !== 'ready') return;
  if (event.target.id === 'enabled' && !$('enabled').checked) {
    for (const k of ['sleep', 'wake']) if (!Number.isInteger(minute($(k).value))) $(k).value = clock(base.settings[k]);
  }
  const invalid = validate(draft(), checked);
  if ($('notice').dataset.tone === 'good' || (!invalid.length && $('message').textContent === 'Sprawdź oznaczone pola.')) notice();
  sync();
});
$('form').addEventListener('submit', async event => {
  event.preventDefault();
  if (mode !== 'ready' || $('save').disabled) return;
  sent = draft();
  checked = true;
  const invalid = validate(sent, true);
  if (invalid.length) {
    notice('Sprawdź oznaczone pola.', 'Nie wysłano ustawień.', 'bad');
    $(invalid[0]).focus();
    return;
  }
  uncertainStorage = false;
  mode = 'saving';
  sync();
  notice('Zapisywanie ustawień…');
  try {
    const [status, body] = await request({method: 'POST', headers: {'Content-Type': 'application/json',
      'X-Zoomme-Settings': '1'}, body: JSON.stringify({previous_revision: base.revision, settings: sent})});
    if (status === 200) {
      useSnapshot(snapshot(body));
      notice('Zapisano na gatewayu.', `Rewizja ${base.revision}. Brak potwierdzenia z ramki.`, 'good', '', false, true);
    } else if (status === 409 && body?.error === 'conflict') {
      conflict(snapshot(body.current));
    } else if (status === 503 && body?.error === 'not_published') {
      mode = 'ready';
      sync();
      notice('Nie udało się zapisać ustawień.', 'Poprzedni stan na gatewayu nie zmienił się. Twoje zmiany nadal są w formularzu. Spróbuj ponownie, a jeśli błąd się powtórzy, skontaktuj się z administratorem.',
        'bad', '', false, true);
    } else if (status === 403 || status === 422) {
      mode = 'ready';
      sync();
      const denied = status === 403;
      const fieldsWithError = denied ? [] : validate(sent, true, body?.field);
      notice(denied ? 'Panel nie mógł zapisać z tego połączenia.' : 'Sprawdź oznaczone pola.',
        denied ? 'Otwórz właściwy adres HTTPS w dozwolonej sieci.' : 'Gateway odrzucił ustawienia.',
        'bad', '', false, !fieldsWithError.length);
      if (fieldsWithError.length) $(fieldsWithError[0]).focus();
    } else if (status === 500 && body?.error === 'publication_unknown') {
      uncertainStorage = true;
      unknown('Nie potwierdzono trwałości poprzedniego stanu. Odczytaj aktualną rewizję i skontaktuj się z administratorem.');
    } else unknown();
  } catch {
    unknown();
  }
});
$('reload').addEventListener('click', async () => {
  if (mode === 'conflict') {
    useSnapshot(latest);
    notice();
    $('screen').focus();
  } else if (mode === 'unknown') {
    $('reload').disabled = true;
    try {
      const current = await fetchSnapshot();
      const warning = uncertainStorage ? ` ${storageWarning}` : '';
      if (current.revision === base.revision) {
        mode = 'ready';
        sync();
        notice('Odczytano stan gatewaya.', 'Rewizja nie zmieniła się. Szkic nadal jest w formularzu.' + warning,
          'warn', '', false, true);
      } else if (fields.every(k => current.settings[k] === sent[k])) {
        useSnapshot(current);
        notice('Odczytano stan gatewaya.', `Rewizja ${base.revision} zawiera żądane wartości. Brak potwierdzenia z ramki.${warning}`,
          uncertainStorage ? 'warn' : 'good', '', false, true);
      } else conflict(current, uncertainStorage);
    } catch {
      unknown('Nie udało się odczytać stanu gatewaya. Szkic nadal jest w formularzu. Spróbuj ponownie.');
    }
  } else if (mode === 'read-error') read(true);
});
$('review').addEventListener('click', () => {
  if (mode !== 'conflict') return;
  const v = draft();
  const edits = Object.fromEntries(changed(v).map(k => [k, v[k]]));
  useSnapshot(latest);
  fill({...base.settings, ...edits});
  checked = true;
  validate(draft(), true);
  sync();
  notice('Sprawdź zmiany przed zapisem.', `Przeniesiono Twój szkic na rewizję ${base.revision}. Niczego jeszcze nie zapisano.`,
    'warn', '', false, true);
});
read();
