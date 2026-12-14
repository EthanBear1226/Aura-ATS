let allJobs = [];
let jobStatusFilter = '';
let jobsPage = 1;
let jobsLoading = false;
let jobsError = '';

document.addEventListener('DOMContentLoaded', () => {
    renderSidebar('jobs');
    renderHeader();
    document.querySelectorAll('[data-status]').forEach(button => {
        button.addEventListener('click', () => {
            jobStatusFilter = button.dataset.status;
            document.querySelectorAll('[data-status]').forEach(tab => {
                tab.setAttribute('aria-pressed', String(tab === button));
            });
            resetJobsPage();
        });
    });
    document.getElementById('jobSearch').addEventListener('input', resetJobsPage);
    ['jobDepartment', 'jobSort', 'jobPageSize'].forEach(id => {
        document.getElementById(id).addEventListener('change', resetJobsPage);
    });
    document.getElementById('refreshJobs').addEventListener('click', fetchJobs);
    document.getElementById('previousPage').addEventListener('click', () => changeJobsPage(-1));
    document.getElementById('nextPage').addEventListener('click', () => changeJobsPage(1));
    document.getElementById('jobsGrid').addEventListener('click', event => {
        const button = event.target.closest('[data-action]');
        if (!button) return;
        if (button.dataset.action === 'retry') return fetchJobs();
        if (button.dataset.action === 'clear') return clearJobFilters();
        const job = allJobs.find(item => String(item.id) === button.dataset.id);
        if (!job) return;
        if (button.dataset.action === 'status') toggleJobStatus(job.id, job.status, job.title);
        if (button.dataset.action === 'key-position') toggleKeyPosition(job);
        if (button.dataset.action === 'copy') copyApplyLink(job.id);
        if (button.dataset.action === 'preview') previewApplyLink(job.id);
    });
    refreshJobIcons();
    fetchJobs();
});

function refreshJobIcons() {
    if (window.lucide) lucide.createIcons();
}

function escapeJobText(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, char => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[char]));
}

async function fetchJobs() {
    if (jobsLoading) return;
    jobsLoading = true;
    const grid = document.getElementById('jobsGrid');
    const refresh = document.getElementById('refreshJobs');
    refresh.disabled = true;
    grid.setAttribute('aria-busy', 'true');
    try {
        const response = await fetch('/api/jobs', { cache: 'no-store' });
        const data = await response.json();
        if (!response.ok || !Array.isArray(data)) {
            throw new Error(typeof data.detail === 'string' ? data.detail : '职位列表加载失败，请稍后重试。');
        }
        allJobs = data;
        jobsError = '';
        updateJobDepartments();
        document.getElementById('jobsTotal').textContent = data.length;
        document.getElementById('countAll').textContent = data.length;
        document.getElementById('countActive').textContent = data.filter(job => job.status === '热招中').length;
        document.getElementById('countPaused').textContent = data.filter(job => job.status === '已停招').length;
        renderJobs();
    } catch (error) {
        jobsError = error.message || '网络连接异常，请稍后重试。';
        document.getElementById('jobsPagination').hidden = true;
        showJobsMessage('职位列表加载失败', jobsError, 'retry', '重新加载', 'cloud-off');
    } finally {
        grid.setAttribute('aria-busy', 'false');
        refresh.disabled = false;
        jobsLoading = false;
    }
}

async function updateJobDepartments() {
    const select = document.getElementById('jobDepartment');
    const current = select.value;
    const departments = [...new Set(allJobs.map(job => job.department || '综合部门'))].sort((a, b) => a.localeCompare(b, 'zh-CN'));
    select.replaceChildren(new Option('全部部门', ''));
    let paths = new Map();
    try {
        const response = await fetch('/api/settings/departments', {cache: 'no-store'});
        if (response.ok) {
            const rows = await response.json();
            const byId = new Map(rows.map(row => [Number(row.id), row]));
            const pathFor = (row, seen = new Set()) => {
                const id = Number(row.id);
                if (seen.has(id)) return row.name;
                const next = new Set(seen);
                next.add(id);
                const parent = byId.get(Number(row.parent_id));
                return parent ? `${pathFor(parent, next)} / ${row.name}` : row.name;
            };
            paths = new Map(rows.map(row => [row.name, pathFor(row)]));
        }
    } catch (_) {}
    departments.forEach(department => {
        const path = paths.get(department) || department;
        const depth = path.split(' / ').length - 1;
        const option = new Option(`${'　'.repeat(depth)}${depth ? '└ ' : ''}${path}`, department);
        option.title = path;
        select.add(option);
    });
    if (departments.includes(current)) select.value = current;
}

