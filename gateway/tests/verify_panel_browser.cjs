const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const https = require('node:https');
const path = require('node:path');
const {chromium} = require('playwright');

const [url, output, fixture] = process.argv.slice(2);
const publish = JSON.parse(fs.readFileSync(path.join(fixture, 'publisher.json')));
const settingsPath = path.join(fixture, 'management', 'settings.json');
const keyPath = path.join(fixture, 'settings.key');
const host = new URL(url).hostname;
const state = page => page.evaluate(() => fetch('/api/settings').then(response => response.json()));
const text = (page, selector, value) => page.waitForFunction(([s, v]) =>
  document.querySelector(s)?.textContent.includes(v), [selector, value]);
const capture = (page, name) => page.screenshot({path: path.join(output, name + '.png'), fullPage: true});

function contrast(a, b) {
  const luminance = hex => [0.2126, 0.7152, 0.0722].reduce((sum, weight, i) => {
    const n = parseInt(hex.slice(1 + i * 2, 3 + i * 2), 16) / 255;
    return sum + weight * (n <= .04045 ? n / 12.92 : ((n + .055) / 1.055) ** 2.4);
  }, 0);
  const l = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (l[0] + .05) / (l[1] + .05);
}

// Node does not inherit Chromium's test DNS mapping. Replay only this intercepted
// loopback request with the right SNI, Host and CA, then drop the browser response.
function deliver(request) {
  return new Promise((resolve, reject) => {
    const body = request.postDataBuffer();
    const req = https.request({host: '127.0.0.1', servername: host, port: new URL(url).port,
      path: '/api/settings', method: 'POST', ca: fs.readFileSync(path.join(fixture, 'ca.pem')),
      headers: {...request.headers(), host: new URL(url).host, 'content-length': body.length}}, response => {
      response.resume();
      response.on('end', () => resolve(response.statusCode));
      response.on('error', reject);
    });
    req.on('error', reject);
    req.end(body);
  });
}

