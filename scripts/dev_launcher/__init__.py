"""Developer-mode launcher backend for a N.E.K.O source checkout.

Before starting a source checkout, this tool fast-forwards it, syncs the
dependencies when the lock file moved, builds (or serves) the frontends when
their sources changed, and then starts the checkout's own entry point.

It is the headless half of the desktop launcher: no windows, no GUI toolkit.
The shell belongs to the frontend; everything here is a plain CLI that both a
human and the Electron shell can drive.
"""

__version__ = "0.1.0"
