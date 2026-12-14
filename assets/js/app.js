// --- Global Fetch Interceptor for JWT Authentication ---
const originalFetch = window.fetch;
window.fetch = async function (url, options = {}) {
    options.headers = options.headers || {};
    const token = localStorage.getItem('aura_token');
    if (typeof url === 'string' && url.startsWith('/api/') &&
        (!options.method || options.method.toUpperCase() === 'GET')) {
        options.cache = 'no-store';
    }
    
    // 注入 JWT 令牌 (公开接口不强制注入)
    const isPublicAuth = url.includes('/api/auth/login') || 
                         url.includes('/api/auth/register') || 
                         url.includes('/api/auth/register-by-invite') || 
                         url.includes('/api/auth/invite/detail/') ||
                         url.includes('/api/public/') ||
                         url.includes('/api/health');
                         
    if (token && url.startsWith('/api/') && !isPublicAuth) {
        if (options.headers instanceof Headers) {
            options.headers.set('Authorization', `Bearer ${token}`);
        } else {
            options.headers['Authorization'] = `Bearer ${token}`;
        }
    }
    
    try {
        const response = await originalFetch(url, options);
        // 若后端返回 401 凭证失效，则自动退登并跳回登录页
        if (response.status === 401 && url.startsWith('/api/') && !isPublicAuth) {
            localStorage.removeItem('aura_token');
            localStorage.removeItem('aura_user');
            const path = window.location.pathname;
            if (!path.includes('login.html') && !path.includes('register.html') && !path.includes('portal.html')) {
                window.location.href = 'login.html';
            }
        }
        return response;
    } catch (error) {
        console.error("Fetch interceptor error:", error);
        throw error;
    }
};

function isTokenExpired(token) {
    if (!token) return true;
    try {
        const parts = token.split('.');
        if (parts.length !== 3) return true;
        const base64Url = parts[1];
        const base64 = base64Url.replace(/-/g, '+').replace(/_/g, '/');
        const jsonPayload = decodeURIComponent(atob(base64).split('').map(function(c) {
            return '%' + ('00' + c.charCodeAt(0).toString(16)).slice(-2);
        }).join(''));
        const payload = JSON.parse(jsonPayload);
        if (payload.exp && Date.now() >= payload.exp * 1000) {
            return true;
        }
        return false;
    } catch (e) {
        return true;
    }
}

function checkAuth() {
    const token = localStorage.getItem('aura_token');
    const user = localStorage.getItem('aura_user');
    const path = window.location.pathname;
    
    if (token && isTokenExpired(token)) {
        localStorage.removeItem('aura_token');
        localStorage.removeItem('aura_user');
        if (!path.includes('login.html') && !path.includes('register.html') && !path.includes('portal.html')) {
            window.location.href = 'login.html';
            return;
        }
    }
    
    if ((!token || !user) && !path.includes('login.html') && !path.includes('register.html') && !path.includes('portal.html')) {
        window.location.href = 'login.html';
    }
}

