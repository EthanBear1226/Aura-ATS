(() => {
    'use strict';
    let busy = false;
    let state = null;
    const id = new URLSearchParams(location.search).get('id');
    const url = `/api/interviews/${encodeURIComponent(id || '')}/feishu-notification`;
    const $ = name => document.getElementById(name);
    const canManage = () => ['Admin', 'SuperAdmin', 'Recruiter', 'HiringManager']
        .includes(JSON.parse(localStorage.getItem('aura_user') || '{}').role);

    async function load(send = false) {
        if (busy || !id) return;
        if (send && !window.confirm(state?.status === 'unknown'
            ? '请先核对面试官的飞书消息。确认尚未收到并使用原消息编号重试？'
            : '确认向该面试官的已关联飞书账号推送本场面试邀约？')) return;
        busy = true;
        $('feishuNoticeRetry').disabled = $('feishuNoticeRefresh').disabled = true;
        $('feishuNotice').textContent = send ? '正在推送邀约...' : '正在查询推送状态...';
        try {
            const response = await fetch(url + (send ? '/retry' : ''), {
                method: send ? 'POST' : 'GET', signal: AbortSignal.timeout(30000)
            });
            if (!response.ok) throw new Error(response.status === 404 ? '当前数据服务尚未部署飞书接口。' : '推送状态查询失败。');
            state = await response.json();
            $('feishuNotice').textContent = state.message;
            $('feishuNoticeRetry').hidden = !state.can_retry || !canManage();
        } catch (error) {
            state = null;
            $('feishuNoticeRetry').hidden = true;
            $('feishuNotice').textContent = send ? '发送结果待确认，请刷新状态并核对飞书消息。' :
                (error.message || '查询失败，请刷新重试。');
        } finally {
            busy = false;
            $('feishuNoticeRetry').disabled = $('feishuNoticeRefresh').disabled = false;
        }
    }
    document.addEventListener('DOMContentLoaded', () => {
        $('feishuNoticeRefresh').onclick = () => load();
        $('feishuNoticeRetry').onclick = () => load(true);
        window.lucide?.createIcons();
        load();
    });
})();
