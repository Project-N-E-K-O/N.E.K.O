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
"""Active-window inspection, search, and context formatting."""

from __future__ import annotations

import platform
import re
from typing import Any, Dict, Optional, Union

from ._shared import is_china_region, logger
from .search_gateway import search_via_plugin

def get_active_window_title(include_raw: bool = False) -> Optional[Union[str, Dict[str, str]]]:
    """
    Get the title of the currently active window (Windows only)
    
    Args:
        include_raw: whether to return the raw title. Default False, returning only the truncated safe title.
                     When True, returns a dict containing sanitized and raw.
    
    Returns:
        Default: the truncated safe title string (first 30 chars), or None on failure
        With include_raw=True: {'sanitized': 'truncated title', 'raw': 'full title'}, or None on failure
    """
    if platform.system() != 'Windows':
        logger.warning("获取活跃窗口标题仅支持Windows系统")
        return None
    
    try:
        import pygetwindow as gw
    except ImportError:
        logger.error("pygetwindow模块未安装。在Windows系统上请安装: pip install pygetwindow")
        return None
    
    try:
        active_window = gw.getActiveWindow()
        if active_window:
            raw_title = active_window.title
            # Truncate titles to avoid logging sensitive information.
            if len(raw_title) > 30:
                sanitized_title = raw_title[:30] + '...'
            else:
                sanitized_title = raw_title
            # Window titles are user-facing content; never write them through logger.
            logger.info(f"获取到活跃窗口标题 (len={len(raw_title)})")
            print(f"获取到活跃窗口标题: {sanitized_title}")
            
            if include_raw:
                return {
                    'sanitized': sanitized_title,
                    'raw': raw_title
                }
            else:
                return sanitized_title
        else:
            logger.warning("没有找到活跃窗口")
            return None
    except Exception as e:
        logger.exception(f"获取活跃窗口标题失败: {e}")
        return None


def clean_window_title(title: str) -> str:
    """
    Clean a window title, extracting meaningful search keywords
    
    Args:
        title: raw window title
    
    Returns:
        Cleaned search keywords
    """
    if not title:
        return ""
    
    # Remove common application suffixes and meaningless content.
    patterns_to_remove = [
        r'\s*[-–—]\s*(Google Chrome|Mozilla Firefox|Microsoft Edge|Opera|Safari|Brave).*$',
        r'\s*[-–—]\s*(Visual Studio Code|VS Code|VSCode).*$',
        r'\s*[-–—]\s*(记事本|Notepad\+*|Sublime Text|Atom).*$',
        r'\s*[-–—]\s*(Microsoft Word|Excel|PowerPoint).*$',
        r'\s*[-–—]\s*(QQ音乐|网易云音乐|酷狗音乐|Spotify).*$',
        r'\s*[-–—]\s*(哔哩哔哩|bilibili|YouTube|优酷|爱奇艺|腾讯视频).*$',
        r'\s*[-–—]\s*\d+\s*$',  # Remove trailing numbers such as page numbers.
        r'^\*\s*',  # Remove leading asterisks marking unsaved changes.
        r'\s*\[.*?\]\s*$',  # Remove square-bracketed content.
        r'\s*\(.*?\)\s*$',  # Remove parenthesized content.
        r'https?://\S+',  # Remove URLs.
        r'www\.\S+',  # Remove www-prefixed addresses.
        r'\.py\s*$',  # Remove .py suffixes.
        r'\.js\s*$',  # Remove .js suffixes.
        r'\.html?\s*$',  # Remove .html suffixes.
        r'\.css\s*$',  # Remove .css suffixes.
        r'\.md\s*$',  # Remove .md suffixes.
        r'\.txt\s*$',  # Remove .txt suffixes.
        r'\.json\s*$',  # Remove .json suffixes.
    ]
    
    cleaned = title
    for pattern in patterns_to_remove:
        cleaned = re.sub(pattern, '', cleaned, flags=re.IGNORECASE)
    
    # Remove excess spaces.
    cleaned = ' '.join(cleaned.split())
    
    # If cleaning leaves an empty/short title, return part of the original.
    if len(cleaned) < 3:
        # Try extracting the original title's first meaningful section.
        parts = re.split(r'\s*[-–—|]\s*', title)
        if parts and len(parts[0]) >= 3:
            cleaned = parts[0].strip()
    
    return cleaned[:100]  # Limit length.


async def search_duckduckgo(query: str, limit: int = 10) -> Dict[str, Any]:
    """
    Search DuckDuckGo through the controlled web-search plugin gateway.

    Args:
        query: search keywords
        limit: max number of results

    Returns:
        Dict with search results
    """
    return await search_via_plugin(query, limit, backend="duckduckgo")


async def search_baidu(query: str, limit: int = 5) -> Dict[str, Any]:
    """
    Search Baidu through the controlled web-search plugin gateway.
    
    Args:
        query: search keywords
        limit: max number of results
    
    Returns:
        Dict with search results
    """
    return await search_via_plugin(query, limit, backend="baidu")


