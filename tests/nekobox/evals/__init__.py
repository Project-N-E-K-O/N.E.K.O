"""Evaluation of a nekobox run: what the product remembered, checked against what it was told.

A run leaves a truth ledger (every fact the simulated user said, and when),
a snapshot of the product's memory for every simulated day, the conversation
of both sides and every model call the product made. The modules here turn
those into scores, judge tasks and a report:

- :mod:`.truth`     -- the ledger as facts and corrections;
- :mod:`.memstore`  -- one day's memory snapshot as entries with a layer each;
- :mod:`.textmatch`, :mod:`.vectors` -- whether an entry holds a fact;
- :mod:`.whitebox`  -- facts against snapshots, loops, prompts (no model);
- :mod:`.blackbox`  -- the conversation alone (no model);
- :mod:`.tasks`, :mod:`.judge_model` -- what a judge is asked and where verdicts go;
- :mod:`.report`    -- one report per run, and the comparison of two;
- :mod:`.scenarios`, :mod:`.patrol` -- named benchmark runs and the one command that does all of it.

Everything runs in the orchestrator's process and imports no product module.
The deterministic parts read only files below one run directory; only the
model judge talks to a model, and only when asked to.
"""
