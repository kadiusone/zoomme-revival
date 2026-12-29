'use strict';
(() => {
  const api = '/api/uploads';
  const marker = {'X-Zoomme-Photos': '1'};
  const input = document.getElementById('upload-files');
  const send = document.getElementById('upload-send');
  const selection = document.getElementById('upload-selection');
  const choices = document.getElementById('upload-choices');
  const queue = document.getElementById('upload-queue');
  const resultsHeading = document.getElementById('upload-results');
  const summary = document.getElementById('upload-summary');
  const live = document.getElementById('upload-live');
  const library = document.getElementById('upload-library');
  const libraryState = document.getElementById('library-state');
  const refresh = document.getElementById('upload-refresh');
  const dialog = document.getElementById('upload-confirm');
  const previewDialog = document.getElementById('photo-preview');
  const previewName = document.getElementById('preview-name');
  const previewStatus = document.getElementById('preview-status');
  const previewPhoto = document.getElementById('preview-photo');
  const previewRemove = document.getElementById('preview-remove');
  const deleteResult = document.getElementById('delete-result');
  const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/;
  const MiB = 1048576;
  const errors = {
    invalid_image: 'Nie można odczytać obrazu. Wybierz poprawny JPEG lub PNG.',
    multiple_frames: 'Plik zawiera wiele klatek. Wybierz statyczny JPEG lub PNG.',
    too_many_pixels: 'Obraz przekracza 24 MP. Zmniejsz obraz i wybierz go ponownie.',
    file_too_large: 'Plik przekracza 12 MiB.',
    batch_too_large: 'Partia przekracza 20 plików lub 64 MiB. Wybierz mniejszą partię.',
    library_full: 'Biblioteka osiągnęła limit. Usuń niepotrzebny podgląd.',
    disk_full: 'Brak wolnego miejsca wymaganego do zapisu. Skontaktuj się z administratorem.',
    staging_full: 'Brak miejsca na przetwarzanie. Spróbuj później.',
    preview_too_large: 'Nie udało się utworzyć podglądu w wymaganym rozmiarze.',
    access_denied: 'Otwórz panel przez właściwy adres HTTPS w dozwolonej sieci.',
    busy: 'Inny zapis jest w toku. Spróbuj później.',
    incomplete_body: 'Nie odebrano całej partii. Spróbuj ponownie.',
    invalid_request: 'Nieprawidłowa partia. Wybierz pliki ponownie.',
    unsupported_media_type: 'Nieobsługiwany format przesyłania.'
  };
  let records = [], rows = [], pendingSelection = [], batchError = '', sending = false;
  let readable = false, generation = 0, deleting = false, selectedDelete, uncertainDelete;

  let activePreview;

  function node(tag, text, parent) {
    const el = document.createElement(tag);
    if (text !== null) el.textContent = text;
    parent.append(el);
    return el;
  }
  function button(text, parent, click) {
    const el = node('button', text, parent);
    el.type = 'button';
    el.addEventListener('click', click);
    return el;
  }
  function bytes(n) {
    const format = new Intl.NumberFormat('pl', {maximumFractionDigits: 2});
    return n >= MiB ? format.format(n / MiB) + ' MiB' : n >= 1024 ? format.format(n / 1024) + ' KiB' : n + ' B';
  }
  function mime(file) {
    return file.type || (/\.png$/i.test(file.name) ? 'image/png' : /\.jpe?g$/i.test(file.name) ? 'image/jpeg' : '');
  }
  function fileError(file) {
    if (file.size > 12 * MiB) return errors.file_too_large;
    if (!file.size || !['image/png', 'image/jpeg'].includes(mime(file))) return errors.invalid_image;
    if ([...file.name].length > 255 || /[\x00-\x1f\x7f]/.test(file.name)) return 'Nieprawidłowa nazwa pliku.';
    return '';
  }
  function tune() {
    send.disabled = sending || deleting || !!batchError || rows.some(row => row.result === 'unknown')
      || !pendingSelection.some(f => !fileError(f));
    input.disabled = sending;
    for (const control of library.querySelectorAll('button')) control.disabled = !readable || deleting;
    previewRemove.disabled = !readable || deleting || !records.some(record => record.id === activePreview?.record.id);
    for (const row of rows) row.action.disabled = sending || deleting;
  }
  function pick() {
    pendingSelection = Array.from(input.files);
    const total = pendingSelection.reduce((sum, f) => sum + f.size, 0);
    batchError = pendingSelection.length > 20 || total > 64 * MiB ? errors.batch_too_large : '';
    const count = pendingSelection.length;
    selection.textContent = count ? `${count} plików · ${bytes(total)}. ${batchError}` : 'Nie wybrano plików.';
    if (count && rows.some(row => row.result === 'unknown')) {
      selection.textContent += ' Przed nowym przesłaniem sprawdź nieznane wyniki.';
    }
    choices.replaceChildren();
    for (const f of pendingSelection.slice(0, 20)) {
      const li = node('li', null, choices);
      node('div', `${f.name} · ${bytes(f.size)}${fileError(f) ? ' — ' + fileError(f) : ''}`, li);
    }
    if (count > 20) node('li', `Pozostałe pliki w odrzuconej partii: ${count - 20}.`, choices);
    tune();
  }

  function mark(row, result, text, tone = '') {
    row.result = result;
    row.note.textContent = text;
    row.note.dataset.tone = tone;
    row.progress.hidden = true;
    row.action.hidden = !['unknown', 'retry'].includes(result);
    row.action.textContent = result === 'retry' ? 'Ponów ten plik' : 'Sprawdź bibliotekę';
    row.action.setAttribute('aria-label', `${row.action.textContent}: ${row.file.name}`);
  }
  function makeRow(file) {
    const li = node('li', null, queue);
    const detail = node('div', null, li);
    node('strong', file.name, detail);
    node('div', bytes(file.size), detail).className = 'hint';
    const note = node('span', 'W kolejce', detail);
    note.className = 'photo-state';
    const progress = node('progress', null, detail);
    progress.hidden = true;
    progress.max = file.size || 1;
    progress.setAttribute('aria-label', `Wysyłanie bajtów: ${file.name}`);
    const row = {file, note, progress};
    row.action = button('Sprawdź bibliotekę', li, () => row.result === 'retry' ? transmit([row]) : reconcile(row));
    row.action.hidden = true;
    return row;
  }
  function requestBatch(batch) {
    const data = batch.map(({file}) => ({name: file.name, type: mime(file), size: file.size}));
    const metadata = new TextEncoder().encode(JSON.stringify(data));
    const prefix = new Uint8Array(4);
    new DataView(prefix.buffer).setUint32(0, metadata.length);
    const body = new Blob([prefix, metadata, ...batch.map(row => row.file)]);
    function progress(loaded) {
      let offset = prefix.length + metadata.length;
      for (const row of batch) {
        const done = Math.min(row.file.size, Math.max(0, loaded - offset));
        if (done >= row.file.size) mark(row, 'processing', 'Przetwarzanie i publikowanie…');
        else if (loaded >= offset) {
          row.note.textContent = 'Wysyłanie';
          row.progress.hidden = false;
          row.progress.value = done;
        }
        offset += row.file.size;
      }
    }
    return new Promise((resolve, reject) => {
      const req = new XMLHttpRequest();
      req.open('POST', api);
      req.timeout = 360000;
      req.responseType = 'json';
      req.setRequestHeader('Content-Type', 'application/vnd.zoomme.photo-batch');
      req.setRequestHeader('X-Zoomme-Photos', '1');
      req.upload.addEventListener('progress', event => { if (event.lengthComputable) progress(event.loaded); });
      req.upload.addEventListener('load', () => progress(body.size));
      req.addEventListener('load', () => resolve([req.status, req.response]));
      for (const event of ['error', 'timeout', 'abort']) req.addEventListener(event, reject);
      req.send(body);
    });
  }
  const validResult = item => item && (['published', 'duplicate'].includes(item.status) && uuid.test(item.id)
    || item.status === 'rejected' && Object.hasOwn(errors, item.error));

  async function transmit(batch) {
    if (sending || deleting || !batch.length) return;
    sending = true;
    if (document.activeElement === send || batch.some(row => document.activeElement === row.action)) resultsHeading.focus();
    for (const row of batch) mark(row, 'queued', 'W kolejce');
    tune();
    live.textContent = `Rozpoczęto przesyłanie: ${batch.length} plików.`;
    let status, payload;
    try { [status, payload] = await requestBatch(batch); } catch { /* Reconcile after uncertain transport. */ }
    if (status === 200 && Array.isArray(payload?.results) && payload.results.length === batch.length
        && payload.results.every(validResult)) {
      payload.results.forEach((result, index) => {
        const row = batch[index];
        if (result.status === 'published') mark(row, 'published', 'Opublikowano w katalogu. Brak potwierdzenia odtworzenia na ramce.', 'good');
        else if (result.status === 'duplicate') mark(row, 'duplicate', 'Identyczny plik jest już w bibliotece. Nie utworzono dodatkowej kopii.', 'good');
        else mark(row, 'rejected', 'Nie dodano. ' + errors[result.error], 'bad');
      });
    } else {
      const error = status === 413 ? 'batch_too_large' : status === 403 ? 'access_denied' : payload?.error;
      const known = [400, 403, 408, 409, 413, 415, 507].includes(status) && Object.hasOwn(errors, error);
      for (const row of batch) {
        if (known) mark(row, 'rejected', 'Nie dodano. ' + errors[error], 'bad');
        else mark(row, 'unknown', 'Wynik nieznany. Nie otrzymano wiarygodnej odpowiedzi. Sprawdź bibliotekę przed ponowieniem.', 'warn');
      }
    }
    sending = false;
    // Drop the input selection after each batch; results retain the exact File for reconciliation.
    input.value = '';
    pick();
    tune();
    summarize();
    void readLibrary(false);
  }

  function summarize(announce = true) {
    const count = state => rows.filter(row => row.result === state).length;
    summary.textContent = `Opublikowano: ${count('published')} · Identyczne: ${count('duplicate')} · Odrzucono: ${count('rejected')} · Do sprawdzenia: ${count('unknown') + count('retry')} · Znaleziono później: ${count('found')}.`;
    if (announce) live.textContent = summary.textContent;
  }

  async function showPreview(record, opener) {
    if (!readable || deleting) return;
    const current = {record, opener};
    activePreview = current;
    previewName.textContent = record.name;
    previewPhoto.alt = record.name;
    previewStatus.textContent = 'Wczytywanie zdjęcia…';
    previewStatus.hidden = false;
    previewDialog.returnValue = 'close';
    tune();
    previewDialog.showModal();

    try {
      const response = await fetch(`${api}/${record.id}`, {headers: marker, signal: AbortSignal.timeout(15000)});
      if (activePreview !== current || !previewDialog.open) return;
      if (response.status === 404) {
        previewStatus.textContent = 'Zdjęcia nie ma już w bibliotece.';
        previewRemove.disabled = true;
        return;
      }
      if (!response.ok || response.headers.get('Content-Type') !== 'image/jpeg') throw new Error();
      const image = await response.blob();
      if (activePreview !== current || !previewDialog.open) return;
      current.url = URL.createObjectURL(image);
      previewPhoto.src = current.url;
      await previewPhoto.decode();
      if (activePreview !== current || !previewDialog.open) return;
      previewStatus.hidden = true;
      previewPhoto.hidden = false;
    } catch {
      if (activePreview !== current || !previewDialog.open) return;
      previewStatus.textContent = 'Nie udało się wczytać podglądu. Zamknij okno i spróbuj ponownie.';
    }
  }

  function confirmDelete(record, remove) {
    if (!readable || deleting || !records.some(photo => photo.id === record.id)) return;
    selectedDelete = {record, remove};
    dialog.returnValue = 'cancel';
    document.getElementById('delete-name').textContent = record.name;
    dialog.showModal();
  }

  async function loadThumbnail(control) {
    const image = control.querySelector('img');
    const status = control.querySelector('span');
    let url;
    try {
      const response = await fetch(`${api}/${control.dataset.photoId}?size=thumbnail`, {
        headers: marker, signal: AbortSignal.timeout(15000)
      });
      if (!response.ok || response.headers.get('Content-Type') !== 'image/jpeg') throw new Error();
      const blob = await response.blob();
      if (!control.isConnected) return;
      url = URL.createObjectURL(blob);
      image.src = url;
      await image.decode();
      image.hidden = false;
      status.hidden = true;
    } catch {
      image.removeAttribute('src');
      status.textContent = 'Brak miniatury';
    } finally {
      if (url) URL.revokeObjectURL(url);
    }
  }

  const thumbnails = new IntersectionObserver(entries => {
    for (const {isIntersecting, target} of entries) {
      if (!isIntersecting || !target.isConnected) continue;
      thumbnails.unobserve(target);
      void loadThumbnail(target);
    }
  }, {rootMargin: '160px'});

  function renderLibrary() {
    thumbnails.disconnect();
    library.replaceChildren();
    for (const record of records) {
      const li = node('li', null, library);
      const preview = button(null, li, () => void showPreview(record, preview));
      preview.className = 'photo-thumbnail';
      preview.dataset.photoId = record.id;
      preview.setAttribute('aria-label', `Podgląd: ${record.name}`);
      const image = node('img', null, preview);
      image.alt = '';
      image.hidden = true;
      const status = node('span', 'Wczytywanie…', preview);
      status.setAttribute('aria-hidden', 'true');
      thumbnails.observe(preview);
      const detail = node('div', null, li);
      node('strong', record.name, detail);
      node('div', bytes(record.size), detail).className = 'hint';
      const remove = button('Usuń', li, () => confirmDelete(record, remove));
      remove.setAttribute('aria-label', `Usuń: ${record.name}`);
    }
    tune();
  }

  async function readLibrary(announce = true) {
    const request = ++generation;
    readable = false;
    libraryState.textContent = 'Odczytywanie listy…';
    tune();
    try {
      const response = await fetch(api, {headers: marker, cache: 'no-store', signal: AbortSignal.timeout(15000)});
      if (!response.ok) throw new Error(response.status === 403 ? errors.access_denied : '');
      const {photos} = await response.json();
      if (!Array.isArray(photos) || !photos.every(p => p && uuid.test(p.id) && typeof p.name === 'string'
        && /^[0-9a-f]{64}$/.test(p.sha256) && Number.isSafeInteger(p.size) && p.size > 0)) throw new Error();
      if (request !== generation) return null;
      const focus = library.contains(document.activeElement);
      records = photos;
      readable = true;
      renderLibrary();
      if (focus) document.getElementById('library-title').focus();
      const used = photos.reduce((sum, p) => sum + p.size, 0);
      libraryState.textContent = photos.length ? `Zdjęcia: ${photos.length} · ${bytes(used)}` : 'Nie dodano jeszcze zdjęć z panelu.';
      if (uncertainDelete) {
        deleteResult.textContent = photos.some(p => p.id === uncertainDelete)
          ? 'Zdjęcie nadal jest na liście. Możesz ponowić usunięcie po potwierdzeniu.' : 'Zdjęcia nie ma w bieżącej bibliotece.';
        uncertainDelete = null;
        live.textContent = deleteResult.textContent;
      } else if (announce) live.textContent = libraryState.textContent;
      return photos;
    } catch (error) {
      if (request === generation) {
        libraryState.textContent = (error.message === errors.access_denied ? error.message : 'Nie udało się odczytać listy.')
          + (records.length ? ' Widoczne dane są nieaktualne.' : '') + ' Odśwież listę.';
        if (announce) live.textContent = libraryState.textContent;
      }
      return null;
    }
  }

  async function reconcile(row) {
    const photos = await readLibrary();
    if (!photos || row.result !== 'unknown') return;
    try {
      const buffer = await crypto.subtle.digest('SHA-256', await row.file.arrayBuffer());
      const digest = Array.from(new Uint8Array(buffer), b => b.toString(16).padStart(2, '0')).join('');
      if (row.result !== 'unknown') return;
      const found = photos.some(p => p.sha256 === digest);
      if (found && document.activeElement === row.action) resultsHeading.focus();
      mark(row, found ? 'found' : 'retry', found ? 'Znaleziono ten plik w bibliotece.'
        : 'Nie ma go w bieżącym odczycie. Możesz ręcznie ponowić ten sam plik.', found ? 'good' : 'warn');
    } catch {
      mark(row, 'retry', 'Odczytano listę, ale nie można potwierdzić wyniku tego pliku. Możesz ręcznie ponowić ten sam plik.', 'warn');
    }
    live.textContent = row.note.textContent;
    summarize(false);
    pick();
  }

  async function removePhoto({record, remove}) {
    if (!readable || deleting) return;
    deleting = true;
    ++generation;
    const heading = document.getElementById('library-title');
    heading.focus();
    tune();
    let message = 'Usuwanie…';
    deleteResult.textContent = live.textContent = message;
    try {
      const reply = await fetch(`${api}/${record.id}`, {method: 'DELETE', headers: marker, signal: AbortSignal.timeout(15000)});
      const result = await reply.json();
      if (reply.ok && result.removed === record.id) message = 'Usunięto z katalogu.';
      else if (reply.status === 404 && result.error === 'not_found') message = 'Tej pozycji nie ma już w katalogu.';
      else if (reply.status === 403 || (reply.status === 409 && result.error === 'busy')
          || (reply.status === 507 && result.error === 'disk_full')) {
        message = 'Nie usunięto. ' + (reply.status === 403 ? errors.access_denied : errors[result.error]);
      } else throw new Error();
    } catch {
      uncertainDelete = record.id;
      readable = false;
      message = 'Nie znamy wyniku usunięcia. Odśwież listę przed następną próbą.';
    }
    deleting = false;
    deleteResult.textContent = live.textContent = message;
    tune();
    if (!uncertainDelete) {
      if (message.startsWith('Nie usunięto') && document.activeElement === heading) remove.focus();
      else await readLibrary(false);
    }
  }

  input.addEventListener('change', pick);
  document.getElementById('upload').addEventListener('submit', event => {
    event.preventDefault();
    if (send.disabled) return;
    queue.replaceChildren();
    rows = pendingSelection.map(makeRow);
    const batch = rows.filter(row => {
      const error = fileError(row.file);
      if (error) mark(row, 'rejected', 'Nie dodano. ' + error, 'bad');
      return !error;
    });
    void transmit(batch);
  });
  refresh.addEventListener('click', () => readLibrary());
  previewDialog.addEventListener('close', () => {
    const {record, opener, url} = activePreview;
    activePreview = null;
    previewPhoto.hidden = true;
    previewPhoto.removeAttribute('src');
    if (url) URL.revokeObjectURL(url);
    const focus = opener.isConnected && !opener.disabled ? opener : document.getElementById('library-title');
    focus.focus();
    if (previewDialog.returnValue === 'delete') confirmDelete(record, focus);
  });
  dialog.addEventListener('close', () => {
    const chosen = selectedDelete;
    selectedDelete = null;
    if (dialog.returnValue === 'delete') void removePhoto(chosen);
    else chosen.remove.focus();
  });
  pick();
  void readLibrary();
})();
