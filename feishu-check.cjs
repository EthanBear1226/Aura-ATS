const { chromium } = require('playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

// All pages and API calls are intercepted; no corporate data or live Feishu calls.
(async () => {
    const browser = await chromium.launch({
        executablePath: 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true
    });
    try {
        const context = await browser.newContext({viewport: {width: 1440, height: 1000}});
        await context.addInitScript(() => {
            if (!localStorage.getItem('aura_user')) localStorage.setItem('aura_user', JSON.stringify({role: 'Admin', name: 'QA Admin'}));
            localStorage.setItem('aura_token', 'test.' + btoa(JSON.stringify({exp: 4102444800})) + '.test');
        });
        const page = await context.newPage();
        const errors = [];
        page.on('pageerror', error => errors.push(error.message));
        page.on('dialog', dialog => dialog.accept());
        let configured = true, serviceFail = false, inviteFail = false, inviteCount = 0, sends = 0;
        let notice = {status: 'failed', can_retry: true, message: '飞书拒绝请求，请检查应用权限。'};
        const directory = {
            ready: true, message: '', configured: true, calendar_enabled: true, notifications_enabled: true,
            departments: [{id: 1, name: '研发'}],
            interviewers: [
                {id: 1, interviewer_id: null, name: '陈晨', role: 'Interviewer', email: 'chenchen@corp.test', status: 'pending', delivery_status: 'sent', calendar_authorized: false},
                {id: null, interviewer_id: 2, name: '<img src=x onerror=alert(1)>', role: 'Interviewer', email: '', status: 'needs_invite', calendar_authorized: false},
                {id: 3, interviewer_id: 3, name: '林晓', role: 'Interviewer', email: 'very.long.interviewer.email.for.layout@corp.test', status: 'activated', calendar_authorized: true}
            ]
        };
        const interview = {
            id: 1, interviewer_id: 1, interviewer_name: '陈晨', candidate_id: 1, job_title: '开发工程师',
            start_time: '2026-12-08T09:00:00', end_time: '2026-12-08T10:00:00',
            location: '线上会议', status: '已安排', feedback_revision_count: 0,
            candidate: {id: 1, name: '测试候选人', job: '开发工程师', stage: '面试中', exp: '3年', skills: []}
        };
        await page.route('**/*', async route => {
            const request = route.request();
            const url = new URL(request.url());
            assert.equal(url.origin, 'http://feishu.test', 'Unexpected external request');
            if (url.pathname === '/api/settings/feishu/onboarding' && request.method() === 'GET') return route.fulfill({
                status: serviceFail ? 503 : 200,
                json: serviceFail ? {detail: '读取失败，请刷新重试。'} : {...directory, configured, ready: configured,
                    message: configured ? '' : '飞书企业应用尚未配置。'}
            });
            if (url.pathname === '/api/settings/feishu/onboarding' && request.method() === 'POST') {
                inviteCount++;
                const data = request.postDataJSON();
                assert.equal(data.email, 'new@corp.test');
                assert.equal(data.role, 'HiringManager');
                assert(!('password' in data) && !('open_id' in data));
                if (inviteFail) return route.fulfill({status: 503, json: {detail: '飞书成员不可见，请检查应用范围。'}});
                directory.interviewers.push({
                    id: 4, interviewer_id: null, name: data.name, email: data.email, role: data.role,
                    status: 'pending', delivery_status: 'sent', calendar_authorized: false
                });
                return route.fulfill({json: {id: 4, status: 'pending', delivery_status: 'sent', message: '飞书激活通知已发送。'}});
            }
            if (url.pathname.endsWith('/feishu-notification/retry')) {
                sends++;
                notice = {status: 'sent', can_retry: false, message: '飞书邀约已发送；未创建飞书日程。'};
                return route.fulfill({json: notice});
            }
            if (url.pathname.endsWith('/feishu-notification')) return route.fulfill({json: notice});
            if (url.pathname === '/api/interviews/1') return route.fulfill({json: interview});
            if (url.pathname.startsWith('/api/')) return route.fulfill({json: []});
            const file = path.resolve(__dirname, url.pathname.slice(1));
            if (!file.startsWith(__dirname + path.sep) || !fs.existsSync(file)) return route.fulfill({status: 404, body: ''});
            return route.fulfill({body: fs.readFileSync(file),
                contentType: file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'text/html'});
        });
        await page.goto('http://feishu.test/settings.html');
        await page.getByRole('button', {name: '协作账号', exact: true}).click();
        const rows = page.locator('#accountRows tr');
        await rows.first().waitFor();
        assert.equal(await rows.count(), 3);
        assert.equal(await page.locator('#accountRefresh svg').count(), 1);
        assert.equal(await page.locator('#accountRows img').count(), 0, 'Names must remain plain text');
        await page.locator('#accountSearch').fill('chenchen');
        assert.equal(await rows.count(), 1);
        await page.getByRole('button', {name: '邀请协作人', exact: true}).click();
        await page.locator('#onboardingDialog').waitFor({state: 'visible'});
        await page.locator('#onboardingEmail').fill('new@corp.test');
        await page.locator('#onboardingName').fill('新用人经理');
        await page.locator('#onboardingRole').selectOption('HiringManager');
        inviteFail = true;
        await page.getByRole('button', {name: '发送飞书激活通知', exact: true}).click();
        await page.getByText('飞书成员不可见，请检查应用范围。', {exact: true}).waitFor();
        fs.mkdirSync('.qa-feishu', {recursive: true});
        for (const width of [1440, 390, 320]) {
            await page.setViewportSize({width, height: 900});
            const dialog = page.locator('#onboardingDialog');
            assert(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
            assert.equal(await page.locator('#onboardingEmail').inputValue(), 'new@corp.test');
            await dialog.screenshot({path: `.qa-feishu/screenshot-invite-${width}.png`});
        }
        await page.setViewportSize({width: 1440, height: 1000});
        inviteFail = false;
        await page.getByRole('button', {name: '发送飞书激活通知', exact: true}).click();
        await page.locator('#onboardingDialog').waitFor({state: 'hidden'});
        assert.equal(inviteCount, 2);
        await page.locator('#accountSearch').fill('new@corp.test');
        await page.getByText('new@corp.test', {exact: true}).waitFor();
        await page.reload();
        await page.getByRole('button', {name: '协作账号', exact: true}).click();
        await page.getByText('new@corp.test', {exact: true}).waitFor();
        await page.waitForFunction(() => Number(getComputedStyle(document.getElementById('sec-interviewer-accounts')).opacity) === 1);
        fs.mkdirSync('.qa-feishu', {recursive: true});
        for (const width of [1440, 1024, 760, 390, 320]) {
            await page.setViewportSize({width, height: 1000});
            await page.screenshot({path: `.qa-feishu/screenshot-settings-${width}.png`});
            assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), `Page overflow at ${width}`);
            const bounds = await page.locator('#sec-interviewer-accounts').boundingBox();
            assert(bounds.width > 0 && bounds.x + bounds.width <= width + 1, `Settings outside viewport ${width}`);
        }
        await page.setViewportSize({width: 390, height: 844});
        await page.getByRole('button', {name: '邀请协作人', exact: true}).click();
        await page.locator('#onboardingDialog').waitFor({state: 'visible'});
        await page.screenshot({path: '.qa-feishu/screenshot-confirm-mobile.png'});
        const dialog = await page.locator('#onboardingDialog').boundingBox();
        assert(dialog.x >= 0 && dialog.x + dialog.width <= 390);
        await page.getByRole('button', {name: '取消', exact: true}).click();
        configured = false;
        await page.getByRole('button', {name: '刷新协作账号'}).click();
        await page.getByText('未配置', {exact: true}).waitFor();
        assert(await page.getByRole('button', {name: '邀请协作人', exact: true}).isDisabled());
        serviceFail = true;
        await page.getByRole('button', {name: '刷新协作账号'}).click();
        await page.getByText('读取失败，请刷新重试。', {exact: true}).waitFor();
        assert.equal(await rows.count(), 0);
        await page.goto('http://feishu.test/feishu-activate.html#token=synthetic');
        await page.getByRole('button', {name: '激活并授权日历'}).waitFor();
        await page.goto('http://feishu.test/feishu-activate.html?preview=collaborator#token=synthetic&activation=account');
        await page.getByRole('button', {name: '通过飞书激活'}).waitFor();
        assert(await page.locator('#activationCalendar').isHidden());
        await page.screenshot({path: '.qa-feishu/screenshot-activation-mobile.png'});
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
        await page.goto('http://feishu.test/feishu-activate.html?error=授权尚未完成');
        assert(await page.getByRole('button', {name: '激活并授权日历'}).isHidden());
        await page.getByRole('link', {name: '通过飞书重新登录'}).waitFor();
        await page.goto('http://feishu.test/interview-detail.html?id=1');
        await page.getByText('飞书拒绝请求，请检查应用权限。', {exact: true}).waitFor();
        await page.locator('#feishuNoticeRetry').click();
        await page.getByText('飞书邀约已发送；未创建飞书日程。', {exact: true}).waitFor();
        assert.equal(sends, 1);
        assert(await page.locator('#feishuNoticeRetry').isHidden());
        await page.screenshot({path: '.qa-feishu/screenshot-notification-mobile.png'});
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
        await page.goto('http://feishu.test/settings.html');
        await page.evaluate(() => localStorage.setItem('aura_user', JSON.stringify({role: 'Recruiter', name: 'QA HR'})));
        await page.reload();
        assert(await page.locator('[data-setting="interviewer-accounts"]').isHidden());
        assert.deepEqual(errors, []);
        console.log('PASS Feishu UI: email invitation, failure, pending activation, persistence, flags, safe text, notification retry, role boundary, activation page, desktop/mobile layout');
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
