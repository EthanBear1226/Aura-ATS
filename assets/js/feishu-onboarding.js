(() => {
    'use strict';
    const $ = id => document.getElementById(id);
    const roles = {Interviewer: '面试官', HiringManager: '用人经理', Recruiter: '招聘HR'};
    let directory = null, loading = false, pending = false, selected = null;
    function departmentPath(id) {
        const seen = new Set();
        function visit(currentId) {
            if (!currentId || seen.has(Number(currentId))) return '';
            seen.add(Number(currentId));
            const department = directory?.departments.find(item => Number(item.id) === Number(currentId));
            if (!department) return '';
            const parent = visit(department.parent_id);
            return parent ? `${parent} / ${department.name}` : department.name;
        }
        return visit(id);
    }
    function departmentOptions() {
        const departments = directory?.departments || [];
        return [new Option('未分配部门', ''), ...[...departments]
            .sort((a, b) => departmentPath(a.id).localeCompare(departmentPath(b.id), 'zh-CN'))
            .map(department => {
                const path = departmentPath(department.id);
                const depth = path.split(' / ').length - 1;
                const option = new Option(`${'　'.repeat(depth)}${depth ? '└ ' : ''}${department.name}`, department.id);
                option.title = path;
                return option;
            })];
    }
    const admin = () => {
        try { return ['Admin', 'SuperAdmin'].includes(JSON.parse(localStorage.getItem('aura_user') || '{}').role); }
        catch (_) { return false; }
    };
    function element(tag, text, className) {
        const node = document.createElement(tag);
        if (text !== undefined) node.textContent = text;
        if (className) node.className = className;
        return node;
    }
    function button(label, icon, action) {
        const node = element('button', undefined, 'btn');
        node.type = 'button';
        const image = element('i');
        image.dataset.lucide = icon;
        node.append(image, document.createTextNode(label));
        node.onclick = action;
        return node;
    }
    async function request(url, options = {}) {
        const response = await fetch(url, {...options, signal: AbortSignal.timeout(30000)});
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail :
            response.status === 404 ? '未找到该账号或邀请。' : '请求失败，请稍后重试。');
        return data;
    }
    function render() {
        $('accountRows').replaceChildren();
        if (!directory) return;
        const query = $('accountSearch').value.trim().toLowerCase();
        const rows = directory.interviewers.filter(row =>
            [row.name, row.email, roles[row.role], departmentPath(row.department_id)]
                .some(value => String(value || '').toLowerCase().includes(query)));
        $('accountCount').textContent = `${rows.length} / ${directory.interviewers.length} 人`;
        $('accountListStatus').textContent = rows.length ? '' : query ? '没有匹配的人员' : '暂无协作账号';
        for (const person of rows) {
            const row = element('tr');
            const name = element('td', person.name);
            name.append(element('span', departmentPath(person.department_id) || '未分配部门', 'account-secondary'));
            const email = element('td', person.email || '待填写企业邮箱');
            const state = person.status === 'activated' ? '已激活' :
                person.status === 'revoked' ? '邀请已撤销' :
                person.status === 'needs_invite' ? '待邀请' : person.expired ? '邀请已过期' :
                person.delivery_status === 'failed' ? '通知发送失败' :
                ['sending', 'unknown'].includes(person.delivery_status) ? '通知结果待确认' :
                person.previously_activated ? '待重新授权' : '待激活';
            const status = element('td', state);
            const calendarRole = ['Interviewer', 'Recruiter'].includes(person.role);
            if (calendarRole) {
                status.append(element('span', person.calendar_authorized ? '日历已授权' : '日历未授权', 'account-secondary'));
            }
            if (person.error) status.append(element('span', person.error, 'account-secondary'));
            const actions = element('td');
            if (calendarRole || person.status !== 'activated') {
                const action = button(person.status === 'needs_invite' ? '邀请激活' :
                    person.status === 'activated' ? '重新授权' : '重发通知', 'send', () => open(person));
                action.disabled = pending || !directory.ready;
                actions.append(action);
            }
            if (person.membership_id) {
                const action = button('移除', 'user-minus', () => remove(person, true));
                action.disabled = pending;
                actions.append(action);
            } else if (person.status === 'pending' && !person.previously_activated) {
                const action = button('撤销邀请', 'x', () => remove(person, false));
                action.disabled = pending;
                actions.append(action);
            }
            row.append(name, email, element('td', roles[person.role]), status, actions);
            $('accountRows').append(row);
        }
        window.lucide?.createIcons();
    }
    async function load() {
        if (loading || pending) return;
        if (!admin()) {
            $('accountListStatus').textContent = '仅管理员可管理协作账号';
            $('accountAddPerson').disabled = true;
            return;
        }
        loading = true;
        directory = null;
        $('accountRefresh').disabled = $('accountAddPerson').disabled = true;
        $('accountRows').replaceChildren();
        $('accountCount').textContent = '';
        $('accountListStatus').textContent = '正在读取协作账号...';
        $('onboardingConfig').replaceChildren();
        $('onboardingConfigError').textContent = '';
        try {
            directory = await request('/api/settings/feishu/onboarding');
            for (const [label, value] of [['飞书应用', directory.configured ? '已配置' : '未配置'],
                ['账号激活', directory.ready ? '可发送邀请' : '待配置'],
                ['面试通知', directory.notifications_enabled ? '已启用' : '未启用'],
                ['日历查询', directory.calendar_enabled ? '已启用' : '未启用']]) {
                const item = element('div');
                item.append(element('dt', label), element('dd', value));
                $('onboardingConfig').append(item);
            }
            $('onboardingConfigError').textContent = directory.message;
            render();
        } catch (error) {
            $('accountListStatus').textContent = error.message || '读取失败，请刷新重试。';
        } finally {
            loading = false;
            $('accountRefresh').disabled = false;
            $('accountAddPerson').disabled = !directory?.ready;
        }
    }
    function open(person = null) {
        if (pending || !directory?.ready || !admin()) return;
        selected = person;
        $('onboardingTitle').textContent = person?.status === 'activated' ? '邀请重新授权' : '邀请协作人';
        $('onboardingEmail').value = person?.email || '';
        $('onboardingEmail').readOnly = Boolean(person?.email);
        $('onboardingName').value = person?.name || '';
        $('onboardingName').readOnly = Boolean(person);
        $('onboardingRole').value = person?.role || 'Interviewer';
        $('onboardingRole').disabled = Boolean(person);
        $('onboardingDepartment').replaceChildren(...departmentOptions());
        $('onboardingDepartment').value = person?.department_id || '';
        $('onboardingDepartment').disabled = Boolean(person?.interviewer_id);
        if (person?.id || person?.membership_id) $('onboardingDepartment').disabled = true;
        $('onboardingDialogStatus').textContent = '';
        $('onboardingDialog').showModal();
        $('onboardingEmail').focus();
    }
    async function send(event) {
        event.preventDefault();
        if (pending || !$('onboardingForm').reportValidity()) return;
        pending = true;
        const controls = [...$('onboardingForm').querySelectorAll('button, input, select')];
        const states = controls.map(control => control.disabled);
        controls.forEach(control => control.disabled = true);
        $('onboardingDialogStatus').textContent = '正在发送飞书激活通知...';
        try {
            const resend = Boolean(selected?.id);
            const result = await request(resend ? `/api/settings/feishu/onboarding/${selected.id}/resend` : '/api/settings/feishu/onboarding', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: resend ? undefined : JSON.stringify({
                    email: $('onboardingEmail').value.trim(), name: $('onboardingName').value.trim(),
                    role: $('onboardingRole').value,
                    department_id: Number($('onboardingDepartment').value) || null,
                    interviewer_id: selected?.interviewer_id || null
                })
            });
            $('onboardingDialog').close();
            window.showToast?.(result.message, result.delivery_status === 'sent' ? 'success' : 'warning');
        } catch (error) {
            $('onboardingDialogStatus').textContent = error.name === 'TimeoutError' || error.name === 'TypeError'
                ? '发送结果待确认，请关闭后刷新核对，勿立即重复发送。' : error.message;
        } finally {
            pending = false;
            controls.forEach((control, index) => control.disabled = states[index]);
            await load();
        }
    }
    function remove(person, membership) {
        window.showConfirm(membership ? '移除后，该协作账号将无法登录。确认移除？' :
            '撤销后，之前发送的飞书激活链接将失效。确认撤销？', async () => {
            if (pending) return;
            pending = true;
            render();
            try {
                const url = membership ? `/api/auth/invite/${person.membership_id}` :
                    `/api/settings/feishu/onboarding/${person.id}`;
                const result = await request(url, {method: 'DELETE'});
                window.showToast?.(result.detail, 'success');
            } catch (error) {
                window.showToast?.(error.message, 'error');
            } finally {
                pending = false;
                await load();
            }
        });
    }
    document.addEventListener('DOMContentLoaded', () => {
        $('accountRefresh').onclick = load;
        $('accountSearch').oninput = render;
        $('accountAddPerson').onclick = () => open();
        $('onboardingForm').onsubmit = send;
        $('onboardingCancel').onclick = () => { if (!pending) $('onboardingDialog').close(); };
        $('onboardingDialog').addEventListener('cancel', event => { if (pending) event.preventDefault(); });
        document.querySelector('[data-setting="interviewer-accounts"]').hidden = !admin();
        if (['#collaborator-accounts', '#interviewer-accounts', '#feishu'].includes(location.hash)) {
            document.querySelectorAll('.settings-section, .settings-nav-item').forEach(node => node.classList.remove('active'));
            $('sec-interviewer-accounts').classList.add('active');
            document.querySelector('[data-setting="interviewer-accounts"]').classList.add('active');
            load();
        }
        window.lucide?.createIcons();
    });
    window.auraInterviewerAccounts = {load};
})();
