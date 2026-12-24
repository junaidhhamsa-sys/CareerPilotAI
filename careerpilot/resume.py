"""Local-only CV extraction and profile building.

The PDF is parsed with pypdf in the project environment. No CV text is sent
to any remote service. Only values that literally appear in the CV are stored
in the generated profile.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

SECTION_HEADINGS = {
    "Professional Summary", "Skills", "Professional Experience", "Experience",
    "Projects", "Certifications", "Education", "Awards", "Languages",
}
KNOWN_SKILL_TOKENS = (
    "Python", "JavaScript", "SQL", "FastAPI", "Flask", "Node.js", "React.js",
    "Streamlit", "PyTorch", "Tailwind CSS", "LLMs", "Generative AI", "RAG",
    "AI Agents", "Agentic AI", "Whisper AI", "Gemini API", "HuggingFace Transformers",
    "Real-ESRGAN", "Computer Vision", "Pandas", "NumPy", "Matplotlib",
    "Scikit-learn", "OpenCV", "SQLAlchemy", "MySQL", "PostgreSQL", "REST APIs",
    "Docker", "CI/CD", "GitHub", "TypeScript", "JWT",
)


def _default_reader(path: Path):
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError(
            "pypdf is not installed. Use the CareerPilotAI virtual environment "
            "(.venv/bin/python) or install the project requirements."
        ) from exc
    return PdfReader(str(path))


def extract_pdf_text(
    pdf_path: str | Path,
    *,
    reader_factory: Callable[[Path], Any] | None = None,
) -> str:
    """Extract all text from a local PDF; raise if it has no text layer."""
    path = Path(pdf_path).expanduser()
    if reader_factory is None and not path.is_file():
        raise FileNotFoundError(f"CV PDF not found: {path}")
    reader = (reader_factory or _default_reader)(path)
    pages = [(page.extract_text() or "").strip() for page in reader.pages]
    text = "\n".join(page for page in pages if page).strip()
    if not text:
        raise ValueError("No text extracted from PDF; it may be image-only and need OCR")
    return text


def _section(cv_text: str, heading: str) -> str:
    lines = [line.strip() for line in cv_text.splitlines() if line.strip()]
    for index, line in enumerate(lines):
        if line.casefold() == heading.casefold():
            collected = []
            for follow in lines[index + 1:]:
                if follow in SECTION_HEADINGS:
                    break
                collected.append(follow)
            return "\n".join(collected)
    return ""


def build_profile(cv_text: str) -> dict[str, Any]:
    """Build a whitelisted profile containing only details present in the CV."""
    lines = [line.strip() for line in cv_text.splitlines() if line.strip()]
    email_match = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", cv_text)
    phone_match = re.search(r"\+(?:\d{1,3})(?:[ -]?\d{2,4}){2,4}", cv_text)
    linkedin_match = re.search(r"(?:https?://)?(?:www\.)?linkedin\.com/in/[\w-]+", cv_text, re.I)
    github_match = re.search(r"(?:https?://)?(?:www\.)?github\.com/[\w-]+", cv_text, re.I)
    location_match = re.search(r"([A-Za-z][A-Za-z ]*,\s*(?:UAE|United Arab Emirates))", cv_text, re.I)

    skills_section = _section(cv_text, "Skills")
    skills = []
    for line in skills_section.splitlines():
        values = line.split(":", 1)[-1] if ":" in line else line
        for token in re.split(r",|;|\|", values):
            token = token.strip()
            if token and token not in skills:
                skills.append(token)
    if not skills:
        skills = [token for token in KNOWN_SKILL_TOKENS if token.casefold() in cv_text.casefold()]

    return {
        "full_name": lines[0] if lines else "",
        "headline": lines[1] if len(lines) > 1 and "|" in lines[1] else "",
        "location": location_match.group(1).strip() if location_match else "",
        "email": email_match.group(0) if email_match else "",
        "phone": phone_match.group(0).strip() if phone_match else "",
        "linkedin": linkedin_match.group(0) if linkedin_match else "",
        "github": github_match.group(0) if github_match else "",
        "summary": _section(cv_text, "Professional Summary"),
        "skills": skills,
        "education": _section(cv_text, "Education"),
        "certifications": _section(cv_text, "Certifications"),
    }
