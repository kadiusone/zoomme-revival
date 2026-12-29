const assert = require('node:assert/strict');
const fs = require('node:fs');
const https = require('node:https');
const path = require('node:path');
const {chromium, devices} = require('playwright');

const [url, output, fixture] = process.argv.slice(2);
const authority = new URL(url);
const asset = name => fs.readFileSync(path.join(fixture, name));
const file = (name, buffer) => ({name, mimeType: 'image/png', buffer});
const text = (page, selector, value) => page.waitForFunction(([s, v]) =>
  document.querySelector(s)?.textContent.includes(v), [selector, value]);
const list = page => page.evaluate(() => fetch('/api/uploads', {headers: {'X-Zoomme-Photos': '1'}})
  .then(response => response.json()).then(data => data.photos));

function deliver(method, route, photo) {
  const meta = photo && Buffer.from(JSON.stringify([{name: photo.name, type: photo.mimeType, size: photo.buffer.length}]));
  const prefix = Buffer.alloc(4);
  if (meta) prefix.writeUInt32BE(meta.length);
  const body = photo ? Buffer.concat([prefix, meta, photo.buffer]) : Buffer.alloc(0);
  return new Promise((resolve, reject) => {
    const req = https.request({host: '127.0.0.1', servername: authority.hostname, port: authority.port,
      path: route, method, ca: asset('ca.pem'), headers: {host: authority.host, origin: url,
        'X-Zoomme-Photos': '1', 'content-length': body.length,
        ...(photo ? {'content-type': 'application/vnd.zoomme.photo-batch'} : {})}}, res => {
      res.resume();
      res.on('end', () => resolve(res.statusCode));
      res.on('error', reject);
    });
    req.on('error', reject);
    req.end(body);
  });
}

