(() => {
    'use strict';
    const $ = id => document.getElementById(id);
    const query = new URLSearchParams(location.search);
    const invitation = new URLSearchParams(location.hash.slice(1));
    const token = invitation.get('token');
    let calendarAuthorized = false;
    const status = message => { $('activationStatus').textContent = message; };
    function showActivated(result) {
        $('activationTitle').textContent = '账号已激活';
        status(result.calendar_authorized ? '日历忙闲已授权' : '飞书账号已关联');
        if (result.user.role === 'Interviewer') $('activationEnter').href = 'interviews.html';
        $('activationEnter').hidden = false;
    }
    function enterWorkspace(user) {
        location.replace(user?.role === 'Interviewer' ? 'interviews.html' : 'index.html');
    }
    async function request(url, body) {
        const response = await fetch(url, {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(body || {}), signal: AbortSignal.timeout(30000),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '服务暂不可用，请稍后重试。');
        return data;
    }
    $('activationStart').onclick = async () => {
        $('activationStart').disabled = true;
        status('正在连接飞书授权...');
        try {
            const result = await request('/api/auth/feishu/activate', {token});
            const target = new URL(result.authorize_url);
            if (target.origin !== 'https://accounts.feishu.cn') throw new Error('授权地址无效，请联系管理员。');
            location.assign(target.href);
        } catch (error) {
            status(error.message || '连接失败，请重试。');
            $('activationStart').disabled = false;
        }
    };
    async function init() {
        if (invitation.get('activation') === 'account') {
            $('activationCalendar').hidden = true;
            $('activationAction').textContent = '通过飞书激活';
        }
        window.lucide?.createIcons();
        if (query.get('complete') === '1') {
            $('activationStart').hidden = true;
            $('activationPermissions').hidden = true;
            status('正在确认账号激活状态...');
            try {
                const result = await request('/api/auth/feishu/session');
                calendarAuthorized = Boolean(result.calendar_authorized);
                localStorage.setItem('aura_token', result.access_token);
                localStorage.setItem('aura_user', JSON.stringify(result.user));
                history.replaceState(null, '', location.pathname);
                if (result.password_setup_required) {
                    $('activationTitle').textContent = '设置登录密码';
                    status('飞书登录已启用。再设置登录密码，之后也可用工作邮箱和密码登录。');
                    $('passwordSetupForm').hidden = false;
                    $('activationPassword').focus();
                } else {
                    enterWorkspace(result.user);
                }
            } catch (error) {
                status(error.message || '登录确认失败，请通过飞书重新登录。');
                $('activationLogin').hidden = false;
            }
        } else if (query.has('error') || !token) {
            $('activationStart').hidden = true;
            $('activationTitle').textContent = query.has('error') ? '授权尚未完成' : '需要激活邀请';
            status(query.get('error') || '请从管理员发送的飞书激活通知进入。');
            $('activationLogin').hidden = false;
        }
    }
    $('passwordSetupForm').onsubmit = async event => {
        event.preventDefault();
        const password = $('activationPassword').value;
        if (password.length < 8) return status('密码至少需要 8 位。');
        if (password !== $('activationPasswordConfirm').value) return status('两次输入的密码不一致。');
        const button = $('passwordSetupForm').querySelector('button');
        button.disabled = true;
        status('正在安全保存密码...');
        try {
            const response = await fetch('/api/auth/password', {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + localStorage.getItem('aura_token')},
                body: JSON.stringify({password}),
                signal: AbortSignal.timeout(30000),
            });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(data.detail || '密码保存失败，请重试。');
            $('passwordSetupForm').hidden = true;
            enterWorkspace(JSON.parse(localStorage.getItem('aura_user') || '{}'));
        } catch (error) {
            status(error.message || '密码保存失败，请重试。');
        } finally {
            button.disabled = false;
        }
    };
    init();
})();