function renderSidebar(activeId) {
    const container = document.getElementById('sidebar-container');
    if (!container) return;

    const navItems = [
        { id: 'index', name: '工作台', icon: '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"><path d="M3 13h8V3H3v10zm0 8h8v-6H3v6zm10 0h8V11h-8v10zm0-18v6h8V3h-8z"/></svg>', link: 'index.html?v=19' },
        { id: 'interviewer-workbench', name: '我的面试', icon: '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"><path d="M19 3h-1V1h-2v2H8V1H6v2H5c-1.11 0-2 .9-2 2v14c0 1.1.89 2 2 2h14c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2zm-7 15l-4-4 1.41-1.41L12 15.17l5.59-5.59L19 11l-7 7z"/></svg>', link: 'interviewer-workbench.html?v=19' },
        { id: 'candidates', name: '候选人管理', icon: '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"><path d="M12 12c2.21 0 4-1.79 4-4s-1.79-4-4-4-4 1.79-4 4 1.79 4 4 4zm0 2c-2.67 0-8 1.34-8 4v2h16v-2c0-2.66-5.33-4-8-4z"/></svg>', link: 'candidates.html?v=19' },
        { id: 'interviews', name: '面试日程', icon: '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"><path d="M19 3h-1V1h-2v2H8V1H6v2H5c-1.11 0-1.99.9-1.99 2L3 19c0 1.1 0.89 2 2 2h14c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2zm0 16H5V8h14v11z"/></svg>', link: 'interviews.html?v=19' },
        { id: 'jobs', name: '职位管理', icon: '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"><path d="M20 6h-4V4c0-1.11-.89-2-2-2h-4c-1.11 0-2 .89-2 2v2H4c-1.11 0-1.99.89-1.99 2L2 19c0 1.11.89 2 2 2h16c1.11 0 2-.89 2-2V8c0-1.11-.89-2-2-2zm-6 0h-4V4h4v2z"/></svg>', link: 'jobs.html?v=19' },
        { id: 'talent-pool', name: '人才库', icon: '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"><path d="M4 6H2v14c0 1.1.9 2 2 2h14v-2H4V6zm16-4H8c-1.1 0-2 .9-2 2v12c0 1.1.9 2 2 2h12c1.1 0 2-.9 2-2V4c0-1.1-.9-2-2-2zm0 14H8V4h12v12z"/></svg>', link: 'talent-pool.html?v=19' },
        { id: 'recruitment-ops', name: '招聘运营', icon: '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"><path d="M3 3h8v8H3V3zm2 2v4h4V5H5zm8-2h8v5h-8V3zm2 2v1h4V5h-4zM3 13h8v8H3v-8zm2 2v4h4v-4H5zm8-1h2v2h-2v-2zm4 0h4v2h-4v-2zm-4 4h2v3h-2v-3zm4 0h4v3h-4v-3z"/></svg>', link: 'recruitment-ops.html' }
    ];

    const user = JSON.parse(localStorage.getItem('aura_user') || '{}');
    const role = user.role || 'HR';
    
    let filteredItems = [];
    if (role === 'Interviewer') {
        filteredItems = navItems.filter(item => item.id === 'interviews');
        filteredItems.forEach(item => {
            if (item.id === 'interviews') item.name = '我的日程';
        });
    } else if (role === 'HiringManager') {
        filteredItems = navItems.filter(item => item.id === 'index' || item.id === 'candidates' || item.id === 'jobs');
    } else {
        filteredItems = navItems.filter(item => item.id !== 'interviewer-workbench'
            && (item.id !== 'recruitment-ops' || role === 'SuperAdmin'));
        if (role === 'SuperAdmin' || role === 'Admin') {
            filteredItems.push({ id: 'settings', name: '系统设置', icon: '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"><path d="M19.14,12.94c0.04-0.3,0.06-0.61,0.06-0.94c0-0.32-0.02-0.64-0.06-0.94l2.03-1.58c0.18-0.14,0.23-0.41,0.12-0.61 l-1.92-3.32c-0.12-0.22-0.37-0.29-0.59-0.22l-2.39,0.96c-0.5-0.38-1.03-0.7-1.62-0.94L14.4,2.81c-0.04-0.24-0.24-0.41-0.48-0.41 h-3.84c-0.24,0-0.43,0.17-0.47,0.41L9.25,5.35C8.66,5.59,8.12,5.92,7.63,6.29L5.24,5.33c-0.22-0.08-0.47,0-0.59,0.22L2.73,8.87 C2.62,9.08,2.66,9.34,2.86,9.48l2.03,1.58C4.84,11.36,4.8,11.69,4.8,12s0.02,0.64,0.06,0.94l-2.03,1.58 c-0.18,0.14-0.23,0.41-0.12,0.61l1.92,3.32c0.12,0.22,0.37,0.29,0.59,0.22l2.39-0.96c0.5,0.38,1.03,0.7,1.62,0.94l0.36,2.54 c0.05,0.24,0.24,0.41,0.48,0.41h3.84c0.24,0,0.43-0.17,0.47-0.41l0.36-2.54c0.59-0.24,1.13-0.56,1.62-0.94l2.39,0.96c0.22,0.08,0.47,0,0.59-0.22l1.92-3.32c0.12-0.22,0.07-0.49-0.12-0.61L19.14,12.94z M12,15.6c-1.98,0-3.6-1.62-3.6-3.6 s1.62-3.6,3.6-3.6s3.6,1.62,3.6,3.6S13.98,15.6,12,15.6z"/></svg>', link: 'settings.html?v=19' });
        }
    }

    if (role === 'Interviewer' || role === 'HiringManager') {
        filteredItems.push({
            id: 'my-screening',
            name: '我的待筛选',
            icon: '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"><path d="M4 4h16v2H4zm0 5h16v2H4zm0 5h10v2H4zm0 5h10v2H4z"/></svg>',
            link: 'my-screening.html?v=1'
        });
    }

    let html = `
        <div class="sidebar-logo">
            <svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="var(--primary-color)"><path d="M12 2L2 22h20L12 2zm0 6l5.5 11h-11L12 8z"/></svg>
            <span class="nav-text">Aura</span>
        </div>
        <nav class="nav-menu">
    `;

    filteredItems.forEach(item => {
        const activeClass = item.id === activeId ? 'active' : '';
        const badge = item.id === 'my-screening' && role === 'Interviewer'
            ? '<span class="nav-item-dot" id="pending-screening-dot" aria-label="有未处理待筛选简历" style="position:absolute;top:8px;left:29px;width:8px;height:8px;border-radius:50%;background:#ff453a;box-shadow:0 0 0 2px #1c1c1e" hidden></span>'
            : '';
        html += `<a href="${item.link}" class="nav-item ${activeClass}" style="${item.id === 'my-screening' ? 'position:relative' : ''}">
                    ${item.icon}
                    <span class="nav-text">${item.name}</span>
                    ${badge}
                 </a>`;
    });

    html += `</nav>`;
    container.innerHTML = html;
    if (role === 'Interviewer') {
        authFetch('/api/interviewer/pending-screening/count')
            .then(response => response.ok ? response.json() : null)
            .then(data => {
                const dot = document.getElementById('pending-screening-dot');
                if (dot && data) dot.hidden = !(data.count > 0);
            })
            .catch(() => {});
    }
}

function renderHeader() {
    const container = document.getElementById('header-container');
    if (!container) return;

    let user = JSON.parse(localStorage.getItem('aura_user') || '{}');
    if (!user.role) {
        user.role = 'SuperAdmin'; // Default role
        user.name = '超级管理员';
        localStorage.setItem('aura_user', JSON.stringify(user));
    }
    
    container.innerHTML = `
        <div class="header-search">
            <input type="text" placeholder="搜索候选人、职位...">
        </div>
        <div class="header-actions">
            <div class="dropdown-container" style="position: relative; display: inline-block;">
                <button class="btn btn-primary" style="padding: 8px 16px;">+ 添加</button>
                <div class="dropdown-menu" style="position: absolute; top: 100%; right: 0; padding-top: 8px; width: 180px; display: none; flex-direction: column; z-index: 1000;">
                    <div style="background: var(--card-bg); border: 1px solid var(--border-color); border-radius: var(--radius-md); box-shadow: var(--shadow-md); padding: 8px; display: flex; flex-direction: column; gap: 4px;">
                        <a href="add-candidate.html" style="display: flex; align-items: center; gap: 10px; padding: 10px 12px; text-decoration: none; color: var(--text-primary); font-size: 14px; font-weight: 500; border-radius: var(--radius-sm); transition: var(--transition);" onmouseover="this.style.background='var(--bg-color)'" onmouseout="this.style.background='transparent'">
                            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color: var(--text-secondary);"><path d="M16 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"></path><circle cx="8.5" cy="7" r="4"></circle><line x1="20" y1="8" x2="20" y2="14"></line><line x1="23" y1="11" x2="17" y2="11"></line></svg>
                            添加候选人
                        </a>
                        <a href="add-job.html" style="display: flex; align-items: center; gap: 10px; padding: 10px 12px; text-decoration: none; color: var(--text-primary); font-size: 14px; font-weight: 500; border-radius: var(--radius-sm); transition: var(--transition);" onmouseover="this.style.background='var(--bg-color)'" onmouseout="this.style.background='transparent'">
                            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color: var(--text-secondary);"><rect x="2" y="7" width="20" height="14" rx="2" ry="2"></rect><path d="M16 21V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16"></path></svg>
                            发布新职位
                        </a>
                    </div>
                </div>
            </div>
            <div style="cursor:pointer; display:flex; align-items:center; gap:8px;" onclick="logout()">
                <div style="width:32px; height:32px; border-radius:16px; background:var(--primary-color); color:white; display:flex; align-items:center; justify-content:center; font-weight:bold;">
                    ${user.name ? user.name.charAt(0) : 'U'}
                </div>
                <span style="font-size:14px; font-weight:500;">${user.name || 'User'}</span>
            </div>
        </div>
    `;
}

