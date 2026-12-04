"""nekobox: a long-running memory sandbox for N.E.K.O.

A model plays a real user and talks to NEKO turn by turn across simulated
days. What is under test is the production code as it ships: the real main
server and the real memory server run in a child process on an isolated data
root, with the whole set of background memory loops alive and the clock moved
to simulated time. See ``README.md`` in this directory.
"""
