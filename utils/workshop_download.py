# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Steam Workshop install state and download requests shared by the router and model service."""

import os

from steamworks.enums import EItemState
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

# Steam owns the download queue. This set only suppresses duplicate request logs.
workshop_download_requested: set[int] = set()


def get_workshop_install_folder(steamworks, item_id_int: int) -> str:
    """Safely read a subscribed item's install directory path.

    Consistent with the subscription list flow (``get_subscribed_workshop_items``):
    in the window where an item was just unsubscribed / its install directory was
    cleaned up by Steam, ``GetItemInstallInfo`` may raise ``FileNotFoundError`` /
    ``OSError``; degrade that to "not installed" instead of a 500, otherwise the
    frontend blows up randomly while polling download status.
    """
    if steamworks is None:
        return ''
    try:
        install_info = steamworks.Workshop.GetItemInstallInfo(item_id_int) or {}
    except (FileNotFoundError, OSError) as exc:
        logger.debug(f"GetItemInstallInfo({item_id_int}) 目录已不存在（可能刚取消订阅）: {exc}")
        return ''
    except Exception as exc:
        logger.warning(f"GetItemInstallInfo({item_id_int}) 失败: {exc}")
        return ''
    folder = install_info.get('folder') if isinstance(install_info, dict) else ''
    return folder if isinstance(folder, str) else ''


def is_workshop_item_install_complete(item_state: int, installed_folder: str | None) -> bool:
    """Check whether a subscribed item is fully installed locally with no pending update.

    Both the INSTALLED bit of GetItemState and the installedFolder on disk must
    exist; Steam may still briefly report installed in the short window after
    unsubscribing, so the disk is authoritative.
    """
    if not installed_folder:
        return False
    try:
        if not os.path.isdir(installed_folder):
            return False
    except OSError:
        return False
    return bool(item_state & EItemState.INSTALLED) and not bool(item_state & EItemState.NEEDS_UPDATE)


def request_workshop_item_download(
    steamworks,
    item_id: int,
    item_state: int,
    installed_folder: str | None = None,
    *,
    high_priority: bool = False,
) -> bool:
    """Trigger a Steam download on demand for subscribed items not yet installed / needing an update.

    The Steam client deduplicates and manages its own download queue, so repeated
    calls are safe. Returns True when a DownloadItem request was actually
    submitted to Steam this time.
    """
    if steamworks is None or item_id <= 0:
        return False
    # Download only subscribed items; Steam rejects unsubscribed downloads.
    if not (item_state & EItemState.SUBSCRIBED):
        return False
    if is_workshop_item_install_complete(item_state, installed_folder):
        return False
    # Already downloading/queued: no duplicate request, unless explicit high_priority elevates priority.
    already_active = bool(item_state & (EItemState.DOWNLOADING | EItemState.DOWNLOAD_PENDING))
    if already_active and not high_priority:
        return False
    try:
        accepted = bool(steamworks.Workshop.DownloadItem(item_id, high_priority))
    except Exception as exc:
        logger.warning(
            f"触发创意工坊物品 {item_id} 下载失败: {exc}",
            exc_info=True,
        )
        return False
    if accepted:
        if item_id not in workshop_download_requested:
            logger.info(
                "已向 Steam 请求下载创意工坊物品 %s (state=0x%x, high_priority=%s)",
                item_id, item_state, high_priority,
            )
            workshop_download_requested.add(item_id)
        # Pump callbacks immediately so Steam starts processing promptly.
        try:
            steamworks.run_callbacks()
        except Exception:
            pass
    else:
        logger.warning(
            "Steam 拒绝了创意工坊物品 %s 的下载请求 (state=0x%x)",
            item_id, item_state,
        )
    return accepted
