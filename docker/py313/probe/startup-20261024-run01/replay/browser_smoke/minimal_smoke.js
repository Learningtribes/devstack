#!/usr/bin/env node
/**
 * Minimal LMS/Studio login smoke for a py313 replay run (Gate 1 sampler).
 * Usage: NODE_PATH=<e2e-browser>/node_modules node minimal_smoke.js <acceptance.json> <cms_url> <lms_url>
 */
const fs = require('fs');
const { chromium } = require('playwright-core');

const [acceptancePath, cmsBase, lmsBase] = process.argv.slice(2);
if (!acceptancePath || !cmsBase || !lmsBase) {
  console.error('usage: minimal_smoke.js <acceptance.json> <cms_url> <lms_url>');
  process.exit(2);
}

const accounts = JSON.parse(fs.readFileSync(acceptancePath, 'utf8'));

async function loginCms(page, email, password) {
  await page.goto(`${cmsBase}/signin`);
  await page.fill('#email', email);
  await page.fill('#password', password);
  await page.click('button[type=submit], .action-primary');
  await page.waitForURL((url) => !url.pathname.startsWith('/signin'), { timeout: 60000 });
  await page.waitForLoadState('networkidle');
}

async function loginLms(context, page, email, password) {
  await page.goto(`${lmsBase}/login`);
  await page.waitForLoadState('networkidle');
  const cookies = await context.cookies(lmsBase);
  const csrf = cookies.find((row) => row.name === 'csrftoken');
  if (!csrf) {
    throw new Error('csrftoken cookie missing after /login');
  }
  const response = await context.request.post(`${lmsBase}/user_api/v1/account/login_session/`, {
    form: { email, password },
    headers: {
      Referer: `${lmsBase}/login`,
      'X-CSRFToken': csrf.value,
    },
  });
  if (!response.ok()) {
    const body = await response.text();
    throw new Error(`login_session HTTP ${response.status()}: ${body.slice(0, 200)}`);
  }
  await page.goto(`${lmsBase}/dashboard`);
  await page.waitForLoadState('networkidle');
}

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  const page = await context.newPage();
  page.setDefaultTimeout(60000);
  try {
    const staff = accounts.staff;
    await loginCms(page, staff.email, staff.password);
    console.log('PASS studio login', page.url());
    const learner = accounts.learner;
    await loginLms(context, page, learner.email, learner.password);
    const path = new URL(page.url()).pathname;
    if (path.startsWith('/login')) {
      throw new Error('LMS still on login page: ' + page.url());
    }
    console.log('PASS lms login', page.url());
    await page.goto(`${lmsBase}/heartbeat`);
    const heartbeat = await page.locator('body').innerText();
    if (!heartbeat.includes('OK') && !heartbeat.includes('ok')) {
      throw new Error('unexpected /heartbeat body: ' + heartbeat.slice(0, 80));
    }
    console.log('PASS lms /heartbeat');
  } finally {
    await context.close();
    await browser.close();
  }
})().catch((err) => {
  console.error('FAIL browser smoke:', err.message);
  process.exit(1);
});