function switchRole(role) {
    let name = '超级管理员';
    if (role === 'Recruiter') name = '招聘官 HRBP';
    if (role === 'HiringManager') name = '技术总监 (用人经理)';
    if (role === 'Interviewer') name = '前端架构师 (面试官)';
    if (role === 'Assistant') name = '招聘实习生 (助理)';
    
    localStorage.setItem('aura_user', JSON.stringify({ name: name, email: 'user@example.com', role: role }));
    window.location.reload();
}

function logout() {
    showConfirm('确定要退出登录吗？', () => {
        localStorage.removeItem('aura_user');
        window.location.href = 'login.html';
    });
}

// Global Notification (Toast)
function showToast(message, type = 'success') {
    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    
    let icon = '';
    if (type === 'success') {
        icon = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6L9 17l-5-5"/></svg>`;
    } else if (type === 'error') {
        icon = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>`;
    } else {
        icon = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>`;
    }
    
    toast.innerHTML = `<span style="display:flex;align-items:center;gap:8px;">${icon} ${message}</span>`;
    (document.querySelector('dialog[open]') || document.body).appendChild(toast);

    requestAnimationFrame(() => toast.classList.add('active'));

    setTimeout(() => {
        toast.classList.remove('active');
        setTimeout(() => toast.remove(), 300);
    }, 3000);
}

// Global Custom Confirm Modal
function showConfirm(message, onConfirm, onCancel = null) {
    const overlay = document.createElement('div');
    overlay.className = 'confirm-modal-overlay';
    
    const modal = document.createElement('div');
    modal.className = 'confirm-modal';
    
    modal.innerHTML = `
        <h3 style="margin-top:0; font-size:18px; color:var(--text-primary);">确认操作</h3>
        <p style="margin:16px 0 32px; font-size:14px; color:var(--text-secondary); line-height:1.5;">${message}</p>
        <div style="display:flex; justify-content:center; gap:12px;">
            <button class="btn" id="confirmCancelBtn" style="padding:8px 24px; flex:1;">取消</button>
            <button class="btn btn-primary" id="confirmOkBtn" style="padding:8px 24px; flex:1; background:#FF3B30; border-color:#FF3B30;">确认</button>
        </div>
    `;
    
    overlay.appendChild(modal);
    document.body.appendChild(overlay);
    
    requestAnimationFrame(() => {
        overlay.classList.add('active');
        modal.classList.add('active');
    });
    
    const close = () => {
        modal.classList.remove('active');
        overlay.classList.remove('active');
        setTimeout(() => overlay.remove(), 200);
    };

    document.getElementById('confirmCancelBtn').onclick = () => {
        close();
        if (onCancel) onCancel();
    };
    
    document.getElementById('confirmOkBtn').onclick = () => {
        close();
        if (onConfirm) onConfirm();
    };
}

// Global High-Risk / Danger Confirm Modal (企业级高风险操作二次确认)
function showDangerConfirm(options = {}) {
    const {
        title = '高风险操作确认',
        targetName = '',
        description = '此操作影响重大，请仔细核对并确认。',
        warning = '注意：该操作执行后将立即生效且不可撤销！',
        confirmText = '确认执行',
        cancelText = '取消',
        theme = 'danger', // 'danger' | 'warning' | 'info'
        onConfirm = null,
        onCancel = null
    } = options;

    const overlay = document.createElement('div');
    overlay.className = 'danger-modal-overlay';

    const iconSvg = theme === 'warning'
        ? `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>`
        : `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>`;

    overlay.innerHTML = `
        <div class="danger-modal-card">
            <div class="danger-header-group">
                <div class="danger-icon-box ${theme}">
                    ${iconSvg}
                </div>
                <div class="danger-title-wrap">
                    <h3>${title}</h3>
                    <p>${description}</p>
                </div>
            </div>
            ${targetName ? `<div class="danger-highlight-box">操作目标：<strong>${targetName}</strong></div>` : ''}
            ${warning ? `<div class="danger-warning-note">⚠️ ${warning}</div>` : ''}
            <div class="danger-action-footer">
                <button class="danger-btn-cancel" id="dangerModalCancelBtn">${cancelText}</button>
                <button class="danger-btn-confirm ${theme}" id="dangerModalConfirmBtn">${confirmText}</button>
            </div>
        </div>
    `;

    document.body.appendChild(overlay);
    requestAnimationFrame(() => overlay.classList.add('active'));

    const close = () => {
        overlay.classList.remove('active');
        setTimeout(() => overlay.remove(), 220);
    };

    document.getElementById('dangerModalCancelBtn').onclick = () => {
        close();
        if (onCancel) onCancel();
    };

    const confirmBtn = document.getElementById('dangerModalConfirmBtn');
    confirmBtn.onclick = async () => {
        if (onConfirm) {
            setBtnLoading(confirmBtn, true, '处理中...');
            try {
                await onConfirm();
            } finally {
                close();
            }
        } else {
            close();
        }
    };
}

