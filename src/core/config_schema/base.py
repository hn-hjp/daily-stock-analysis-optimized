# -*- coding: utf-8 -*-
"""Configuration field metadata for category: base (auto-split from config_registry)."""

from __future__ import annotations

from typing import Any, Dict

FIELDS: Dict[str, Dict[str, Any]] = {'STOCK_LIST': {'title': 'Stock List',
                'description': 'Watchlist stock codes. English commas are recommended; common pasted '
                               'separators are normalized on save.',
                'category': 'base',
                'data_type': 'array',
                'ui_control': 'textarea',
                'is_sensitive': False,
                'is_required': False,
                'is_editable': True,
                'default_value': '600519,300750,002594',
                'options': [],
                'validation': {'min_items': 1},
                'display_order': 10,
                'help_key': 'settings.base.STOCK_LIST',
                'examples': ['STOCK_LIST=600519,300750,002594', 'STOCK_LIST=600519,hk00700,AAPL'],
                'docs': [{'label': '完整指南：环境变量完整列表',
                          'href': 'https://github.com/ZhuLinsen/daily_stock_analysis/blob/main/docs/full-guide.md#环境变量完整列表'},
                         {'label': 'Tushare 股票列表指南',
                          'href': 'https://github.com/ZhuLinsen/daily_stock_analysis/blob/main/docs/TUSHARE_STOCK_LIST_GUIDE.md'}],
                'warning_codes': []},
 'SCREENING_ENABLED': {'title': 'Built-in Stock Screening',
                       'description': "Enable DSA's built-in stock screening tab. The implementation is "
                                      'based on AlphaSift and maintained as part of DSA. Disabled by '
                                      'default.',
                       'category': 'base',
                       'data_type': 'boolean',
                       'ui_control': 'switch',
                       'is_sensitive': False,
                       'is_required': False,
                       'is_editable': True,
                       'default_value': 'false',
                       'options': [],
                       'validation': {},
                       'display_order': 17,
                       'help_key': 'settings.base.SCREENING_ENABLED',
                       'examples': ['SCREENING_ENABLED=false', 'SCREENING_ENABLED=true'],
                       'docs': [{'label': 'LiteLLM Providers（官方）',
                                 'href': 'https://docs.litellm.ai/docs/providers'},
                                {'label': 'LiteLLM OpenAI-compatible（官方）',
                                 'href': 'https://docs.litellm.ai/docs/providers/openai_compatible'},
                                {'label': 'OpenAI 请求与鉴权（官方）',
                                 'href': 'https://platform.openai.com/docs/api-reference/authentication'},
                                {'label': '选股说明',
                                 'href': 'https://github.com/ZhuLinsen/daily_stock_analysis/blob/main/docs/screening-engine.md'}]}}
