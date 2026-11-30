"""Compose current tasks from reviewed work and human feedback.

Input origin:
    Workbench feedback, the previous task and available results.
Output destination:
    A replacement CurrentTask returns to the workflow for checkpointing and
    writing to the original source. Old work closes as Superseded or Deprecated.
Responsibility:
    Integrate the current objective, effective human requirements and reusable
    material. Workflows own feedback identities, history, versions and storage.
"""