// Global Button Loading State Manager (统一按钮异步加载态)
function setBtnLoading(btn, isLoading, loadingText = '') {
    if (!btn) return;
    if (isLoading) {
        if (!btn.dataset.originalHtml) {
            btn.dataset.originalHtml = btn.innerHTML;
        }
        btn.dataset.originalDisabled = btn.disabled ? 'true' : 'false';
        btn.disabled = true;
        btn.classList.add('btn-is-loading');
        const text = loadingText || '处理中...';
        btn.innerHTML = `<span class="aura-spinner"></span> <span>${text}</span>`;
    } else {
        if (btn.dataset.originalHtml) {
            btn.innerHTML = btn.dataset.originalHtml;
        }
        btn.disabled = btn.dataset.originalDisabled === 'true';
        btn.classList.remove('btn-is-loading');
    }
}

// Global Empty State Renderer (统一美观空状态)
function renderEmptyState(container, options = {}) {
    if (!container) return;
    const {
        title = '暂无相关数据',
        desc = '当前筛选条件下未查询到匹配记录，您可以尝试更换检索条件。',
        actionText = '',
        onAction = null
    } = options;

    container.innerHTML = `
        <div class="aura-empty-box">
            <div class="aura-empty-icon">
                <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                    <rect x="3" y="3" width="18" height="18" rx="2" ry="2"/>
                    <line x1="9" y1="9" x2="15" y2="9"/>
                    <line x1="9" y1="13" x2="15" y2="13"/>
                    <line x1="9" y1="17" x2="11" y2="17"/>
                </svg>
            </div>
            <div class="aura-empty-title">${title}</div>
            <div class="aura-empty-desc">${desc}</div>
            ${actionText ? `<button class="aura-empty-btn" id="auraEmptyActionBtn">${actionText}</button>` : ''}
        </div>
    `;

    if (actionText && onAction) {
        const btn = container.querySelector('#auraEmptyActionBtn');
        if (btn) btn.onclick = onAction;
    }
}

// Global Standard authFetch Wrapper (全局安全请求与401/403拦截)
async function authFetch(url, options = {}) {
    const token = localStorage.getItem('aura_token') || localStorage.getItem('token') || '';
    options.headers = options.headers || {};
    if (token) {
        options.headers['Authorization'] = `Bearer ${token}`;
    }
    try {
        const response = await fetch(url, options);
        if (response.status === 401) {
            console.warn('Authentication token expired or missing.');
            if (window.showToast) window.showToast('登录状态已失效，请重新登录', 'error');
            setTimeout(() => {
                window.location.href = 'login.html';
            }, 1500);
        } else if (response.status === 403) {
            console.warn('Permission denied for this operation.');
            if (window.showToast) window.showToast('当前账号角色无权执行此操作', 'error');
        }
        return response;
    } catch (e) {
        console.error('Fetch network error:', e);
        throw e;
    }
}