(async () => {
  const browser = await chromium.launch({args: ['--no-proxy-server', `--host-resolver-rules=MAP ${host} 127.0.0.1`]});
  try {
    console.log(`Chromium ${browser.version()} (TLS error bypass disabled)`);
    const page = await browser.newPage({viewport: {width: 1440, height: 900}});
    const faults = [];
    page.on('pageerror', err => faults.push(err.message));
    const navigate = async () => {
      const response = await page.goto(url + '/');
      assert.equal(response.status(), 200);
      assert.equal((await response.securityDetails()).issuer, 'ZM02 synthetic CA');
      await page.locator('#form').waitFor({state: 'visible'});
    };
    await navigate();
    await text(page, '#rev', 'Brak publikacji');
    const tokens = await page.evaluate(() => {
      const style = getComputedStyle(document.documentElement);
      return Object.fromEntries(['ink', 'paper', 'bg', 'muted', 'accent', 'red', 'red-bg', 'amber',
        'amber-bg', 'green-bg', 'edge', 'focus'].map(k => [k, style.getPropertyValue('--' + k).trim()]));
    });
    for (const [a, b, min] of [['ink','paper',4.5], ['ink','bg',4.5], ['muted','bg',4.5],
      ['muted','paper',4.5], ['accent','green-bg',4.5], ['red','red-bg',4.5], ['amber','amber-bg',4.5],
      ['edge','paper',3], ['focus','paper',3], ['focus','amber-bg',3]]) {
      const ratio = contrast(tokens[a], tokens[b]);
      assert.ok(ratio >= min, `${a}/${b}: ${ratio.toFixed(2)}`);
      console.log(`Contrast ${a}/${b}: ${ratio.toFixed(2)}:1`);
    }
    await page.keyboard.press('Tab');
    assert.equal(await page.evaluate(() => document.activeElement.getAttribute('href')), '#ustawienia');
    await page.keyboard.press('Tab');
    assert.equal(await page.evaluate(() => document.activeElement.getAttribute('href')), '#zdjecia');
    await page.keyboard.press('Tab');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'enabled');
    assert.equal(await page.locator('#enabled').evaluate(el => getComputedStyle(el).outlineWidth), '3px');
    for (const width of [1440, 390, 320, 720]) {
      await page.setViewportSize({width, height: 900});
      const layout = await page.evaluate(() => {
        const box = s => document.querySelector(s).getBoundingClientRect();
        return {overflow: document.documentElement.scrollWidth > innerWidth, status: box('.status').top,
          editor: box('.editor').top, statusX: box('.status').left, editorX: box('.editor').left,
          sleep: box('#sleep').top, wake: box('#wake').top, save: box('#save').height};
      });
      assert.equal(layout.overflow, false);
      assert.ok(layout.save >= 44);
      if (width < 760) assert.ok(layout.status < layout.editor);
      else assert.ok(layout.statusX > layout.editorX);
      if (width < 400) assert.ok(layout.sleep < layout.wake);
      else assert.equal(layout.sleep, layout.wake);
      await capture(page, `panel-${width}px`);
    }
    const zoom = await browser.newPage({viewport: {width: 720, height: 450}, deviceScaleFactor: 2});
    await zoom.goto(url + '/');
    await zoom.locator('#form').waitFor({state: 'visible'});
    assert.equal(await zoom.evaluate(() => document.documentElement.scrollWidth), 720);
    await capture(zoom, 'panel-200pct-equivalent');
    await zoom.close();
    console.log('PASS: responsive 320/390/720/1440 CSS pixels, keyboard focus, 200% equivalent viewport and raster');

    await page.setViewportSize({width: 390, height: 900});
    const save = () => page.locator('#save').click();
    let posts = 0;
    page.on('request', req => { if (req.method() === 'POST') posts++; });
    await page.locator('#slides').fill('4');
    await save();
    await text(page, '#slidesError', 'od 5 do 120');
    assert.equal(posts, 0);
    await page.locator('#slides').fill('42');
    await save();
    await text(page, '#message', 'Zapisano na gatewayu.');
    await text(page, '#frame', 'Brak potwierdzenia z ramki');
    const revision = (await state(page)).revision;
    assert.equal(await page.locator('#rev').textContent(), revision);
    assert.equal(posts, 1);
    await capture(page, 'mobile-saved');

    await page.setViewportSize({width: 1440, height: 900});
    await page.locator('#slides').fill('60');
    const before = fs.readFileSync(settingsPath);
    fs.renameSync(keyPath, keyPath + '.offline');
    try {
      await save();
      await text(page, '#message', 'Nie udało się zapisać ustawień.');
      assert.equal(await page.locator('#slides').inputValue(), '60');
      assert.equal(await page.locator('#rev').textContent(), revision);
      assert.deepEqual(fs.readFileSync(settingsPath), before);
      await capture(page, 'desktop-signer-error');
    } finally { fs.renameSync(keyPath + '.offline', keyPath); }

    const latest = await state(page);
    execFileSync(publish[0], publish.slice(1), {input: JSON.stringify({previous_revision: latest.revision,
      settings: {...latest.settings, panel: 50}})});
    await save();
    await text(page, '#message', 'Ktoś zapisał nowsze ustawienia.');
    await text(page, '#diff', 'na gatewayu 42; Twoja wersja 60');
    assert.ok(await page.locator('#save').isDisabled());
    await capture(page, 'desktop-conflict');
    await page.locator('#review').click();
    assert.equal(await page.locator('#slides').inputValue(), '60');
    assert.equal(await page.locator('#panel').inputValue(), '50');
    assert.equal((await state(page)).settings.slides, 42);
    await save();
    await text(page, '#message', 'Zapisano na gatewayu.');
    assert.equal((await state(page)).settings.slides, 60);
    console.log('PASS: real mobile POST, local validation, missing signer preserves bytes/draft, CLI conflict and manual rebase on desktop');

    for (const landed of [true, false]) {
      await page.route('**/api/settings', async route => {
        if (route.request().method() !== 'POST') return route.continue();
        if (landed) assert.equal(await deliver(route.request()), 200);
        await route.abort('failed');
      });
      await page.locator('#slides').fill(landed ? '61' : '62');
      await save();
      await text(page, '#message', 'Nie znamy wyniku zapisu.');
      assert.ok(await page.locator('#save').isDisabled());
      await page.locator('#reload').click();
      await text(page, '#message', 'Odczytano stan gatewaya.');
      await text(page, '#detail', landed ? 'zawiera żądane wartości' : 'Rewizja nie zmieniła się');
      assert.equal(await page.locator('#slides').inputValue(), landed ? '61' : '62');
      await page.unroute('**/api/settings');
    }
    await page.route('**/api/settings', route => route.request().method() === 'POST'
      ? route.fulfill({status: 500, json: {error: 'publication_unknown'}}) : route.continue());
    await page.locator('#slides').fill('63');
    await save();
    await text(page, '#message', 'Nie znamy wyniku zapisu.');
    await text(page, '#detail', 'Nie potwierdzono trwałości poprzedniego stanu.');
    assert.ok(await page.locator('#save').isDisabled());
    await page.locator('#reload').click();
    await text(page, '#detail', 'Odczyt nie potwierdza trwałości');
    assert.equal(await page.locator('#slides').inputValue(), '63');
    await page.unroute('**/api/settings');
    assert.deepEqual(faults, []);
    console.log('PASS: interrupted response with and without commit, injected publication_unknown UI warning and GET reconciliation, no uncaught JS errors');
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
