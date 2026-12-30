import assert from 'node:assert/strict'
import { log } from 'node:console'
import { chromium } from 'playwright-core'

const { origin, hostname } = new URL(process.argv[2])
assert.equal(hostname, '127.0.0.1', 'This test only accepts a local container')

const destinations = new Map([
  ['蔷薇丛的小书架', '/rosa-bookshelf/'],
  ['智慧商城', '/shopping-mall/'],
  ['小兔鲜儿', '/xiaotuxian-pc/'],
  ['B站首页复刻', '/bilibili-imitation/'],
  ['A Clock Inside The Rose', '/acir/dashboard']
])
const browser = await chromium.launch({ channel: 'chrome' })
try {
  const page = await browser.newPage({ baseURL: origin })
  page.setDefaultTimeout(10000)
  const problems = []
  const assets = new Set()
  page.on('pageerror', (error) => problems.push(error.message))
  page.on('response', (response) => {
    const type = response.request().resourceType()
    if (type !== 'script' && type !== 'stylesheet') return
    const mime = response.headers()['content-type'] || ''
    const valid = type === 'script' ? /^(application|text)\/javascript\b/ : /^text\/css\b/
    if (!response.ok() || !valid.test(mime)) problems.push([response.url(), response.status(), mime])
    assets.add(type)
  })

  // Exercise the real buttons, but intercept navigation before it leaves the website.
  await page.route('**/*', (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.origin !== origin) return route.abort()
    if (request.isNavigationRequest() && !['/', '/collection', '/project/bookshelf'].includes(url.pathname)) {
      return route.fulfill({ contentType: 'text/html', body: '<title>Mock project</title>' })
    }
    return route.continue()
  })

  const visit = async (path) => {
    const response = await page.goto(path, { waitUntil: 'domcontentloaded' })
    assert.equal(response.status(), 200, path)
    assert.equal(await page.locator('html').getAttribute('lang'), 'zh-CN', path)
    assert.deepEqual(problems, [])
  }
  await visit('/')
  await page.waitForURL('/home')
  const filings = [
    ['桂ICP备2026014459号', 'https://beian.miit.gov.cn/'],
    ['桂公网安备45012402000043号', 'https://beian.mps.gov.cn/#/query/webSearch?code=45012402000043']
  ]
  for (const [name, href] of filings) {
    const link = page.getByRole('link', { name, exact: true })
    await link.waitFor()
    assert.equal(await link.getAttribute('href'), href, name)
  }
  assert.deepEqual(assets, new Set(['script', 'stylesheet']))
  assert.equal((await page.request.get('/assets/ci-missing.js')).status(), 404)
  log('OK home, filing links, JS/CSS and missing asset handling')

  await visit('/project/bookshelf')
  await page.getByRole('heading', { name: '蔷薇丛的小书架' }).waitFor()
  log('OK deep link /project/bookshelf')

  for (const [title, path] of destinations) {
    await visit('/collection')
    await page.getByRole('heading', { name: '作品合集' }).waitFor()
    const card = page.getByRole('main').getByRole('listitem').filter({ hasText: title })
    await card.getByRole('button', { name: '在线体验' }).click()
    await page.getByRole('button', { name: '是', exact: true }).click()
    await page.waitForURL(path)
    log('OK destination', path)
  }
  assert.deepEqual(problems, [])
} finally {
  await browser.close()
}