// Global Drawer Component
function renderScheduleDrawer() {
    if (document.getElementById('globalScheduleDrawerOverlay')) return;

    const drawerHTML = `
    <div class="drawer-overlay" id="globalScheduleDrawerOverlay" onclick="closeScheduleDrawer(event)"></div>
    <div class="drawer" id="globalScheduleDrawer">
        <div class="drawer-header">
            <h2 class="drawer-title">安排面试</h2>
            <button class="drawer-close" aria-label="关闭排期" onclick="closeScheduleDrawer()">
                <svg width="24" height="24" viewBox="0 0 24 24" fill="currentColor"><path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/></svg>
            </button>
        </div>
        <div class="drawer-body">
            <!-- Left Form Area -->
            <div class="drawer-form">
                <div class="form-group" style="margin-bottom: 24px;">
                    <label style="display:block; margin-bottom:8px; font-size:14px; font-weight:500;">候选人</label>
                    <select id="drawerCandidateSelect" class="form-control" style="width:100%; padding:12px; border:1px solid var(--border-color); border-radius:var(--radius-sm);" onchange="updateDrawerCandidateEmail()">
                        <option value="">请选择候选人...</option>
                    </select>
                </div>

                <div class="form-group" style="margin-bottom: 24px;">
                    <label style="display:block; margin-bottom:8px; font-size:14px; font-weight:500;">
                        候选人邮箱
                    </label>
                    <input type="email" id="drawerCandidateEmail" readonly placeholder="候选人邮箱自动填入" style="width:100%; padding:12px; border:1px solid var(--border-color); border-radius:var(--radius-sm); margin-bottom: 12px; background:var(--bg-color);">
                </div>

                <div class="form-group">
                    <label for="drawerInterviewType">面试形式</label>
                    <select class="form-control" id="drawerInterviewType" onchange="updateDrawerInterviewType()">
                        <option value="onsite">现场面试</option><option value="online">线上面试</option><option value="phone">电话面试</option>
                    </select>
                </div>

                <div class="drawer-date-row" style="display: flex; gap: 16px; margin-bottom: 24px;">
                    <div class="form-group" style="flex: 1;">
                        <label for="drawerInterviewDate">面试日期</label>
                        <input type="date" id="drawerInterviewDate" style="width:100%; padding:12px; border:1px solid var(--border-color); border-radius:var(--radius-sm);" onchange="loadDrawerAvailability()">
                    </div>
                    <div class="form-group" style="flex:1;">
                        <label for="drawerInterviewTime">开始时间</label>
                        <input type="time" id="drawerInterviewTime" step="900" value="09:00" oninput="updateAgendaSelection()">
                    </div>
                    <div class="form-group" style="flex:1;">
                        <label for="drawerDuration">时长（分钟）</label>
                        <input type="number" id="drawerDuration" list="durationMinutes" min="1" max="480" value="60" oninput="updateAgendaSelection()">
                        <datalist id="durationMinutes">${[15,30,45,60,90,120,150,180].map(n => '<option value="'+n+'">'+n+' 分钟</option>').join('')}</datalist>
                    </div>
                </div>
                    <div class="form-group">
                        <label style="display:block; margin-bottom:8px; font-size:14px; font-weight:500;">
                            面试官
                        </label>
                        <div class="interviewer-picker" id="drawerInterviewerPicker">
                            <input type="search" id="drawerInterviewerSearch" class="form-control" placeholder="输入姓名或邮箱选择面试官" autocomplete="off" aria-label="搜索面试官" aria-expanded="false" onfocus="setDrawerPickerOpen(true)" oninput="filterDrawerPeople()">
                            <div class="interviewer-picker-panel" id="drawerInterviewerPanel" hidden>
                                <section><div class="picker-heading">团队成员</div><div id="drawerInterviewerOptions" role="listbox" aria-label="面试官（可多选）" aria-multiselectable="true">加载中...</div></section>
                                <section><div class="picker-heading">已选择 <span id="drawerSelectedCount">0</span></div><div id="drawerInterviewerChips" aria-live="polite"></div></section>
                            </div>
                        </div>
                        <div id="drawerInterviewerSummary" class="picker-summary"></div>
                        <input type="hidden" id="drawerInterviewerSelect">
                    </div>

                <div class="form-group" id="drawerOnsiteLocationGroup">
                    <label for="drawerLocation">面试地点</label>
                    <select id="drawerLocation" class="form-control"><option value="">选择面试地点</option></select>
                </div>
                <div class="form-group" id="drawerOnlineMeetingGroup" hidden>
                    <label for="drawerMeetingLink">飞书线上会议</label>
                    <input id="drawerMeetingLink" readonly placeholder="确认安排后自动创建日程并生成会议链接">
                    <small id="drawerMeetingStatus" role="status">将使用面试官授权的飞书账号创建日程。</small>
                </div>
                <div class="form-group" id="drawerPhoneInfoGroup" hidden>
                    <label>电话面试</label>
                    <p class="muted" style="margin:0;">无需额外地点或会议链接设置。</p>
                </div>
            </div>

            <!-- Right Sidebar Area -->
            <div class="drawer-sidebar">
                <div class="agenda-heading"><strong>面试官日历</strong><small>GMT+8</small></div>
                <div class="agenda-nav">
                    <button type="button" class="btn" title="前一天" aria-label="前一天" onclick="moveAgendaDate(-1)">‹</button>
                    <strong id="agendaDate"></strong>
                    <button type="button" class="btn" title="后一天" aria-label="后一天" onclick="moveAgendaDate(1)">›</button>
                    <button type="button" class="btn" onclick="moveAgendaDate(0)">今天</button>
                </div>
                <p id="drawerAvailabilityStatus" class="agenda-status" role="status"></p>

                <div class="agenda-legend"><span class="agenda-free">空闲</span><span class="agenda-busy">占用</span><span class="agenda-unknown">未确认</span></div>
                <div id="drawerAvailabilityBlocks" style="flex: 1; overflow: auto;">
                    <div style="border: 1px dashed var(--border-color); border-radius: var(--radius-sm); height: 80px; display: flex; align-items: center; justify-content: center; color: #C7C7CC; font-size: 13px; text-align: center; padding: 20px;">
                        暂无数据<br>等待条件选择
                    </div>
                </div>
                
            </div>
        </div>
        <div class="drawer-footer">
            <span id="agendaSelection" role="status"></span>
            <button class="btn" style="padding: 10px 24px;" onclick="closeScheduleDrawer()">取消</button>
            <button class="btn btn-primary" id="drawerSubmitBtn" style="padding: 10px 24px;" onclick="submitDrawerSchedule()">确认安排</button>
        </div>
    </div>
    `;
    document.body.insertAdjacentHTML('beforeend', drawerHTML);
}

let currentDrawerCandidateId = null;
let currentDrawerCandidateJob = null;
let drawerAvailabilityRequest = 0;
let drawerBookingPending = false;
let drawerInterviewerDirectory = [];
let drawerSelectedInterviewers = [];

async function loadDrawerPeople() {
    const options = document.getElementById('drawerInterviewerOptions');
    try {
        const response = await fetch('/api/calendar/interviewers');
        if (!response.ok) throw new Error('加载失败');
        const people = await response.json();
        if (!options.isConnected) return;
        drawerInterviewerDirectory = people;
        drawerSelectedInterviewers = [];
        renderDrawerPeople();
        if (!people.length) options.textContent = '暂无面试官，请管理员先配置。';
    } catch (_) {
        if (options.isConnected) {
            options.textContent = '面试官加载失败。';
            const retry = document.createElement('button');
            retry.type = 'button';
            retry.className = 'btn';
            retry.textContent = '重试';
            retry.onclick = loadDrawerPeople;
            options.append(retry);
        }
    }
    const select = document.getElementById('drawerCandidateSelect');
    if (!select || select.disabled) return;
    try {
        const response = await fetch('/api/candidates');
        if (!response.ok) throw new Error('加载失败');
        const people = await response.json();
        if (!select.isConnected) return;
        select.replaceChildren(new Option('请选择候选人...', ''));
        people.filter(person => !['已淘汰', '已归档', '淘汰', '归档'].includes(person.stage)).forEach(person => {
            const option = new Option(`${person.name} - ${person.job || '候选人'}`, person.id);
            option.dataset.email = person.email || '';
            option.dataset.job = person.job || '';
            select.add(option);
        });
    } catch (_) {
        if (select.isConnected) select.replaceChildren(new Option('候选人加载失败，请关闭后重试', ''));
    }
}

