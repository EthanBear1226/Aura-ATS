const { chromium } = require('playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

// Route every request locally; this test never accesses the test database.
(async () => {
    const browser = await chromium.launch({
        executablePath: 'C:/Program Files/Google/Chrome/Application/chrome.exe',
        headless: true,
    });
    try {
        const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
        await context.addInitScript(() => {
            localStorage.setItem('aura_user', JSON.stringify({ role: 'Admin', name: 'Test HR' }));
            localStorage.setItem('aura_token', 'test.' + btoa(JSON.stringify({ exp: 4102444800 })) + '.test');
        });
        const page = await context.newPage();
        const errors = [];
        const mutations = [];
        page.on('pageerror', error => errors.push(error.message));
        const titles = ['Java 开发工程师', '产品设计师', '数据分析师', '前端开发工程师', '测试开发工程师'];
        let jobs = Array.from({ length: 27 }, (_, i) => ({
            id: i + 1, title: `${titles[i % titles.length]} ${i + 1}`,
            department: i % 2 ? '产品与设计' : '研发部',
            location: i % 2 ? '上海 · 张江' : '北京 · 融新科技中心',
            salary_range: i % 2 ? '20k-30k' : '15k-25k', salary_months: 14,
            headcount: i % 3 + 1, experience: '3-5年', job_type: '全职',
            hr_name: i % 2 ? '林晓' : '陈晨', status: i % 3 ? '热招中' : '已停招',
            created_at: `2026-12-${String(i + 1).padStart(2, '0')}T08:00:00`,
            funnel: { new: i % 5, screened: i % 9, interviewing: i % 4, offered: i % 2 },
        }));
        let status = 200;
        let fetchCount = 0;
        await page.route('**/*', async route => {
            const url = new URL(route.request().url());
            if (url.origin !== 'http://jobs.test') return route.abort();
            if (url.pathname === '/api/jobs') {
                assert.equal(route.request().method(), 'GET');
                assert(route.request().headers().authorization?.startsWith('Bearer '));
                fetchCount++;
                return route.fulfill({ status, json: status === 200 ? jobs : { detail: '<b>测试服务暂不可用</b>' } });
            }
            if (url.pathname.startsWith('/api/jobs/')) {
                mutations.push(route.request().postDataJSON());
                const job = jobs.find(item => item.id === Number(url.pathname.split('/').pop()));
                Object.assign(job, mutations.at(-1));
                return route.fulfill({ json: job });
            }
            if (url.pathname.startsWith('/api/')) return route.fulfill({ json: [] });
            const file = path.resolve(__dirname, url.pathname.slice(1));
            if (!file.startsWith(__dirname + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
                return route.fulfill({ status: 404, body: '' });
            }
            return route.fulfill({
                contentType: file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'text/html',
                body: fs.readFileSync(file),
            });
        });
        const rows = page.locator('.job-row');
        const search = page.getByRole('searchbox', { name: '搜索职位', exact: true });
        const ready = () => page.waitForFunction(() => document.getElementById('jobsGrid').getAttribute('aria-busy') === 'false');
        await page.goto('http://jobs.test/jobs.html');
        await ready();
        assert.equal(await rows.count(), 10);
        assert.equal(await page.locator('#countActive').innerText(), '18');
        assert.equal(await page.locator('#countPaused').innerText(), '9');
        assert.equal(await rows.first().getAttribute('aria-label'), '产品设计师 27');
        assert(await page.getByRole('button', { name: '上一页', exact: true }).isDisabled());
        await page.getByRole('button', { name: '下一页', exact: true }).click();
        assert.equal(await page.locator('#jobsPageNumber').innerText(), '2 / 3');
        await search.fill('Java');
        assert.equal(await rows.count(), 6);
        assert.equal(await page.locator('#jobsPageNumber').innerText(), '1 / 1');
        await search.fill('张江');
        assert.equal(await page.locator('#jobsRange').innerText(), '共 13 个职位，显示 1–10');
        await search.fill('林晓');
        assert.equal(await page.locator('#jobsRange').innerText(), '共 13 个职位，显示 1–10');
        await search.fill('');
        await page.getByRole('button', { name: '已停招 9', exact: true }).click();
        assert.equal(await rows.count(), 9);
        assert.equal(await page.locator('[data-action="copy"]').count(), 0);
        assert.equal(await page.locator('.job-actions a').count(), 9, 'Paused jobs remain editable');
        await page.getByRole('combobox', { name: '部门', exact: true }).selectOption('产品与设计');
        assert.equal(await rows.count(), 4);
        await search.fill('不存在的职位');
        assert(await page.getByRole('heading', { name: '没有符合条件的职位' }).isVisible());
        await page.getByRole('button', { name: '清除筛选', exact: true }).click();
        assert.equal(await rows.count(), 10);
        await page.getByRole('combobox', { name: '排序', exact: true }).selectOption('oldest');
        assert.equal(await rows.first().getAttribute('aria-label'), 'Java 开发工程师 1');
        await page.getByRole('combobox', { name: '每页职位数', exact: true }).selectOption('20');
        assert.equal(await rows.count(), 20);
        await page.getByRole('button', { name: '下一页', exact: true }).click();
        assert.equal(await rows.count(), 7);
        await page.getByRole('combobox', { name: '每页职位数', exact: true }).selectOption('10');
        assert.equal(await page.locator('#jobsPageNumber').innerText(), '1 / 3');

        const pausedJob = rows.filter({ hasText: 'Java 开发工程师 1' });
        await pausedJob.getByRole('button', { name: '重新开启招募：Java 开发工程师 1', exact: true }).click();
        await page.getByRole('button', { name: '取消', exact: true }).click();
        assert.equal(mutations.length, 0);
        await pausedJob.getByRole('button', { name: '重新开启招募：Java 开发工程师 1', exact: true }).click();
        await page.getByRole('button', { name: '重新开启招募', exact: true }).click();
        await page.waitForFunction(() => document.getElementById('countActive').textContent === '19');
        assert.deepEqual(mutations, [{ status: '热招中' }]);
        await pausedJob.getByRole('button', { name: '停止招募：Java 开发工程师 1', exact: true }).click();
        await page.getByRole('button', { name: '取消', exact: true }).click();
        assert.equal(mutations.length, 1);
        const editHref = await pausedJob.getByRole('link', { name: '编辑职位：Java 开发工程师 1' }).getAttribute('href');
        assert.equal(editHref, 'add-job.html?job_id=1&mode=edit');

        jobs[0].title = '<img src=x onerror=alert(1)> ' + '超长职位名称'.repeat(8);
        jobs[0].location = 'LongLocationWithoutSpaces'.repeat(4);
        jobs[0].hr_name = '负责人名称'.repeat(8);
        jobs[0].department = '<b>研发与平台</b>';
        jobs[0].headcount = 0;
        jobs[0].funnel = null;
        await page.getByRole('button', { name: '刷新职位', exact: true }).click();
        await ready();
        assert.equal(await page.locator('.job-row img').count(), 0);
        assert.equal(await rows.first().locator('.job-metric strong').allTextContents().then(values => values.join(',')), '0,0,0,0');
        assert.equal(await rows.first().locator('.job-compensation .job-secondary').innerText(), '招聘 0 人');
        await rows.first().locator('[data-action="status"]').click();
        assert.equal(await page.locator('.danger-highlight-box img').count(), 0);
        await page.getByRole('button', { name: '取消', exact: true }).click();
        for (const width of [1440, 1280, 1100, 1024, 768, 390, 320]) {
            await page.setViewportSize({ width, height: 1000 });
            await page.mouse.move(width - 2, 2);
            await page.waitForFunction(() => {
                const width = document.querySelector('.sidebar').getBoundingClientRect().width;
                return innerWidth <= 768 ? Math.abs(width - innerWidth) < 1 : Math.abs(width - 64) < 1;
            });
            await page.evaluate(() => document.fonts.ready);
            const overflow = await page.evaluate(() => {
                const content = document.querySelector('.page-content');
                const outside = [...document.querySelectorAll('.job-row, .job-row > *, .jobs-filters, .jobs-search, .jobs-heading')]
                    .filter(el => el.getBoundingClientRect().right > innerWidth + 1 || el.scrollWidth > el.clientWidth + 1)
                    .map(el => el.className);
                return { outside, horizontal: content.scrollWidth > content.clientWidth + 1 };
            });
            assert.deepEqual(overflow, { outside: [], horizontal: false }, `No overflowing text or controls at ${width}px`);
            const iconCount = await page.locator('.job-actions .lucide').count();
            assert(iconCount > 0, 'Local Lucide assets render');
            if (width <= 768) {
                assert(await page.locator('.nav-item').evaluateAll(items => items.every(item => item.getBoundingClientRect().right <= innerWidth + 1)), 'All mobile navigation entries are visible');
            }
        }
        // Capture clean synthetic data, not the deliberately malicious long-name fixture.
        jobs[0].title = 'Java 开发工程师';
        jobs[0].location = '北京 · 融新科技中心';
        jobs[0].hr_name = '陈晨';
        jobs[0].department = '研发部';
        await page.getByRole('button', { name: '刷新职位', exact: true }).click();
        await ready();
        const output = path.join(__dirname, '.qa-jobs-list');
        fs.mkdirSync(output, { recursive: true });
        await page.setViewportSize({ width: 1440, height: 1000 });
        await page.waitForFunction(() => document.querySelector('.sidebar').getBoundingClientRect().width <= 65);
        await page.locator('.toast').waitFor({ state: 'detached' });
        await page.evaluate(() => { document.querySelector('.page-content').scrollTop = 0; });
        await page.screenshot({ path: path.join(output, 'screenshot-desktop.png'), fullPage: true });
        await page.setViewportSize({ width: 390, height: 844 });
        await page.waitForFunction(() => Math.abs(document.querySelector('.sidebar').getBoundingClientRect().width - innerWidth) < 1);
        await page.evaluate(() => { document.querySelector('.page-content').scrollTop = 0; });
        await page.screenshot({ path: path.join(output, 'screenshot-mobile.png'), fullPage: false });

        status = 503;
        await page.getByRole('button', { name: '刷新职位', exact: true }).click();
        await ready();
        assert(await page.getByRole('heading', { name: '职位列表加载失败' }).isVisible());
        assert.equal(await page.locator('.jobs-message b').count(), 0);
        await search.fill('Java');
        assert(await page.getByRole('heading', { name: '职位列表加载失败' }).isVisible(), 'Filtering must not conceal API failure');
        status = 200;
        await page.getByRole('button', { name: '重新加载', exact: true }).click();
        await ready();
        assert.equal(await rows.count(), 6);
        await search.fill('');
        jobs = [];
        await page.getByRole('button', { name: '刷新职位', exact: true }).click();
        await ready();
        assert(await page.getByRole('heading', { name: '暂未发布任何招聘职位' }).isVisible());
        assert(await page.locator('#jobsPagination').isHidden());
        assert.equal(await page.locator('#countAll').innerText(), '0');
        assert.deepEqual(errors, []);
        console.log(`PASS: 27-job fixtures, search, filters, sort, pagination, safe text, status confirmation, errors, empty state and 7 viewport widths; ${fetchCount} mocked reads.`);
        console.log(`Screenshots: ${output}`);
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
