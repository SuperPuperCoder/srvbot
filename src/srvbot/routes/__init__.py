"""Роуты: один файл — один раздел бота. Импорт модуля регистрирует его обработчики.

Новый раздел: создай файл, опиши обработчики через @route / @command и добавь его в импорт ниже.
"""
from . import (ai, deploy, docker, files, firewall, maintenance, menu, network, processes, schedule,
               security, selfupdate, services, status, terminal, tools, updates)
from . import messages  # последним: он ловит любой текст, который не забрали команды

__all__ = ["ai", "deploy", "docker", "files", "firewall", "maintenance", "menu", "messages", "network", "processes",
           "schedule", "security", "selfupdate", "services", "status", "terminal", "tools", "updates"]