(async () => {
  const browser = await chromium.launch({args: ['--no-proxy-server', `--host-resolver-rules=MAP ${authority.hostname} 127.0.0.1`]});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 900}});
    const faults = [];
    page.on('pageerror', err => faults.push(err.message));
    const reply = await page.goto(url + '/');
    assert.equal((await reply.securityDetails()).issuer, 'ZM02 synthetic CA');
    await text(page, '#library-state', 'Nie dodano jeszcze');
    const blue = file('Święta.png', asset('blue.png'));
    const red = file('Święta.png', asset('red.png'));
    const green = file('Święta.png', asset('green.png'));
    const pick = files => page.locator('#upload-files').setInputFiles(files);
    const send = () => page.locator('#upload-send').press('Enter');
    assert.equal(await page.locator('#upload-files').getAttribute('multiple'), '');
    await page.locator('#slides').fill('71');
    const rev = await page.locator('#rev').textContent();
    await page.getByRole('link', {name: 'Zdjęcia z panelu'}).press('Enter');
    assert.equal(new URL(page.url()).hash, '#zdjecia');
    await pick(Array(21).fill(blue));
    await text(page, '#upload-selection', 'Partia przekracza');
    assert.ok(await page.locator('#upload-send').isDisabled());
    await pick([blue, red, file('inna nazwa.png', blue.buffer), file('uszkodzone.png', Buffer.from('not PNG'))]);
    await send();
    await text(page, '#upload-summary', 'Opublikowano: 2 · Identyczne: 1 · Odrzucono: 1');
    await text(page, '#library-state', 'Zdjęcia: 2');
    const original = await list(page);
    assert.equal(original.length, 2);
    assert.notEqual(original[0].id, original[1].id);
    const previews = page.getByRole('button', {name: /^Podgląd:/});
    const preview = page.locator('#photo-preview');
    for (const [index, channel] of [[0, 2], [1, 0]]) {
      const small = previews.nth(index).locator('img');
      await previews.nth(index).scrollIntoViewIfNeeded();
      await small.waitFor();
      assert.ok(await small.evaluate(image => image.naturalWidth > 0 && image.naturalWidth <= 192));
      const loaded = page.waitForResponse(response => response.url().endsWith('/api/uploads/' + original[index].id));
      await previews.nth(index).click();
      assert.equal((await loaded).status(), 200);
      const photo = preview.locator('img');
      await photo.waitFor();
      const pixel = await photo.evaluate(image => {
        const canvas = document.createElement('canvas');
        const context = canvas.getContext('2d');
        context.drawImage(image, 0, 0);
        return Array.from(context.getImageData(0, 0, 1, 1).data);
      });
      assert.ok(pixel[channel] > 240);
      await page.keyboard.press('Escape');
      await preview.waitFor({state: 'hidden'});
      assert.ok(await previews.nth(index).evaluate(button => button === document.activeElement));
    }
    await page.screenshot({path: path.join(output, 'zm03-desktop.png'), fullPage: true});

    const long = file('Długie-żółte-zdjęcie-'.repeat(8) + '.png', blue.buffer);
    await pick([long]);
    for (const width of [320, 390, 720, 1440]) {
      await page.setViewportSize({width, height: 900});
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      assert.ok(await page.locator('#upload-send').evaluate(e => e.getBoundingClientRect().height >= 44));
    }
    const mobile = await browser.newPage(devices['iPhone 13']);
    await mobile.goto(url + '/#zdjecia');
    await mobile.locator('#upload-files').setInputFiles([blue, red]);
    assert.equal(await mobile.locator('#upload-files').evaluate(e => e.files.length), 2);
    assert.equal(await mobile.evaluate(() => document.documentElement.scrollWidth), 390);
    await mobile.screenshot({path: path.join(output, 'zm03-mobile.png'), fullPage: true});
    await mobile.getByRole('button', {name: /^Podgląd:/}).first().click();
    const mobilePreview = mobile.locator('#photo-preview');
    await mobilePreview.locator('img').waitFor();
    assert.ok((await mobilePreview.boundingBox()).width <= 390);
    await mobilePreview.getByRole('button', {name: 'Zamknij'}).click();
    await mobilePreview.waitFor({state: 'hidden'});
    await mobile.close();

    // Same filename as two existing rows, but different bytes. Deliver exactly the
    // synthetic body for the first case, then drop the browser response both times.
    for (const landed of [true, false]) {
      const candidate = landed ? green : file('Święta.png', Buffer.concat([green.buffer, Buffer.from('new bytes')]));
      await page.route('**/api/uploads', async route => {
        if (route.request().method() !== 'POST') return route.continue();
        if (landed) assert.equal(await deliver('POST', '/api/uploads', candidate), 200);
        await route.abort('failed');
      });
      await pick([candidate]);
      await send();
      await text(page, '#upload-queue', 'Wynik nieznany');
      await page.unroute('**/api/uploads');
      if (!landed) {
        await page.route('**/api/uploads', route => route.fulfill({status: 503, json: {error: 'read_unavailable'}}));
        await page.getByRole('button', {name: /^Sprawdź bibliotekę/}).click();
        await text(page, '#library-state', 'Nie udało się odczytać');
        assert.equal(await page.getByRole('button', {name: /^Ponów ten plik/}).count(), 0);
        await page.unroute('**/api/uploads');
      }
      await page.getByRole('button', {name: /^Sprawdź bibliotekę/}).click();
      await text(page, '#upload-queue', landed ? 'Znaleziono ten plik' : 'Nie ma go w bieżącym odczycie');
      if (!landed) {
        assert.equal((await list(page)).length, 3);
        await page.getByRole('button', {name: /^Ponów ten plik/}).click();
        await text(page, '#upload-queue', 'Opublikowano w katalogu');
      }
    }
    await text(page, '#library-state', 'Zdjęcia: 4');
    const remove = page.getByRole('button', {name: /^Usuń:/}).first();
    await remove.press('Enter');
    await page.getByRole('dialog').waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Anuluj');
    await page.keyboard.press('Escape');
    await page.getByRole('dialog').waitFor({state: 'hidden'});
    assert.equal(await page.evaluate(() => document.activeElement.getAttribute('aria-label')), 'Usuń: Święta.png');
    assert.ok((await list(page)).some(p => p.id === original[0].id));

    await previews.first().click();
    await preview.locator('img').waitFor();
    await page.route('**/api/uploads/*', async route => {
      if (route.request().method() !== 'DELETE') return route.continue();
      assert.equal(new URL(route.request().url()).pathname, `/api/uploads/${original[0].id}`);
      assert.equal(await deliver('DELETE', `/api/uploads/${original[0].id}`), 200);
      await route.abort('failed');
    });
    await preview.getByRole('button', {name: 'Usuń…', exact: true}).click();
    await page.getByRole('button', {name: 'Usuń zdjęcie', exact: true}).press('Space');
    await text(page, '#delete-result', 'Nie znamy wyniku usunięcia');
    await page.unroute('**/api/uploads/*');
    await page.getByRole('button', {name: 'Odśwież listę'}).click();
    await text(page, '#delete-result', 'Zdjęcia nie ma w bieżącej bibliotece');
    const remaining = await list(page);
    assert.ok(!remaining.some(p => p.id === original[0].id) && remaining.some(p => p.id === original[1].id));
    await remove.click();
    await page.getByRole('button', {name: 'Usuń zdjęcie', exact: true}).click();
    await text(page, '#delete-result', 'Usunięto z katalogu');
    assert.ok(!(await list(page)).some(p => p.id === original[1].id));
    assert.equal(await page.locator('#slides').inputValue(), '71');
    assert.equal(await page.locator('#rev').textContent(), rev);
    assert.equal(await page.locator('#upload-live').getAttribute('role'), 'status');
    assert.deepEqual(faults, []);
    console.log('PASS: photo batch, same-name vs same-bytes, rejection, unknown upload/delete, manual retry, focus/Esc, mobile and desktop layout, unchanged ZM-02 draft and revision');
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