function filteredJobs() {
    const query = document.getElementById('jobSearch').value.trim().toLocaleLowerCase();
    const department = document.getElementById('jobDepartment').value;
    const direction = document.getElementById('jobSort').value === 'oldest' ? 1 : -1;
    return allJobs.filter(job => {
        const searchText = [job.title, job.department, job.location, job.hr_name].join(' ').toLocaleLowerCase();
        return (!jobStatusFilter || job.status === jobStatusFilter)
            && (!department || (job.department || '综合部门') === department)
            && (!query || searchText.includes(query));
    }).sort((a, b) => direction * ((Date.parse(a.created_at) || 0) - (Date.parse(b.created_at) || 0)
        || Number(a.id) - Number(b.id)));
}

function resetJobsPage() {
    jobsPage = 1;
    renderJobs();
}

function clearJobFilters() {
    jobStatusFilter = '';
    document.getElementById('jobSearch').value = '';
    document.getElementById('jobDepartment').value = '';
    document.querySelectorAll('[data-status]').forEach(button => {
        button.setAttribute('aria-pressed', String(button.dataset.status === ''));
    });
    resetJobsPage();
}

function changeJobsPage(delta) {
    jobsPage += delta;
    renderJobs();
    document.querySelector('.jobs-table').scrollIntoView({ block: 'start', behavior: 'smooth' });
}

function showJobsMessage(title, description, action, label, icon = 'briefcase-business') {
    const grid = document.getElementById('jobsGrid');
    grid.classList.add('is-empty');
    grid.innerHTML = `<div class="jobs-message" role="status">
        <i data-lucide="${icon}" aria-hidden="true"></i><h2>${escapeJobText(title)}</h2>
        ${description ? `<p>${escapeJobText(description)}</p>` : ''}
        ${action === 'create' ? '<a class="btn btn-primary" href="add-job.html">发布新职位</a>'
            : `<button type="button" class="btn" data-action="${action}">${label}</button>`}
    </div>`;
    refreshJobIcons();
}

function renderJobs() {
    const grid = document.getElementById('jobsGrid');
    if (jobsError) {
        document.getElementById('jobsPagination').hidden = true;
        showJobsMessage('职位列表加载失败', jobsError, 'retry', '重新加载', 'cloud-off');
        return;
    }
    const jobs = filteredJobs();
    const size = Number(document.getElementById('jobPageSize').value);
    const pageCount = Math.max(1, Math.ceil(jobs.length / size));
    jobsPage = Math.max(1, Math.min(jobsPage, pageCount));
    const start = (jobsPage - 1) * size;
    document.getElementById('jobsPagination').hidden = jobs.length === 0;
    document.getElementById('jobsRange').textContent = `共 ${jobs.length} 个职位，显示 ${start + 1}–${Math.min(start + size, jobs.length)}`;
    document.getElementById('jobsPageNumber').textContent = `${jobsPage} / ${pageCount}`;
    document.getElementById('previousPage').disabled = jobsPage === 1;
    document.getElementById('nextPage').disabled = jobsPage === pageCount;
    if (!jobs.length) {
        if (allJobs.length) showJobsMessage('没有符合条件的职位', '', 'clear', '清除筛选', 'search-x');
        else showJobsMessage('暂未发布任何招聘职位', '', 'create', '发布新职位');
        return;
    }
    grid.classList.remove('is-empty');
    const canMarkKey = (JSON.parse(localStorage.getItem('aura_user') || '{}').role || '') === 'SuperAdmin';
    grid.innerHTML = jobs.slice(start, start + size).map(job => {
        const title = escapeJobText(job.title || '未命名职位');
        const id = escapeJobText(job.id);
        const inactive = job.status === '已停招';
        const date = new Date(job.created_at);
        const createdDate = Number.isNaN(date.getTime()) ? '日期未提供' : date.toLocaleDateString('zh-CN');
        const salary = !job.salary_range ? '薪资面议' : job.salary_range === '面议'
            ? '面议' : `${job.salary_range}·${job.salary_months || 12}薪`;
        const editUrl = `add-job.html?job_id=${encodeURIComponent(job.id)}&mode=edit`;
        const keyLabel = job.is_key_position ? '<span class="job-key-label"><i data-lucide="star" aria-hidden="true"></i>关键职位</span>' : '';
        const metrics = [['new', '今日投递'], ['screened', '初筛过'], ['interviewing', '面试中'], ['offered', '发 Offer']];
        return `<article class="job-row" aria-label="${title}">
            <div class="job-info">
                <a class="job-title" href="${editUrl}">${title}</a>
                <div class="job-meta"><span>${escapeJobText(job.department || '综合部门')}</span><span>${escapeJobText(job.location || '全国')}</span>${keyLabel}</div>
                <div class="job-meta"><span>${escapeJobText(job.job_type || '全职')}</span><span>${escapeJobText(job.experience || '经验不限')}</span></div>
            </div>
            <div class="job-compensation"><div class="job-salary">${escapeJobText(salary)}</div><div class="job-secondary">招聘 ${escapeJobText(job.headcount == null ? 1 : job.headcount)} 人</div></div>
            <div class="job-metrics">${metrics.map(([key, label]) => `<div class="job-metric" aria-label="${label} ${escapeJobText(job.funnel?.[key] ?? 0)}"><strong>${escapeJobText(job.funnel?.[key] ?? 0)}</strong><span class="job-metric-label">${label}</span></div>`).join('')}</div>
            <div class="job-owner"><div class="job-owner-name">${escapeJobText(job.hr_name || '未指定')}</div><div class="job-secondary">${escapeJobText(createdDate)}</div></div>
            ${job.can_edit === false
                ? `<span class="job-status ${inactive ? 'inactive' : 'active'}">${escapeJobText(job.status || '状态未提供')}</span>`
                : `<button type="button" class="job-status ${inactive ? 'inactive' : 'active'}" data-action="status" data-id="${id}" title="${inactive ? '重新开启招募' : '停止招募'}" aria-label="${inactive ? '重新开启招募' : '停止招募'}：${title}">${escapeJobText(job.status || '状态未提供')}</button>`}
            <div class="job-actions">
                ${canMarkKey ? `<button type="button" class="jobs-icon-button ${job.is_key_position ? 'is-key-position' : ''}" data-action="key-position" data-id="${id}" title="${job.is_key_position ? '取消关键职位' : '标记为关键职位'}" aria-label="${job.is_key_position ? '取消关键职位' : '标记为关键职位'}：${title}" aria-pressed="${Boolean(job.is_key_position)}"><i data-lucide="star" aria-hidden="true"></i></button>` : ''}
                ${inactive ? '' : `<button type="button" class="jobs-icon-button" data-action="copy" data-id="${id}" title="复制投递链接" aria-label="复制投递链接：${title}"><i data-lucide="link" aria-hidden="true"></i></button>`}
                <button type="button" class="jobs-icon-button" data-action="preview" data-id="${id}" title="预览投递页" aria-label="预览投递页：${title}"><i data-lucide="external-link" aria-hidden="true"></i></button>
                ${job.can_edit === false ? '' : `<a class="jobs-icon-button" href="${editUrl}" title="编辑职位" aria-label="编辑职位：${title}"><i data-lucide="pencil" aria-hidden="true"></i></a>`}
            </div>
        </article>`;
    }).join('');
    refreshJobIcons();
}

