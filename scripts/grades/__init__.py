"""Human grades of Simone's briefs: upload them to Langfuse, and build a readable page from it.

    uv run python -m scripts.grades.upload docs/labels/<file>.md [brief numbers...]
    uv run python -m scripts.grades.page docs/labels/<file>.md docs/review/<page>.html "<title>"

The grading file (``docs/labels/*.md``) is where grades are written. ``upload`` adds one ``fact Cn``
step per fact to each brief's existing trace and attaches the grades as ``human-*`` scores.
``page`` reads the briefs and grades back from Langfuse and writes one standalone HTML page.
"""