function renderDrawerPeople() {
    const options = document.getElementById('drawerInterviewerOptions');
    if (!options?.isConnected) return;
    const query = document.getElementById('drawerInterviewerSearch').value.trim().toLocaleLowerCase();
    options.replaceChildren();
    const visible = drawerInterviewerDirectory.filter(person =>
        `${person.name} ${person.email || ''} ${person.department || ''}`.toLocaleLowerCase().includes(query));
    visible.forEach(person => {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'picker-person';
            const avatar = document.createElement('span');
            avatar.className = 'picker-avatar';
            avatar.textContent = person.name.slice(0, 1);
            const info = document.createElement('span');
            info.className = 'picker-person-info';
            const name = document.createElement('strong');
            name.textContent = person.name;
            const detail = document.createElement('small');
            detail.textContent = [person.email, person.department, person.calendar_linked === false ? '飞书日历未绑定' : ''].filter(Boolean).join(' · ');
            const mark = document.createElement('span');
            mark.textContent = drawerSelectedInterviewers.some(item => item.id === person.id) ? '✓' : '';
            info.append(name, detail);
            button.append(avatar, info, mark);
            button.setAttribute('role', 'option');
            button.setAttribute('aria-selected', String(drawerSelectedInterviewers.some(item => item.id === person.id)));
            button.addEventListener('click', () => {
                if (drawerBookingPending) return;
                const index = drawerSelectedInterviewers.findIndex(item => item.id === person.id);
                if (index >= 0) drawerSelectedInterviewers.splice(index, 1);
                else if (drawerSelectedInterviewers.length < 20) drawerSelectedInterviewers.push(person);
                else {
                    if (window.showToast) window.showToast('一场面试最多选择 20 位面试官', 'warning');
                    return;
                }
                renderDrawerPeople();
                renderDrawerInterviewerChips();
                loadDrawerAvailability();
            });
            options.append(button);
        });
    if (!visible.length) options.textContent = '没有匹配的面试官';
}

function filterDrawerPeople() {
    setDrawerPickerOpen(true);
    renderDrawerPeople();
}

function setDrawerPickerOpen(open) {
    const panel = document.getElementById('drawerInterviewerPanel');
    const input = document.getElementById('drawerInterviewerSearch');
    if (!panel || !input) return;
    panel.hidden = !open;
    input.setAttribute('aria-expanded', String(open));
}

function renderDrawerInterviewerChips() {
    const chips = document.getElementById('drawerInterviewerChips');
    const field = document.getElementById('drawerInterviewerSelect');
    const summary = document.getElementById('drawerInterviewerSummary');
    if (!chips || !field) return;
    chips.replaceChildren();
    summary.replaceChildren();
    if (drawerSelectedInterviewers.length) {
        const count = document.createElement('strong');
        count.textContent = `已选 ${drawerSelectedInterviewers.length} 位`;
        summary.append(count);
    }
    drawerSelectedInterviewers.forEach(person => {
        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'picker-selected';
        chip.textContent = `${person.name} ×`;
        chip.setAttribute('aria-label', `移除面试官 ${person.name}`);
        const remove = () => {
            if (drawerBookingPending) return;
            drawerSelectedInterviewers = drawerSelectedInterviewers.filter(item => item.id !== person.id);
            renderDrawerPeople();
            renderDrawerInterviewerChips();
            loadDrawerAvailability();
        };
        chip.onclick = remove;
        chips.append(chip);
        const visibleChip = chip.cloneNode(true);
        visibleChip.onclick = remove;
        visibleChip.className = 'picker-summary-chip';
        summary.append(visibleChip);
    });
    document.getElementById('drawerSelectedCount').textContent = drawerSelectedInterviewers.length;
    field.value = drawerSelectedInterviewers.map(person => person.id).join(',');
    field.dataset.name = drawerSelectedInterviewers.map(person => person.name).join('、');
}

document.addEventListener('click', event => {
    if (!event.target.closest?.('#drawerInterviewerPicker')) setDrawerPickerOpen(false);
});
document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && document.getElementById('drawerInterviewerPanel')?.hidden === false) {
        event.preventDefault();
        event.stopPropagation();
        setDrawerPickerOpen(false);
        document.getElementById('drawerInterviewerSearch')?.focus();
    }
}, true);

function openScheduleDrawer(candidateName = '', candidateEmail = '', candidateJob = '', candidateId = null) {
    if (drawerBookingPending) return;
    drawerAvailabilityRequest++;
    drawerSelectedInterviewers = [];
    document.getElementById('globalScheduleDrawerOverlay')?.remove();
    document.getElementById('globalScheduleDrawer')?.remove();
    currentDrawerCandidateId = candidateId;
    currentDrawerCandidateJob = candidateJob;
    // 按需挂载单例抽屉
    renderScheduleDrawer();
    const overlay = document.getElementById('globalScheduleDrawerOverlay');
    const drawer = document.getElementById('globalScheduleDrawer');
    if (!overlay || !drawer) return;
    
    const select = document.getElementById('drawerCandidateSelect');
    const emailInput = document.getElementById('drawerCandidateEmail');
    
    if (candidateName || candidateEmail) {
        let optionExists = false;
        for(let i=0; i<select.options.length; i++) {
            if(select.options[i].text.includes(candidateName || candidateEmail)) {
                select.selectedIndex = i;
                optionExists = true;
                break;
            }
        }
        if(!optionExists) {
            const label = candidateName ? `${candidateName} - ${candidateJob || '候选人'}` : `${candidateEmail} (候选人)`;
            const val = candidateEmail || candidateName;
            const newOption = new Option(label, val);
            select.add(newOption);
            select.selectedIndex = select.options.length - 1;
        }
        select.disabled = true; // 锁定选择，防止误触
        emailInput.value = candidateEmail || '';
    } else {
        select.disabled = false; // 允许选择
        select.selectedIndex = 0;
        emailInput.value = '';
    }

    loadDrawerPeople();
    loadDrawerLocations();
    document.getElementById('drawerMeetingLink').value = '';
    document.getElementById('drawerMeetingStatus').textContent = '确认安排时创建招聘日历日程。';
    document.getElementById('drawerInterviewType').value = 'onsite';
    updateDrawerInterviewType();
    moveAgendaDate(0);

    // 稍微延迟一帧触发CSS动画
    requestAnimationFrame(() => {
        overlay.classList.add('active');
        drawer.classList.add('active');
    });
}

