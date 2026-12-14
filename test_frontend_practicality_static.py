from pathlib import Path

import pytest


ROOT = Path(__file__).parent

pytestmark = pytest.mark.no_db


def read_page(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_candidates_page_no_longer_contains_toast_only_fake_controls():
    html = read_page("candidates.html")
    forbidden_snippets = [
        "showToast('折叠职位侧边栏'",
        "showToast('按分组切换模式'",
        "showToast('排序规则更新'",
        "showToast('视图切换已同步'",
        "按分组查看",
        "排序方式：按进入阶段时间倒序",
    ]

    for snippet in forbidden_snippets:
        assert snippet not in html


def test_candidates_page_renders_real_api_data_without_legacy_variable_errors():
    html = read_page("candidates.html")

    assert "activeStageFilter" not in html
    assert "activeJobFilter" not in html
    assert "getElementById('job-filters-tree')" in html
    assert "getElementById('moka-job-tree')" not in html
    assert "DEFAULT_MOKA_CANDIDATES" not in html
    assert "allCandidates = data" in html
    assert "候选人列表加载失败" in html


def test_candidates_page_uses_action_menu_instead_of_native_list_selects():
    html = read_page("candidates.html")

    assert "bulkActionMenu" in html
    assert "sort-toggle" in html
    assert "chooseBulkStage" in html
    assert "id=\"bulk-stage-select\"" not in html
    assert "id=\"cand-sort-select\"" not in html
    assert "id=\"recommend-manager-select\"" not in html
    assert "clearSelection" in html


def test_jobs_empty_state_spans_the_full_grid():
    css = read_page("assets/css/jobs.css")
    script = read_page("assets/js/jobs.js")

    assert ".jobs-grid.is-empty" in css
    assert "grid.classList.add('is-empty')" in script
    assert "grid.classList.remove('is-empty')" in script


def test_jobs_list_has_search_filters_pagination_and_safe_rendering():
    html = read_page("jobs.html")
    script = read_page("assets/js/jobs.js")

    for control in ["jobSearch", "jobDepartment", "jobSort", "jobPageSize", "previousPage", "nextPage"]:
        assert f'id="{control}"' in html
    assert 'assets/css/jobs.css?v=1' in html
    assert 'assets/js/jobs.js?v=1' in html
    assert "jobs.slice(start, start + size)" in script
    assert "escapeJobText(job.title" in script
    assert "escapeJobText(job.location" in script
    assert "!response.ok || !Array.isArray(data)" in script
    assert "showDangerConfirm({" in script
    assert "职位列表加载失败" in script


def test_schedule_drawer_is_not_globally_mounted_on_unrelated_pages():
    for page_name in ["jobs.html", "settings.html"]:
        html = read_page(page_name)
        assert "安排新面试" not in html
        assert "submitDrawerSchedule" not in html


def test_public_portal_upload_limit_matches_backend_copy():
    html = read_page("portal.html")

    assert "10MB" not in html
    assert "最大 5MB" in html
    assert "MAX_RESUME_UPLOAD_BYTES = 5 * 1024 * 1024" in html


def test_add_candidate_page_supports_job_id_and_multiple_pdf_uploads():
    html = read_page("add-candidate.html")
    script = read_page("assets/js/resume-upload.js")

    assert 'accept="application/pdf" multiple' in html
    assert "resume-upload.js?v=43" in html
    assert "formData.append('job_id', group[0].jobId)" in script
    assert "formData.append('files', entry.file)" in script
    assert "/api/parse-resumes" in script
    assert "function escapeHtml(value)" in html
    assert "escapeHtml(entry.file.name)" in script
    assert "escapeHtml(label)" in script
    assert "e.target.files[0]" not in html
    assert "function authHeaders()" in html
    assert "headers: authHeaders()" in html


def test_interviewer_login_and_navigation_use_the_interview_schedule():
    login_html = read_page("login.html")
    workbench_html = read_page("interviewer-workbench.html")
    app_js = read_page("assets/js/app.js")

    assert "? 'interviews.html'" in login_html
    assert "user.role === 'Interviewer'" in login_html
    assert "filteredItems = navItems.filter(item => item.id === 'interviews')" in app_js
    assert "filteredItems = navItems.filter(item => item.id !== 'interviewer-workbench')" in app_js
    assert "fetch('/api/interviewer/workbench')" in workbench_html
    assert "user.role !== 'Interviewer'" in workbench_html


def test_interview_feedback_form_is_structured_and_confirms_rejection():
    html = read_page("interviews.html")

    for field in [
        "professionalScore",
        "communicationScore",
        "businessScore",
        "collaborationScore",
        "potentialScore",
        "interviewerNotes",
    ]:
        assert field in html
    assert "confirm_rejection: confirmRejection" in html
    assert "确认淘汰该候选人吗" in html
    assert "修改评价" in html