async def fetch_window_context_content(limit: int = 5) -> Dict[str, Any]:
    """
    Get the active window title and run a search on it
    
    The web_search plugin selects the backend and owns all upstream resilience.
    
    Args:
        limit: max number of search results
    
    Returns:
        Dict with the window title and search results
        Note: window_title is the sanitized version to protect privacy
    """
    try:
        # Detect region.
        china_region = is_china_region()
        
        # Get active window titles in both raw and redacted forms.
        title_result = get_active_window_title(include_raw=True)
        
        if not title_result:
            if china_region:
                return {
                    'success': False,
                    'error': '无法获取当前活跃窗口标题'
                }
            else:
                return {
                    'success': False,
                    'error': '无法获取当前活跃窗口标题'
                }
        
        sanitized_title = title_result['sanitized']
        raw_title = title_result['raw']
        
        # Clean window titles to remove sensitive information before sending to the search plugin.
        cleaned_title = clean_window_title(raw_title)
        
        # Submit one stable cleaned query. The search plugin owns caching, throttling, cooldowns, and
        # backend fallback, preventing each proactive-context refresh from becoming three public-network requests.
        search_queries = [cleaned_title] if cleaned_title else []
        
        if not search_queries or all(not q or len(q) < 2 for q in search_queries):
            if china_region:
                return {
                    'success': False,
                    'error': '窗口标题无法提取有效的搜索关键词',
                    'window_title': sanitized_title
                }
            else:
                return {
                    'success': False,
                    'error': '窗口标题无法提取有效的搜索关键词',
                    'window_title': sanitized_title
                }
        
        # Never write window titles or queries through logger.
        logger.info("窗口标题已生成受控查询 (queries_count=1)")
        
        # Search and merge results.
        all_results = []
        successful_queries = []
        
        query = search_queries[0]
        logger.info(f"使用受控窗口查询 (len={len(query)})")
        search_result = await search_via_plugin(
            query,
            limit,
        )
        if search_result.get('success') and search_result.get('results'):
            all_results.extend(search_result['results'])
            successful_queries.append(query)
        
        # Deduplicate by URL, falling back to title when missing.
        seen_keys = set()
        unique_results = []
        for result in all_results:
            url = result.get('url', '')
            title = result.get('title', '')
            
            # Prefer URL-based deduplication, falling back to title.
            if url:
                dedup_key = url
            else:
                dedup_key = title
            
            if dedup_key and dedup_key not in seen_keys:
                seen_keys.add(dedup_key)
                unique_results.append(result)
        
        # Limit total result count.
        unique_results = unique_results[:limit * 2]
        
        if not unique_results:
            if china_region:
                return {
                    'success': False,
                    'error': '所有查询均未获得搜索结果',
                    'window_title': sanitized_title,
                    'search_queries': search_queries
                }
            else:
                return {
                    'success': False,
                    'error': '所有查询均未获得搜索结果',
                    'window_title': sanitized_title,
                    'search_queries': search_queries
                }
        
        return {
            'success': True,
            'window_title': sanitized_title,
            'region': 'china' if china_region else 'non-china',
            'search_queries': successful_queries,
            'search_results': unique_results,
        }
        
    except Exception as e:
        if is_china_region():
            logger.exception(f"获取窗口上下文内容失败: {e}")
        else:
            logger.exception(f"获取窗口上下文内容失败: {e}")
        return {
            'success': False,
            'error': str(e)
        }

def format_window_context_content(content: Dict[str, Any]) -> str:
    """
    Format window-context content into a readable string
    
    Uses the appropriate language automatically per region
    
    Args:
        content: result returned by fetch_window_context_content
    
    Returns:
        The formatted string
    """
    china_region = is_china_region()
    
    if not content.get('success'):
        if china_region:
            return f"获取窗口上下文失败: {content.get('error', '未知错误')}"
        else:
            return f"Failed to fetch window context: {content.get('error', 'Unknown error')}"
    
    output_lines = []
    window_title = content.get('window_title', '')
    search_queries = content.get('search_queries', [])
    results = content.get('search_results', [])
    
    if china_region:
        output_lines.append(f"【当前活跃窗口】{window_title}")
        
        if search_queries:
            if len(search_queries) == 1:
                output_lines.append(f"【搜索关键词】{search_queries[0]}")
            else:
                output_lines.append(f"【搜索关键词】{', '.join(search_queries)}")
        
        output_lines.append("")
        output_lines.append("【相关信息】")
    else:
        output_lines.append(f"【Active Window】{window_title}")
        
        if search_queries:
            if len(search_queries) == 1:
                output_lines.append(f"【Search Keywords】{search_queries[0]}")
            else:
                output_lines.append(f"【Search Keywords】{', '.join(search_queries)}")
        
        output_lines.append("")
        output_lines.append("【Related Information】")
    
    for i, result in enumerate(results, 1):
        title = result.get('title', '')
        abstract = result.get('abstract', '')
        url = result.get('url', '')
        
        output_lines.append(f"{i}. {title}")
        if abstract:
            if len(abstract) > 150:
                abstract = abstract[:150] + '...'
            output_lines.append(f"   {abstract}")
        if url:
            if china_region:
                output_lines.append(f"   链接: {url}")
            else:
                output_lines.append(f"   Link: {url}")
    
    if not results:
        if china_region:
            output_lines.append("未找到相关信息")
        else:
            output_lines.append("No related information found")
    
    return "\n".join(output_lines)
