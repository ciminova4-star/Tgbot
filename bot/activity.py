"""Режим засыпания.

Бот получает сообщения через long polling: Telegram присылает их сам, отдельного
«обновления» каждого пользователя нет. Поэтому «сон» — это экономия фоновой работы
для тех, кто давно не пользовался командами: реже пишем их активность в базу и
чистим кэши в памяти. Муты, фильтры и автоответы работают без задержек и во сне.
Любая команда или кнопка будит пользователя мгновенно.
"""
import time

SLEEP_AFTER = 600        # без команд 10 минут → сон
ACTIVE_WRITE_EVERY = 60  # как часто обновлять last_active в базе у активных
SLEEP_WRITE_EVERY = 600  # и у спящих

_started = time.time()
_last_command: dict[int, float] = {}


def wake(uid: int) -> None:
    _last_command[uid] = time.time()


def is_sleeping(uid: int) -> bool:
    return time.time() - _last_command.get(uid, _started) >= SLEEP_AFTER


def write_interval(uid: int) -> int:
    return SLEEP_WRITE_EVERY if is_sleeping(uid) else ACTIVE_WRITE_EVERY
