"""Historical Project 985/211 membership, grouping separately located campuses."""

import re


PROJECT_985 = set("""
北京大学 清华大学 中国人民大学 北京航空航天大学 北京理工大学 中国农业大学 北京师范大学 中央民族大学
南开大学 天津大学 大连理工大学 东北大学 吉林大学 哈尔滨工业大学
复旦大学 同济大学 上海交通大学 华东师范大学 南京大学 东南大学 浙江大学 中国科学技术大学
厦门大学 山东大学 中国海洋大学 武汉大学 华中科技大学 湖南大学 中南大学 国防科技大学
中山大学 华南理工大学 四川大学 电子科技大学 重庆大学 西安交通大学 西北工业大学 西北农林科技大学 兰州大学
""".split())

PROJECT_211 = PROJECT_985 | set("""
北京交通大学 北京工业大学 北京科技大学 北京化工大学 北京邮电大学 北京林业大学 北京中医药大学
北京外国语大学 中国传媒大学 中央财经大学 对外经济贸易大学 北京体育大学 中央音乐学院 中国政法大学
华北电力大学 中国矿业大学 中国石油大学 中国地质大学 天津医科大学 河北工业大学 太原理工大学 内蒙古大学
辽宁大学 大连海事大学 延边大学 东北师范大学 哈尔滨工程大学 东北农业大学 东北林业大学
华东理工大学 东华大学 上海外国语大学 上海财经大学 上海大学 海军军医大学
苏州大学 南京航空航天大学 南京理工大学 河海大学 江南大学 南京农业大学 中国药科大学 南京师范大学
安徽大学 合肥工业大学 福州大学 南昌大学 郑州大学 武汉理工大学 华中农业大学
华中师范大学 中南财经政法大学 湖南师范大学 暨南大学 华南师范大学 广西大学 海南大学
西南大学 西南交通大学 西南财经大学 四川农业大学 贵州大学 云南大学 西藏大学 西北大学
西安电子科技大学 长安大学 陕西师范大学 空军军医大学 青海大学 宁夏大学 新疆大学 石河子大学
""".split())

ALIASES = {"中国人民解放军国防科学技术大学": "国防科技大学", "国防科学技术大学": "国防科技大学",
           "第二军医大学": "海军军医大学", "第四军医大学": "空军军医大学"}


def resume_school(text):
    section = re.search(r"(?:教育经历|教育背景|教育履历|^EDUCATION\b)(.*?)(?=实习经历|工作经历|项目经历|\Z)",
                        text, re.I | re.S | re.M)
    lines = section[1].splitlines() if section else re.findall(
        r"(?:毕业院校|毕业学校|就读院校|学校名称|毕业于|就读于)\s*[:：]?\s*([^\n]+)", text)
    for line in lines:
        line = re.sub(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[\u4e00-\u9fff])", "", line)
        match = re.search(r"[\u4e00-\u9fff]{2,24}?(?:大学|学院)", line)
        if not match:
            continue
        school = re.sub(r"^(?:毕业于|就读于|毕业院校|院校名称)", "", match[0])
        if school in {"管理学院", "哲学学院", "计算机学院", "商学院", "劳动人事学院"}:
            continue
        # Independent colleges do not inherit their parent university's designation.
        college = re.match(r"[\u4e00-\u9fff]{2,10}学院", line[match.end():])
        if college:
            return school + college[0], []
        canonical = ALIASES.get(school, school)
        tags = ["985工程"] if canonical in PROJECT_985 else []
        if canonical in PROJECT_211:
            tags.extend(["211", "双一流大学"])
        return school, tags
    return "", []


DATE_RANGE = re.compile(
    r"(?P<start_year>20\d{2})\s*[./年-]\s*(?P<start_month>\d{1,2})\s*月?"
    r"\s*(?:至|到|[-–—~～])\s*"
    r"(?P<end_year>20\d{2})\s*[./年-]\s*(?P<end_month>\d{1,2})\s*月?"
)
DEGREE = re.compile(r"博士研究生|硕士研究生|博士|硕士|本科|学士|大专|专科|高中|中专")
DEGREE_LABELS = {
    "博士研究生": "博士", "硕士研究生": "硕士", "博士": "博士",
    "硕士": "硕士", "本科": "本科", "学士": "本科",
    "大专": "大专", "专科": "大专", "高中": "高中", "中专": "中专",
}


def _format_month(year, month):
    month = int(month)
    if not 1 <= month <= 12:
        return ""
    return "%s-%02d" % (year, month)


def resume_education_profile(text):
    """Extract the strongest explicit education record from the education section."""
    text = re.sub(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[\u4e00-\u9fff])", "", str(text or ""))
    section = re.search(
        r"(?:教育经历|教育背景|教育履历|^EDUCATION\b)(.*?)(?=实习经历|工作经历|项目经历|\Z)",
        text, re.I | re.S | re.M,
    )
    if not section:
        return {"school": "", "major": "", "degree": "", "graduation_year": "", "school_tags": []}

    lines = [re.sub(r"\s+", " ", line).strip() for line in section.group(1).splitlines()]
    date_rows = [index for index, line in enumerate(lines) if DATE_RANGE.search(line)]
    records = []
    degree_rank = {"高中": 1, "中专": 1, "大专": 2, "本科": 3, "硕士": 4, "博士": 5}
    for row in date_rows:
        match = DATE_RANGE.search(lines[row])
        school = ""
        for candidate in reversed(lines[max(0, row - 2):row + 1]):
            school_match = re.search(r"[\u4e00-\u9fff]{2,24}?(?:大学|学院)", candidate)
            if school_match:
                school = school_match.group(0)
                break

        next_row = next((candidate for candidate in date_rows if candidate > row), len(lines))
        record_lines = lines[row + 1:next_row]
        record_text = " ".join(record_lines[:4])
        degree_line = next((line for line in record_lines[:4] if DEGREE.search(line)), "")
        degree_match = DEGREE.search(degree_line or record_text)
        major = ""
        explicit_major = re.search(r"(?:专业|主修)\s*[:：]\s*([^|｜,，;；]+)", record_text)
        if explicit_major:
            major = explicit_major.group(1).strip()
        elif degree_match:
            major = (degree_line or record_text)[:degree_match.start()].strip(" |｜,，;；")
            if not major and record_lines:
                degree_index = record_lines.index(degree_line) if degree_line in record_lines else 0
                major = record_lines[max(0, degree_index - 1)].strip(" |｜,，;；")
            major = re.sub(r"(?:学术|专业)?$", "", major).strip()

        start = _format_month(match.group("start_year"), match.group("start_month"))
        end = _format_month(match.group("end_year"), match.group("end_month"))
        degree = DEGREE_LABELS.get(degree_match.group(0), "") if degree_match else ""
        if school or major or degree or start or end:
            records.append((degree_rank.get(degree, 0), end or "", school, major, degree))

    if records:
        _, end, school, major, degree = max(records, key=lambda record: (record[0], record[1]))
        canonical = ALIASES.get(school, school)
        tags = ["985工程"] if canonical in PROJECT_985 else []
        if canonical in PROJECT_211:
            tags.extend(["211", "双一流大学"])
        return {
            "school": school,
            "major": major,
            "degree": degree,
            "graduation_year": end[:4] if end else "",
            "school_tags": tags,
        }

    school, tags = resume_school(text)
    return {"school": school, "major": "", "degree": "", "graduation_year": "", "school_tags": tags}
