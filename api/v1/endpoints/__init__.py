# -*- coding: utf-8 -*-
"""
===================================
API v1 Endpoints 模块初始化
===================================

职责：
1. 声明所有 endpoint 路由模块

注意：子模块不再在此预先导入。
历史实现在包初始化时一次性 import 全部端点，导致任何一次
``import api.v1.endpoints.<任意子模块>`` 都会连带拉入
src.core.pipeline / src.analyzer 等重量级依赖链，冷启动被迫等待 50 秒以上。
``from api.v1.endpoints import analysis`` 这种写法本身会按需导入子模块，
因此清空预导入不影响既有调用方。
"""

# 不在此文件导入任何子模块，保持包初始化轻量。
