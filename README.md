# CareerPilotAI

A local-first assistant for finding IT jobs in the UAE and preparing applications, built with Python, Streamlit, SQLite and a local Ollama model.

![CareerPilotAI dashboard showing discovered UAE jobs](screenshots/dashboard.png)

## What it does

- **Discovers vacancies** from public job feeds and employer application systems (Greenhouse, Lever, Ashby, Workable, SmartRecruiters, RSS and others). The source registry holds 96 entries; sites without a permitted feed are marked manual.
- **Filters and de-duplicates** listings by role, UAE location and experience level.
- **Scores CV fit** with a local model, capped by the skills that actually appear in the CV.
- **Drafts resumes and cover letters** for review, with PDF and DOCX export.
- **Tracks applications** and follow-ups.
- **Keeps the user in control:** nothing is submitted or emailed in the background.

## Design choices

- CV data and drafting stay on your own machine (`qwen2.5:3b` through Ollama). No paid APIs.
- Job descriptions are treated as untrusted input.
- No bypassing of logins, CAPTCHAs or site restrictions.

## Run it

Requires Python 3.11 or newer and [Ollama](https://ollama.com).

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
ollama pull qwen2.5:3b
.venv/bin/streamlit run dashboard/streamlit_app.py --server.address 127.0.0.1
```

Put your own CV at `resume/cv.pdf`. The `resume/` and `data/` folders are ignored by Git.

## Hosted demo

Set `CAREERPILOT_DEMO="1"` to run a read-only version with live job listings and no local model.

## Tests

```sh
.venv/bin/python -m unittest discover -s tests
```

## Limitations

- Job coverage is limited to what permitted sources expose.
- It does not fill in or submit employer forms; you apply yourself.
- The small local model can under-rate good matches, so review every score and draft.
