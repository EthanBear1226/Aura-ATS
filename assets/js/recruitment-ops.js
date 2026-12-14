document.addEventListener('DOMContentLoaded', () => {
    renderSidebar('recruitment-ops');
    renderHeader();
    const end = new Date();
    const start = new Date(end);
    start.setDate(start.getDate() - 29);
    document.getElementById('startDate').value = toDateInput(start);
    document.getElementById('endDate').value = toDateInput(end);
    document.getElementById('applyPeriod').addEventListener('click', loadRecruitmentOps);
    document.getElementById('refreshOps').addEventListener('click', loadRecruitmentOps);
    loadRecruitmentOps();
});

function toDateInput(date) {
    const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
    return local.toISOString().slice(0, 10);
}

function escapeOps(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, char => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[char]));
}

function formatOpsDate(value) {
    if (!value) return '未记录';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? '未记录' : date.toLocaleDateString('zh-CN');
}

async function loadRecruitmentOps() {
    const button = document.getElementById('refreshOps');
    const error = document.getElementById('opsError');
    const start = document.getElementById('startDate').value;
    const end = document.getElementById('endDate').value;
    if (!start || !end || start > end) {
        error.textContent = '请选择有效的统计周期，开始日期不能晚于结束日期。';
        error.hidden = false;
        return;
    }
    error.hidden = true;
    button.disabled = true;
    document.getElementById('opsMetrics').setAttribute('aria-busy', 'true');
    try {
        const query = new URLSearchParams({ start_date: start, end_date: end });
        const response = await fetch(`/api/recruitment-ops?${query}`);
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || '招聘运营数据加载失败');
        renderOps(data);
    } catch (exception) {
        error.textContent = exception.message || '招聘运营数据加载失败，请重试。';
        error.hidden = false;
    } finally {
        button.disabled = false;
        document.getElementById('opsMetrics').setAttribute('aria-busy', 'false');
        if (window.lucide) lucide.createIcons();
    }
}

function renderOps(data) {
    const summary = data.summary || {};
    const metrics = [
        ['在招职位', summary.active_jobs, '当前状态为热招中', ''],
        ['关键职位', summary.key_jobs, '已标记且仍在招', 'key'],
        ['新增简历', summary.new_candidates, `${data.period.start_date} 至 ${data.period.end_date}`, ''],
        ['流程推进候选人', summary.progressed_candidates, '周期内发生阶段流转', ''],
        ['实际入职', summary.hires, '周期内进入入职阶段', ''],
        ['阶段超期', summary.overdue_candidates, '当前阶段停留超过 7 天', 'alert'],
    ];
    document.getElementById('opsMetrics').innerHTML = metrics.map(([label, value, note, style]) => `
        <div class="ops-metric ${style}"><span class="ops-metric-label">${label}</span>
            <strong class="ops-metric-value">${Number(value || 0)}</strong><span class="ops-metric-note">${escapeOps(note)}</span></div>`).join('');
    document.getElementById('activeCandidateCount').textContent = `在招流程 ${Number(summary.active_candidates || 0)} 人`;

    const stages = data.pipeline || [];
    const maxCount = Math.max(1, ...stages.map(stage => Number(stage.count || 0)));
    document.getElementById('pipelineChart').innerHTML = stages.map(stage => `
        <div class="pipeline-stage">
            <div class="pipeline-stage-name"><span>${escapeOps(stage.stage)}</span><strong class="pipeline-stage-count">${Number(stage.count || 0)}</strong></div>
            <div class="pipeline-track"><div class="pipeline-fill" style="width:${Math.max(stage.count ? 4 : 0, Number(stage.count || 0) / maxCount * 100)}%"></div></div>
            <div class="pipeline-stage-meta"><span>平均 ${Number(stage.average_days || 0)} 天</span><span class="${stage.overdue_count ? 'overdue' : ''}">超期 ${Number(stage.overdue_count || 0)}</span></div>
        </div>`).join('') || '<div class="ops-empty">暂无在招候选人</div>';

    const jobsBody = document.getElementById('keyJobsBody');
    const jobs = data.key_jobs_detail || [];
    jobsBody.innerHTML = jobs.length ? jobs.map(job => `
        <tr>
            <td><a class="ops-job-name" href="add-job.html?job_id=${encodeURIComponent(job.id)}&mode=edit">${escapeOps(job.title)}</a><div class="ops-job-dept">${escapeOps(job.department)}</div></td>
            <td>${Number(job.headcount || 1)} 人</td><td>${Number(job.candidate_count || 0)}</td>
            ${['初筛', '部门筛选', '面试', 'Offer', '背调', '入职'].map(stage => `<td>${Number(job.stages?.[stage] || 0)}</td>`).join('')}
            <td class="${job.overdue_count ? 'ops-row-overdue' : ''}">${Number(job.overdue_count || 0)}</td>
            <td><span class="ops-status ${job.status === '热招中' ? '' : 'inactive'}">${escapeOps(job.status)}</span></td>
        </tr>`).join('') : '<tr><td colspan="11" class="ops-empty">还没有标记关键职位</td></tr>';

    const overdue = data.overdue || [];
    document.getElementById('overdueTotal').textContent = `${overdue.length} 人`;
    document.getElementById('overdueBody').innerHTML = overdue.length ? overdue.map(item => `
        <tr>
            <td><a class="ops-candidate-link" href="candidate-detail.html?id=${encodeURIComponent(item.candidate_id)}">${escapeOps(item.candidate_name)}</a></td>
            <td>${escapeOps(item.job)}</td><td>${escapeOps(item.stage)}</td>
            <td class="ops-days">${Number(item.age_days)} 天</td><td>${escapeOps(item.owner_name)}</td>
            <td>${formatOpsDate(item.stage_since)}</td>
            <td><a class="ops-action-link" href="candidate-detail.html?id=${encodeURIComponent(item.candidate_id)}">及时处理</a></td>
        </tr>`).join('') : '<tr><td colspan="7" class="ops-empty">当前没有超过 7 天的候选人</td></tr>';
}
