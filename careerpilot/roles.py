"""Explicit discovery preferences. No candidate or CV data belongs here."""
from __future__ import annotations

import re
from typing import Iterable, Iterator

SELECTED_ROLES = {
    'AI': (
        'AI Engineer', 'AI Developer', 'AI Specialist', 'Machine Learning Engineer', 'ML Developer',
        'NLP Engineer', 'Computer Vision Engineer', 'Deep Learning Engineer', 'AI Research Assistant', 'AI Solutions Engineer',
    ),
    'Generative AI': (
        'Generative AI Engineer', 'GenAI Developer', 'LLM Engineer', 'AI Agent Developer', 'Agentic AI Engineer',
        'AI Automation Engineer', 'Prompt Engineer', 'RAG Developer', 'Chatbot Developer', 'Claude AI Developer',
        'AI Integration Engineer',
    ),
    'Data': (
        'Data Scientist', 'Data Science Developer', 'Data Analyst', 'Business Analyst', 'Business Intelligence Analyst',
        'Power BI Developer', 'Data Engineer', 'Reporting Analyst', 'MIS Analyst', 'Research Analyst', 'Data Operations Analyst',
    ),
    'Software': (
        'Python Developer', 'Software Engineer', 'Software Developer', 'Backend Developer', 'Frontend Developer',
        'Full Stack Developer', 'Web Developer', 'Application Developer', 'API Developer', 'Automation Developer', 'Junior Programmer',
    ),
    'QA': ('Software Tester', 'QA Engineer', 'Quality Assurance Analyst', 'Manual Tester', 'Automation Tester', 'Software Test Engineer'),
    'IT Support': (
        'IT Support Engineer', 'IT Support Specialist', 'IT Assistant', 'IT Executive', 'IT Coordinator', 'Technical Support Engineer',
        'Desktop Support Engineer', 'Help Desk Engineer', 'Service Desk Analyst', 'Application Support Engineer',
        'System Administrator', 'Network Support Engineer',
    ),
    'Cloud / DevOps': ('Cloud Engineer', 'Cloud Support Associate', 'AWS Cloud Engineer', 'Azure Cloud Engineer', 'Junior DevOps Engineer'),
    'Graduate / Internship': (
        'Graduate Trainee', 'IT Graduate', 'Technology Graduate Programme', 'Engineering Graduate Programme', 'Management Trainee',
        'AI Intern', 'ML Intern', 'Data Analyst Intern', 'Data Science Intern', 'Software Engineering Intern', 'IT Intern', 'Business Analyst Intern',
    ),
}

ALIASES = {
    'AI Engineer': ('Artificial Intelligence Engineer', 'Applied AI Engineer'),
    'Machine Learning Engineer': ('ML Engineer', 'AI/ML Engineer'),
    'NLP Engineer': ('Natural Language Processing Engineer',),
    'Generative AI Engineer': ('Gen AI Engineer', 'GenAI Engineer'),
    'LLM Engineer': ('Large Language Model Engineer', 'LLM Developer'),
    'AI Agent Developer': ('AI Agents Developer', 'AI Agent Engineer'),
    'Agentic AI Engineer': ('Agentic AI Developer',),
    'RAG Developer': ('RAG Engineer', 'Retrieval Augmented Generation Engineer'),
    'Chatbot Developer': ('Conversational AI Developer',),
    'Full Stack Developer': ('Fullstack Developer', 'Full Stack Engineer', 'AI Full Stack Engineer'),
    'Backend Developer': ('Back End Developer', 'Backend Engineer', 'Back End Engineer'),
    'Frontend Developer': ('Front End Developer', 'Frontend Engineer', 'Front End Engineer'),
    'Quality Assurance Analyst': ('QA Analyst', 'QA Tester'),
    'Software Test Engineer': ('Test Engineer',),
    'Help Desk Engineer': ('Helpdesk Engineer', 'Help Desk Analyst'),
    'System Administrator': ('Systems Administrator', 'Sysadmin'),
    'Cloud Support Associate': ('Cloud Support Engineer',),
    'Junior DevOps Engineer': ('DevOps Engineer',),
    'Technology Graduate Programme': ('Technology Graduate Program', 'Graduate Technology Programme'),
    'Engineering Graduate Programme': ('Engineering Graduate Program', 'Graduate Engineering Programme'),
    'AI Intern': ('AI Internship', 'Artificial Intelligence Intern'),
    'ML Intern': ('Machine Learning Intern', 'Machine Learning Internship'),
}