function closeScheduleDrawer(e) {
    if (drawerBookingPending) return;
    if (e && e.target && e.target.id !== 'globalScheduleDrawerOverlay' && !e.target.closest('.drawer-close') && e.target.tagName !== 'BUTTON') return;
    const overlay = document.getElementById('globalScheduleDrawerOverlay');
    const drawer = document.getElementById('globalScheduleDrawer');
    if (overlay) overlay.classList.remove('active');
    if (drawer) drawer.classList.remove('active');
    drawer?.closest('dialog[open]')?.close();
    drawerAvailabilityRequest++;
    setTimeout(() => {
        if (overlay && overlay.parentNode) overlay.parentNode.removeChild(overlay);
        if (drawer && drawer.parentNode) drawer.parentNode.removeChild(drawer);
    }, 250);
}

function updateDrawerCandidateEmail() {
    const selectElement = document.getElementById('drawerCandidateSelect');
    const emailInput = document.getElementById('drawerCandidateEmail');
    const option = selectElement.selectedOptions[0];
    emailInput.value = option?.dataset.email || '';
    currentDrawerCandidateId = selectElement.value ? Number(selectElement.value) : null;
    currentDrawerCandidateJob = option?.dataset.job || '';
}

function updateDrawerInterviewType() {
    const type = document.getElementById('drawerInterviewType').value;
    document.getElementById('drawerOnsiteLocationGroup').hidden = type !== 'onsite';
    document.getElementById('drawerOnlineMeetingGroup').hidden = type !== 'online';
    document.getElementById('drawerPhoneInfoGroup').hidden = type !== 'phone';
}

async function loadDrawerLocations() {
    const select = document.getElementById('drawerLocation');
    if (!select) return;
    try {
        const response = await fetch('/api/settings/locations');
        if (!response.ok) throw new Error('地点加载失败');
        const locations = await response.json();
        if (!select.isConnected) return;
        select.replaceChildren(new Option('选择面试地点', ''));
        locations.filter(location => location.type !== '线上').forEach(location => {
            select.add(new Option(location.name, location.name));
        });
    } catch (_) {
        if (select.isConnected) select.replaceChildren(new Option('面试地点加载失败，请稍后重试', ''));
    }
}

function moveAgendaDate(offset) {
    const field = document.getElementById('drawerInterviewDate');
    const today = new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai'}).format(new Date());
    field.value = offset ? field.value || today : today;
    if (offset > 0) field.stepUp();
    if (offset < 0) field.stepDown();
    loadDrawerAvailability();
}

async function loadDrawerAvailability() {
    const requestId = ++drawerAvailabilityRequest;
    const date = document.getElementById('drawerInterviewDate').value;
    const interviewerIds = drawerSelectedInterviewers.map(person => person.id);
    const statusText = document.getElementById('drawerAvailabilityStatus');
    const container = document.getElementById('drawerAvailabilityBlocks');
    document.getElementById('agendaDate').textContent = date || '选择日期';
    document.getElementById('agendaSelection').textContent = '';
    container.replaceChildren();
    if (!date || !interviewerIds.length) {
        statusText.textContent = '请选择日期与至少一位面试官以查询档期。';
        return;
    }
    statusText.textContent = '正在检查档期...';
    
    try {
        const query = new URLSearchParams({date, slot_minutes: '30'});
        interviewerIds.forEach(id => query.append('interviewer_ids', id));
        const response = await fetch(`/api/calendar/freebusy/batch?${query}`);
        if (!response.ok) throw new Error("Failed to fetch slots");
        const data = await response.json();
        if (requestId !== drawerAvailabilityRequest || !container.isConnected) return;
        const calendars = data.interviewers || [];
        if (calendars.length !== interviewerIds.length ||
            calendars.some(calendar => calendar.slots?.length !== 48)) throw new Error('Incomplete calendars');
        const grid = document.createElement('div');
        grid.className = 'agenda-grid';
        grid.style.setProperty('--people', calendars.length);
        statusText.textContent = calendars
            .filter(calendar => calendar.external_status !== 'connected')
            .map(calendar => `${calendar.interviewer_name}：${calendar.message}`)
            .join('；');
        const heading = document.createElement('div');
        heading.className = 'agenda-grid-row agenda-grid-heading';
        const timeHeading = document.createElement('strong');
        timeHeading.textContent = '时间';
        heading.append(timeHeading);
        calendars.forEach(calendar => {
            const name = document.createElement('strong');
            name.textContent = calendar.interviewer_name;
            name.title = calendar.interviewer_name;
            heading.append(name);
        });
        grid.append(heading);
        calendars[0].slots.forEach((slot, index) => {
            const row = document.createElement('div');
            row.className = 'agenda-grid-row';
            row.dataset.minute = String(index * 30);
            if (slot.time.endsWith(':00')) row.classList.add('agenda-hour');
            const time = document.createElement('time');
            time.textContent = slot.time;
            row.append(time);
            calendars.forEach(calendar => {
                const state = document.createElement('span');
                const cell = calendar.slots[index];
                state.title = `${calendar.interviewer_name} ${slot.time} ${cell?.label || '未返回'}`;
                state.setAttribute('aria-label', state.title);
                const busy = cell?.local_busy || cell?.external_busy;
                state.className = `agenda-cell ${busy ? 'agenda-busy' : cell?.isFree && calendar.external_status === 'connected' ? 'agenda-free' : 'agenda-unknown'}`;
                row.append(state);
            });
            grid.append(row);
        });
        container.append(grid);
        updateAgendaSelection();
    } catch(e) {
        if (requestId !== drawerAvailabilityRequest || !container.isConnected) return;
        statusText.textContent = '获取档期失败，尚未确认空闲时间。';
        const retry = document.createElement('button');
        retry.type = 'button';
        retry.className = 'btn';
        retry.textContent = '重试查询';
        retry.onclick = loadDrawerAvailability;
        container.replaceChildren(retry);
    }
}

