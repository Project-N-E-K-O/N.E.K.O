"""Scoring material kept for the evaluation phase of nekobox.

``scoring_schema`` describes how one judging pass is carried out,
``judge_runner`` runs it against a model, ``judge_export`` aggregates results
into a report, and ``scoring_schemas/`` holds the schemas shipped with the
code. Nothing in the phase 1 engine calls into this package yet; it only has
to import on its own.
"""