UAE_LOCATIONS = ('Dubai', 'Abu Dhabi', 'Sharjah', 'Ajman', 'Ras Al Khaimah', 'Fujairah', 'Umm Al Quwain', 'Al Ain', 'United Arab Emirates')


def _normalize(title: str) -> str:
    return ' '.join(re.sub(r'[^\w]+', ' ', title.casefold()).split())


_ROLE_PATTERNS = tuple(
    (family, role, re.compile(r'\b(?:' + '|'.join(re.escape(_normalize(variant))
            for variant in (role, *ALIASES.get(role, ()))) + r')\b'))
    for family, roles in SELECTED_ROLES.items() for role in roles
)


def selected_family(title: str) -> str | None:
    """Match each declared role independently, ignoring punctuation and seniority modifiers."""
    normalized = _normalize(title)
    matches = [(family, role, match.group()) for family, role, pattern in _ROLE_PATTERNS
               if (match := pattern.search(normalized))]
    # Prefer the more specific phrase, e.g. AI Automation Engineer over generic automation.
    return max(matches, key=lambda item: (len(item[2]), item[0] != 'Graduate / Internship'))[0] if matches else None


# Discovery families describe the job, not the candidate. Keep this taxonomy
# independent of the legacy selected-role search list.
_IT_FAMILIES = tuple((family, re.compile(r'\b(?:' + pattern + r')\b')) for family, pattern in (
    ('Cybersecurity', r'cyber\s*security|cyber(?: defence| defense| risk| threat| operations)|information security|'
     r'info ?sec|app ?sec|security (?:engineer|architect|analyst|consultant|operations center)|'
     r'(?:soc|dfir|iam|pam) (?:analyst|engineer|specialist|architect|manager)|identity and access management|'
     r'penetration test\w*|incident respon\w*|digital forensics|threat intelligence|devsecops|it (?:audit|risk|security|compliance)'),
    ('Generative AI', r'gen ?ai|generative ai|llms?|large language models?|agentic ai|ai agents?|rag (?:developer|engineer)|prompt engineer|chatbot developer'),
    ('AI', r'ai|ml|mlops|aiops|artificial intelligence|machine learning|deep learning|computer vision|nlp|natural language processing|applied scientist'),
    ('ERP / Enterprise Applications', r'erp|sap|s 4hana|s4hana|abap|oracle (?:fusion|ebs|netsuite|erp)|'
     r'salesforce|servicenow|workday|dynamics(?: 365| crm| ax| nav)|d365|pega|odoo|siebel|'
     r'(?:crm|hris|hcm|core banking) (?:admin\w*|developer|consultant|analyst|engineer|architect|specialist)|'
     r'enterprise applications?|enterprise resource planning|functional consultant'),
    ('Networking / Infrastructure', r'(?:network|noc|infrastructure|data cent(?:er|re)|telecom|telecommunications|voice|'
     r'unified communications|storage|virtualization|mainframe) (?:support|engineer\w*|architect|analyst|admin\w*|technician|specialist|manager|lead|operations)|'
     r'networking|network operations|system\w* admin\w*|sysadmin|linux admin\w*|windows admin\w*'),
    ('Cloud / DevOps', r'cloud\b(?! kitchen)|devops|site reliability|sre|platform (?:engineer\w*|architect|operations)|'
     r'kubernetes|finops|release engineer|build engineer'),
    ('Data', r'(?:data|analytics|business intelligence|bi|etl|elt|database|dba|power bi|reporting|mis) '
     r'(?:scien\w*|engineer\w*|analyst|architect|developer|admin\w*|consultant|specialist|manager|lead|'
     r'governance|steward\w*|quality|operations|warehouse|model\w*|platform|intern|graduate)|'
     r'data science|data analytics|business intelligence|quantitative developer|database administrator|dbas?'),
    ('QA', r'software (?:test\w*|quality)|qa|quality assurance (?:engineer|analyst|tester|lead|manager)|'
     r'(?:test|testing) (?:automation|engineer|lead|analyst|manager)|sdet|manual tester|automation tester'),
    ('IT Support', r'it support|help ?desk|service desk|desktop support|end user computing|euc|'
     r'(?:application|applications|systems?|technical|production) support|it technician|it operations'),
    ('UX / Design', r'ui|ux|user experience|user interface|interaction design\w*|digital product design\w*'),
    ('Software', r'software|developers?|programmers?|(?:back|front)\s*end|full\s*stack|'
     r'(?:web|mobile|android|ios|api|integration|firmware|embedded|game) (?:engineer\w*|architect|designer|programmer|specialist)|'
     r'rpa|robotic process automation|computer engineer|solutions? architec\w*|enterprise architec\w*|systems? (?:engineer|analyst)'),
    ('Business Analysis', r'business (?:systems? )?(?:analyst|analysis)|systems? analysis'),
    ('Technology', r'information technolog\w*|it|ict|cio|cto|chief (?:information|technology) officer|'
     r'(?:head|director|vp) of (?:engineering|technology)|technology (?:analyst|intern|graduate|engineer|manager|lead|consultant)|'
     r'(?:technical|digital|software|technology) (?:product|program\w*|project) (?:manager|owner|lead)|'
     r'digital transformation|agile coach|scrum master'),
))
_NON_IT_TITLE = re.compile(r'\b(?:business developer|real estate developer|property developer|fund developer|'
                           r'learning developer|curriculum developer|landscape architect|interior architect|'
                           r'financial reporting (?:specialist|accountant)|chief engineer traffic|traffic engineer|'
                           r'review lead for ui marketing|internal audit (?:assurance|governance))\b')