function updateAgendaSelection() {
    const date = document.getElementById('drawerInterviewDate')?.value;
    const start = document.getElementById('drawerInterviewTime')?.value;
    const duration = Number(document.getElementById('drawerDuration')?.value || 0);
    const status = document.getElementById('drawerAvailabilityStatus');
    const rows = [...document.querySelectorAll('#drawerAvailabilityBlocks .agenda-grid-row[data-minute]')];
    rows.forEach(row => row.classList.remove('agenda-selected'));
    if (!date || !start || !duration) return;
    const [hours, minutes] = start.split(':').map(Number);
    const startMinute = hours * 60 + minutes;
    const endMinute = startMinute + duration;
    rows.forEach(row => {
        const minute = Number(row.dataset.minute);
        row.classList.toggle('agenda-selected', minute < endMinute && minute + 30 > startMinute);
        row.style.setProperty('--preview-start', Math.max(0, (startMinute - minute) / 30 * 100) + '%');
        row.style.setProperty('--preview-end', Math.max(0, (minute + 30 - endMinute) / 30 * 100) + '%');
    });
    const endLabel = `${String(Math.floor((endMinute % 1440) / 60)).padStart(2, '0')}:${String(endMinute % 60).padStart(2, '0')}`;
    const crossesDay = endMinute > 1440;
    const selection = document.getElementById('agendaSelection');
    if (selection) selection.textContent = crossesDay ? '面试时段不能跨越次日' : `${date}　${start}–${endLabel}`;
    const overlapsBusy = rows.some(row => {
        const minute = Number(row.dataset.minute);
        if (minute >= endMinute || minute + 30 <= startMinute) return false;
        return [...row.querySelectorAll('.agenda-cell')].some(cell => cell.classList.contains('agenda-busy'));
    });
    if (overlapsBusy && selection) selection.textContent += ' · 涉及占用时段';
    rows.find(row => row.classList.contains('agenda-selected'))?.scrollIntoView({block:'nearest'});
}

async function submitDrawerSchedule() {
    if (drawerBookingPending) return;
    const date = document.getElementById('drawerInterviewDate').value;
    const time = document.getElementById('drawerInterviewTime').value;
    const duration = Number(document.getElementById('drawerDuration').value);
    const interviewType = document.getElementById('drawerInterviewType').value;
    const interviewerIds = drawerSelectedInterviewers.map(person => person.id);
    const locationSelect = document.getElementById('drawerLocation');
    const location = interviewType === 'onsite' ? locationSelect.value.trim()
        : interviewType === 'online' ? '飞书线上面试（创建中）' : '电话面试';
    if (!date || !time || !Number.isInteger(duration) || duration < 1 || duration > 480 || !interviewerIds.length || !currentDrawerCandidateId ||
        (interviewType === 'onsite' && !location)) {
        if(window.showToast) window.showToast("请填写日期、开始时间、时长，选择面试官和面试地点", "error");
        return;
    }
    const [hours, minutes] = time.split(':').map(Number);
    const endMinutes = hours * 60 + minutes + duration;
    if (endMinutes > 1440) {
        if(window.showToast) window.showToast("面试结束时间不能跨到次日", "error");
        return;
    }
    const start_time = `${date}T${time}:00`;
    const end_time = new Date(Date.parse(start_time + 'Z') + duration * 60000).toISOString().slice(0, 19);

    const btn = document.getElementById('drawerSubmitBtn');
    const originalText = btn.innerText;
    btn.innerText = "安排中...";
    btn.disabled = true;
    drawerBookingPending = true;
    const controls = [...document.querySelectorAll('#globalScheduleDrawer input, #globalScheduleDrawer select, #globalScheduleDrawer textarea, #globalScheduleDrawer button')];
    const disabledStates = controls.map(control => control.disabled);
    controls.forEach(control => control.disabled = true);
    
    try {
        const payload = {
            candidate_id: currentDrawerCandidateId,
            interviewer_ids: interviewerIds,
            job_title: currentDrawerCandidateJob || '未知',
            start_time: start_time,
            end_time: end_time,
            location,
            interview_type: interviewType,
        };

        const response = await fetch('/api/interviews/bulk', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        
        if (response.ok) {
            const saved = await response.json();
            const notices = saved.map(item => item.feishu_notification).filter(Boolean);
            const sent = notices.filter(item => item.status === 'sent').length;
            const meetingCreated = saved.some(item => item.feishu_event_id);
            const message = `面试已保存，已安排 ${saved.length} 位面试官；${interviewType === 'online' ? (meetingCreated ? '飞书会议已创建；' : '飞书会议未能确认创建，请查看面试记录；') : ''}飞书通知已发送 ${sent} 份。`;
            drawerBookingPending = false;
            if (interviewType === 'online' && saved[0]?.meeting_url) {
                document.getElementById('drawerMeetingLink').value = saved[0].meeting_url;
                document.getElementById('drawerMeetingStatus').textContent = '飞书日程已创建';
                btn.dataset.saved = 'true';
            } else closeScheduleDrawer();
            if(window.showToast) window.showToast(message, sent < saved.length ? "warning" : "success");
            window.dispatchEvent(new CustomEvent('interview-scheduled', { detail: saved }));
        } else {
            const data = await response.json();
            if(window.showToast) window.showToast(`安排失败: ${data.detail || '未知错误'}`, "error");
            if (response.status === 409 || response.status === 503) await loadDrawerAvailability();
        }
    } catch(e) {
        console.error(e);
        if(window.showToast) window.showToast("保存结果待确认，请先刷新面试列表核对，避免重复安排。", "error");
    } finally {
        drawerBookingPending = false;
        controls.forEach((control, index) => control.disabled = disabledStates[index]);
        btn.innerText = btn.dataset.saved ? '完成' : originalText;
        if (btn.dataset.saved) {
            controls.filter(control => control.closest('.drawer-form') && control.id !== 'drawerMeetingLink').forEach(control => control.disabled = true);
            btn.onclick = () => closeScheduleDrawer();
        }
        btn.disabled = false;
    }
}


document.addEventListener("DOMContentLoaded", () => {
    checkAuth();
});

// Run auth check automatically on script load
checkAuth();
