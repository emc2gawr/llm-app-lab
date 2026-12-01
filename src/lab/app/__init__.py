"""应用层：docker/migrations 适配外部世界，serve/init/doctor 面向用户。

本文件刻意保持空：命令模块在分发时 importlib 加载，写 import 会把 FastAPI 拖进 `lab doctor`。"""