_CONTEXT_NEEDED = re.compile(r'\b(?:quality|qa|test\w*|automation|systems? engineer|architect|'
                             r'product (?:manager|owner|designer)|implementation|support|trainee|graduate|intern\w*|'
                             r'project manager|scrum master|analyst|engineer|consultant)\b')
_CONTEXT_IT = re.compile(r'\b(?:software|computer science|information technolog\w*|software development|'
                       r'api integration|cyber\s*security|software testing|selenium|'
                       r'(?:deploy|build|develop|design|maintain|configure|administer|implement)\w* '
                       r'(?:\w+ ){0,4}(?:apis?|applications?|networks?|databases?|websites?|data pipelines?|cloud infrastructure)|'
                       r'python|java|javascript|typescript|kubernetes|wireshark|sql|azure|aws|salesforce|servicenow|sap s4hana)\b')
_NON_IT_CONTEXT = re.compile(r'\b(?:food (?:production|safety)|haccp|gmp|construction site|concrete testing|welding inspection|'
                             r'mechanical systems|civil engineering|aircraft maintenance|patient care)\b')


def it_role_family(title: str, description: str = '', *, required_skills: Iterable[str] = ()) -> str | None:
    """Classify an IT vacancy by title and, when ambiguous, vacancy-side evidence."""
    title = _normalize(title)
    if _NON_IT_TITLE.search(title):
        return None
    family = next((family for family, pattern in _IT_FAMILIES if pattern.search(title)), None)
    # Ordinary occurrences of the word “it” are not the IT acronym.
    if family == 'Technology' and re.search(r'\bit\b', title):
        title_without_it = re.sub(r'\bit\b', '', title)
        if not re.search(r'\b(?:it (?:manager|director|officer|coordinator|specialist|analyst|engineer|'
                         r'executive|assistant|administrator|graduate|trainee|intern|auditor|project|program|'
                         r'help|business|infrastructure|service|systems?|operations|technician|application)|'
                         r'(?:head|director|manager|vp) (?:of )?it)\b', title):
            family = next((name for name, pattern in _IT_FAMILIES if pattern.search(title_without_it)), None)
    text = _normalize(' '.join((description, *required_skills)))
    technical = bool(_CONTEXT_IT.search(text))
    if family:
        if family in {'QA', 'Business Analysis', 'IT Support'} and _NON_IT_CONTEXT.search(text) and not technical:
            return None
        return family
    if technical and _CONTEXT_NEEDED.search(title):
        return 'UX / Design' if 'design' in title else 'Technology'
    return None


def may_be_it_role(title: str) -> bool:
    """Include ambiguous index titles for bounded detail lookup."""
    normalized = _normalize(title)
    return bool(it_role_family(title) or (_CONTEXT_NEEDED.search(normalized) and not _NON_IT_TITLE.search(normalized)))


def search_queries(locations: Iterable[str] = UAE_LOCATIONS) -> Iterator[str]:
    """Independent role/location queries for permitted search or a human researcher."""
    locations = tuple(locations)
    for roles in SELECTED_ROLES.values():
        for role in roles:
            title_clause = ' OR '.join(f'"{variant}"' for variant in (role, *ALIASES.get(role, ())))
            for location in locations:
                yield f'({title_clause}) "{location}" UAE (junior OR associate OR trainee OR fresher OR graduate OR internship OR entry-level) official careers'


if __name__ == '__main__':
    for query in search_queries():
        print(query)
