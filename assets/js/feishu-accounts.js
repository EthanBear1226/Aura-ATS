(() => {
    'use strict';
    let directory = null;
    let loading = false;
    let busy = false;
    let selection = null;
    const $ = id => document.getElementById(id);
    const admin = () => ['Admin', 'SuperAdmin'].includes(JSON.parse(localStorage.getItem('aura_user') || '{}').role);

    async function request(url, options = {}) {
        const response = await fetch(url, {...options, signal: AbortSignal.timeout(20000)});
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(response.status === 404 ? '当前数据服务尚未部署飞书接口。' :
            typeof data.detail === 'string' ? data.detail : '飞书服务暂不可用。');
        return data;
    }

    function render() {
        const query = $('feishuSearch').value.trim().toLowerCase();
        $('feishuRows').replaceChildren();
        if (!directory) return;
        for (const person of directory.interviewers.filter(row =>
            `${row.name} ${row.email || ''}`.toLowerCase().includes(query))) {
            const tr = document.createElement('tr');
            const values = [person.name, person.email || '未绑定登录账号',
                person.status === 'bound' ? '已关联' : person.status === 'stale' ? '关联待重新确认' : '未关联'];
            values.forEach((value, index) => {
                const cell = document.createElement('td');
                cell.textContent = value;
                if (index === 2 && person.open_id) {
                    const small = document.createElement('span');
                    small.className = 'account-secondary';
                    small.textContent = person.open_id;
                    cell.append(small);
                }
                tr.append(cell);
            });
            const actions = document.createElement('td');
            const bind = document.createElement('button');
            bind.type = 'button';
            bind.className = 'btn';
            bind.textContent = person.status === 'bound' ? '重新核对' : '查找关联';
            bind.disabled = busy || !directory.configured || !person.user_id;
            bind.onclick = () => lookup(person);
            actions.append(bind);
            if (person.open_id) {
                const remove = document.createElement('button');
                remove.type = 'button';
                remove.className = 'btn';
                remove.textContent = '解除';
                remove.disabled = busy;
                remove.onclick = () => unbind(person);
                actions.append(remove);
            }
            tr.append(actions);
            $('feishuRows').append(tr);
        }
        if (!$('feishuRows').children.length) $('feishuStatus').textContent = '暂无匹配的面试官。';
    }

    async function load() {
        if (loading || busy) return;
        if (!admin()) {
            $('feishuStatus').textContent = '仅管理员可管理飞书关联。';
            return;
        }
        loading = true;
        directory = null;
        render();
        $('feishuConfig').replaceChildren();
        $('feishuRefresh').disabled = true;
        $('feishuStatus').textContent = '正在读取飞书关联...';
        try {
            directory = await request('/api/settings/feishu');
            const configs = [['企业应用', directory.configured ? '已配置' : '未配置'],
                ['邀约通知', directory.notifications_enabled ? '已启用' : '未启用'],
                ['日历忙闲', directory.calendar_enabled ? '已启用' : '未启用']];
            for (const [title, value] of configs) {
                const item = document.createElement('div');
                const dt = document.createElement('dt');
                const dd = document.createElement('dd');
                dt.textContent = title;
                dd.textContent = value;
                item.append(dt, dd);
                $('feishuConfig').append(item);
            }
            $('feishuStatus').textContent = '';
            render();
        } catch (error) {
            $('feishuStatus').textContent = error.message || '读取失败，请刷新重试。';
        } finally {
            loading = false;
            $('feishuRefresh').disabled = false;
        }
    }

    async function lookup(person) {
        if (busy) return;
        busy = true;
        render();
        $('feishuStatus').textContent = '正在按企业邮箱查找飞书成员...';
        try {
            const result = await request(`/api/settings/interviewers/${person.id}/feishu/lookup`, {method: 'POST'});
            selection = {person, result};
            $('feishuIdentity').textContent = `${person.name}\n${result.email}\n${result.open_id}`;
            $('feishuConfirm').checked = false;
            $('feishuDialogStatus').textContent = '';
            $('feishuDialog').showModal();
            $('feishuStatus').textContent = '';
        } catch (error) {
            $('feishuStatus').textContent = error.message || '查找失败，请重试。';
        } finally {
            busy = false;
            render();
        }
    }

    async function save(event) {
        event.preventDefault();
        if (busy || !selection || !$('feishuForm').reportValidity()) return;
        busy = true;
        const {person, result} = selection;
        $('feishuSave').disabled = $('feishuCancel').disabled = $('feishuConfirm').disabled = true;
        $('feishuDialogStatus').textContent = '正在校验并保存...';
        try {
            await request(`/api/settings/interviewers/${person.id}/feishu`, {
                method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(result)
            });
            $('feishuDialog').close();
            selection = null;
        } catch (error) {
            $('feishuDialogStatus').textContent = error.name === 'TimeoutError' || error.name === 'TypeError'
                ? '保存结果待确认，请关闭后刷新核对。' : error.message;
        } finally {
            busy = false;
            $('feishuSave').disabled = $('feishuCancel').disabled = $('feishuConfirm').disabled = false;
            await load();
        }
    }

    async function unbind(person) {
        if (busy || !window.confirm(`解除 ${person.name}（${person.email}）的飞书关联？`)) return;
        busy = true;
        render();
        let failure = '';
        try {
            await request(`/api/settings/interviewers/${person.id}/feishu`, {method: 'DELETE'});
        } catch (error) {
            failure = error.message || '解除结果待确认，请刷新核对。';
        } finally {
            busy = false;
            await load();
            if (failure) $('feishuStatus').textContent = failure;
        }
    }

    document.addEventListener('DOMContentLoaded', () => {
        $('feishuRefresh').onclick = load;
        $('feishuSearch').oninput = () => { $('feishuStatus').textContent = ''; render(); };
        $('feishuForm').onsubmit = save;
        $('feishuCancel').onclick = () => { if (!busy) $('feishuDialog').close(); };
        $('feishuDialog').addEventListener('cancel', event => { if (busy) event.preventDefault(); });
        document.querySelector('[data-setting="feishu"]').hidden = !admin();
        window.lucide?.createIcons();
    });
    window.auraFeishuAccounts = {load};
})();