async function toggleKeyPosition(job) {
    try {
        const response = await fetch(`/api/jobs/${job.id}/key-position`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ is_key_position: !job.is_key_position })
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || '关键职位标记更新失败');
        showToast(job.is_key_position ? '已取消关键职位标记' : '已标记为关键职位', 'success');
        await fetchJobs();
    } catch (error) {
        showToast(error.message || '关键职位标记更新失败', 'error');
    }
}

async function toggleJobStatus(jobId, currentStatus, jobTitle = '') {
    const isPausing = currentStatus === '热招中';
    const newStatus = isPausing ? '已停招' : '热招中';
    const doUpdate = async () => {
        try {
            const token = localStorage.getItem('aura_token') || localStorage.getItem('token') || '';
            const response = await fetch('/api/jobs/' + jobId, {
                method: 'PATCH',
                headers: {
                    'Content-Type': 'application/json',
                    ...(token ? { 'Authorization': `Bearer ${token}` } : {})
                },
                body: JSON.stringify({ status: newStatus })
            });
            if (response.ok) {
                showToast(`职位状态已成功变更为【${newStatus}】`, 'success');
                await fetchJobs();
            } else {
                const error = await response.json().catch(() => ({}));
                showToast(escapeJobText(error.detail || '状态更新失败'), 'error');
            }
        } catch (error) {
            showToast('网络连接异常，操作失败', 'error');
        }
    };
    showDangerConfirm({
        title: isPausing ? '确认停止招募该职位？' : '确认重新开启招募？',
        targetName: escapeJobText(jobTitle || `职位ID: ${jobId}`),
        description: isPausing
            ? '将职位状态切换为【已停招】后，外部公共求职投递页将暂停接收该职位的简历。'
            : '将职位状态恢复为【热招中】后，外部公共求职投递页将重新开放投递。',
        warning: isPausing
            ? '求职者将无法继续投递此职位；现有在途候选人流程不受影响。'
            : '该职位将重新对外展示并接收求职者简历投递。',
        confirmText: isPausing ? '确认停招' : '重新开启招募',
        theme: isPausing ? 'warning' : 'info',
        onConfirm: doUpdate
    });
}

function copyApplyLink(jobId) {
    const applyLink = `${window.location.origin}/portal.html?job_id=${encodeURIComponent(jobId)}`;
    if (!navigator.clipboard?.writeText) {
        showToast('请手动复制投递链接：' + applyLink, 'info');
        return;
    }
    navigator.clipboard.writeText(applyLink).then(() => {
        showToast('投递链接已复制到剪贴板！', 'success');
    }).catch(() => {
        showToast('复制失败，请手动复制：' + applyLink, 'error');
    });
}

function previewApplyLink(jobId) {
    window.open(`${window.location.origin}/portal.html?job_id=${encodeURIComponent(jobId)}`, '_blank', 'noopener');
}
