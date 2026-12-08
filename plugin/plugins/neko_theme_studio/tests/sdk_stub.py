"""Minimal SDK surface used by backend unit tests (production never imports this)."""

from __future__ import annotations

import logging
from pathlib import Path


class SdkError(ValueError):
    pass


class Ok:
    def __init__(self, value=None):
        self.value = value

    def is_ok(self):
        return True


class Err:
    def __init__(self, error):
        self.error = error

    def is_ok(self):
        return False


def plugin_entry(*args, **kwargs):
    def decorate(fn):
        return fn

    return decorate


def lifecycle(*args, **kwargs):
    def decorate(fn):
        return fn

    return decorate


def neko_plugin(cls):
    return cls


class ui:
    @staticmethod
    def context(*args, **kwargs):
        return lambda fn: fn

    @staticmethod
    def action(*, id=None, **kwargs):
        def decorate(fn):
            fn.__neko_ui_action__ = {"id": id, **kwargs}
            return fn

        return decorate


def tr(key, default=None, **kwargs):
    return default if default is not None else key


class NekoPluginBase:
    def __init__(self, ctx):
        self.ctx = ctx
        self.plugin_dir = Path(ctx.plugin_dir)
        self.service = ctx.service
        self._logger = logging.getLogger("neko_theme_studio.test")

    def data_path(self):
        return Path(self.ctx.data_path)

    def cache_path(self):
        return Path(self.ctx.cache_path)

    @property
    def logger(self):
        return self._logger

    @logger.setter
    def logger(self, value):
        self._logger = value

    def enable_file_logging(self, log_level="INFO"):
        return self._logger
