"""The scriptwriter agent: turns one research brief that passed the judges into a script for a
60-120 second vertical reel, written out as a HyperFrames ``STORYBOARD.md``.

The flow, one module per step:
brief → ``brief_to_model_input`` → model fills in ``script_form`` → ``storyboard_markdown``
→ ``run_on_dataset`` saves the output to a Langfuse experiment → the review page shows each
script beside its brief (``review_page_data`` reads the run back, ``review_page_layout``
arranges it, ``review_page_html`` writes the HTML).
``startup_checks`` runs once before that experiment starts, and stops it early if the prompt or
the dataset isn't ready.

Scoring: ``code_checks`` holds the four code checks (plain functions). ``code_check_evaluators``
runs them in each experiment and records the results in Langfuse, and the review page runs them
itself as it builds.

The dataset: new runs use ``scriptwriter/v2/dev``, which ``dataset_v2`` builds from v1 without the
facts the owner graded false; v1 is kept so older runs stay readable.
"""
